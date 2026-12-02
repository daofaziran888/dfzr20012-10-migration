"""证据协议的持久化登记处：原文版本、定位引用、采纳回执、迁移运行、解析结论。

与业务模块共用 ``WORKBENCH_DB`` 同一个 SQLite 文件，但使用独立表，
保证回执幂等、引用可回查，以及「重复迁移不覆盖已锁定位置」。
"""
from __future__ import annotations

from contextlib import closing
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.evidence.corpus import TextSegment, TextVersion


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_db_path() -> str:
    return os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3")


class EvidenceRepository:
    def __init__(self, path: str | Path | None = None):
        self.path = str(path or default_db_path())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS evidence_text_version (
                    version_id TEXT PRIMARY KEY,
                    contract_code TEXT NOT NULL,
                    contract_name TEXT DEFAULT '',
                    label TEXT DEFAULT '',
                    protocol TEXT DEFAULT '',
                    complete INTEGER NOT NULL DEFAULT 1,
                    missing_json TEXT NOT NULL DEFAULT '[]',
                    full_text TEXT NOT NULL DEFAULT '',
                    manifest_json TEXT NOT NULL DEFAULT '{}',
                    imported_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS evidence_text_segment (
                    version_id TEXT NOT NULL,
                    segment_id TEXT NOT NULL,
                    ord INTEGER NOT NULL,
                    title TEXT DEFAULT '',
                    file_path TEXT DEFAULT '',
                    text TEXT NOT NULL DEFAULT '',
                    sha256 TEXT DEFAULT '',
                    available INTEGER NOT NULL DEFAULT 1,
                    declared_lines TEXT DEFAULT '[]',
                    PRIMARY KEY (version_id, segment_id)
                );
                CREATE TABLE IF NOT EXISTS evidence_citation (
                    citation_id TEXT PRIMARY KEY,
                    version_id TEXT NOT NULL,
                    quote TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    locked INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS adoption_receipt (
                    receipt_id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    restored_replacement_id INTEGER,
                    restored_approval_id INTEGER,
                    migration_run_id TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS migration_run (
                    run_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    finished_at TEXT DEFAULT '',
                    status TEXT NOT NULL,
                    legacy_dir TEXT DEFAULT '',
                    report_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS evidence_resolution (
                    resolution_id TEXT PRIMARY KEY,
                    target_kind TEXT NOT NULL,
                    target_ref TEXT NOT NULL,
                    excerpt TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reasons_json TEXT NOT NULL DEFAULT '[]',
                    candidates_json TEXT NOT NULL DEFAULT '[]',
                    locked_citation_id TEXT DEFAULT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(target_kind, target_ref)
                );
                """
            )

    def connect(self):
        return sqlite3_connect(self.path)

    # ---------------- 原文版本 ----------------
    def upsert_version(self, version: TextVersion) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                """INSERT INTO evidence_text_version
                   (version_id, contract_code, contract_name, label, protocol, complete,
                    missing_json, full_text, manifest_json, imported_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(version_id) DO UPDATE SET
                     contract_code=excluded.contract_code,
                     contract_name=excluded.contract_name,
                     label=excluded.label,
                     protocol=excluded.protocol,
                     complete=excluded.complete,
                     missing_json=excluded.missing_json,
                     full_text=excluded.full_text,
                     manifest_json=excluded.manifest_json,
                     imported_at=excluded.imported_at""",
                (
                    version.version_id, version.contract_code, version.contract_name,
                    version.label, version.protocol, 1 if version.complete else 0,
                    json.dumps(version.missing_segments, ensure_ascii=False),
                    version.full_text,
                    json.dumps(version.to_meta(), ensure_ascii=False),
                    now_iso(),
                ),
            )
            db.execute("DELETE FROM evidence_text_segment WHERE version_id=?", (version.version_id,))
            for seg in sorted(version.segments, key=lambda s: s.order):
                db.execute(
                    """INSERT INTO evidence_text_segment
                       (version_id, segment_id, ord, title, file_path, text, sha256, available, declared_lines)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (version.version_id, seg.segment_id, seg.order, seg.title, seg.file,
                     seg.text, seg.sha256, 1 if seg.available else 0,
                     json.dumps(seg.declared_lines, ensure_ascii=False)),
                )

    def get_version(self, version_id: str) -> TextVersion | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM evidence_text_version WHERE version_id=?", (version_id,)
            ).fetchone()
            if row is None:
                return None
            seg_cursor = db.execute(
                "SELECT * FROM evidence_text_segment WHERE version_id=? ORDER BY ord", (version_id,)
            )
            seg_rows = seg_cursor.fetchall()
            seg_cols = [d[0] for d in seg_cursor.description] if seg_rows else []
        segments: list[TextSegment] = []
        for r in seg_rows:
            d = dict(zip(seg_cols, r))
            segments.append(TextSegment(
                order=d["ord"], segment_id=d["segment_id"], title=d["title"],
                file=d["file_path"], text=d["text"], sha256=d["sha256"],
                available=bool(d["available"]),
                declared_lines=json.loads(d["declared_lines"] or "[]"),
            ))
        return TextVersion(
            version_id=row["version_id"], contract_code=row["contract_code"],
            contract_name=row["contract_name"], label=row["label"], protocol=row["protocol"],
            segments=segments, full_text=row["full_text"], source_dir="",
            missing_segments=json.loads(row["missing_json"] or "[]"),
        )

    def list_versions(self, contract_code: str | None = None) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            if contract_code:
                rows = db.execute(
                    "SELECT version_id FROM evidence_text_version WHERE contract_code=? ORDER BY version_id",
                    (contract_code,),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT version_id FROM evidence_text_version ORDER BY contract_code, version_id"
                ).fetchall()
        metas: list[dict[str, Any]] = []
        for r in rows:
            version = self.get_version(r["version_id"])
            if version is not None:
                metas.append(version.to_meta())
        return metas

    def all_versions(self) -> list[TextVersion]:
        return [v for meta in self.list_versions()
                if (v := self.get_version(meta["version_id"])) is not None]

    # ---------------- 定位引用 ----------------
    def save_citation(self, citation: dict[str, Any], *, locked: bool | None = None) -> dict[str, Any]:
        cid = citation["citation_id"]
        version_id = citation.get("version_id") or citation["text_version"]
        with closing(self.connect()) as db, db:
            existing = db.execute(
                "SELECT locked FROM evidence_citation WHERE citation_id=?", (cid,)
            ).fetchone()
            lock_flag = existing["locked"] if existing else (1 if locked else 0)
            if locked is not None and existing is not None:
                lock_flag = 1 if locked else existing["locked"]
            db.execute(
                """INSERT INTO evidence_citation (citation_id, version_id, quote, payload_json, locked, created_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(citation_id) DO UPDATE SET
                     version_id=excluded.version_id, quote=excluded.quote,
                     payload_json=excluded.payload_json""",
                (cid, version_id, citation["quote"],
                 json.dumps(citation, ensure_ascii=False), lock_flag, now_iso()),
            )
        return self.get_citation(cid)  # type: ignore[return-value]

    def get_citation(self, citation_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM evidence_citation WHERE citation_id=?", (citation_id,)
            ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload_json"])
        payload["locked"] = bool(row["locked"])
        payload["created_at"] = row["created_at"]
        return payload

    def list_citations(self, version_id: str | None = None) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            if version_id:
                rows = db.execute(
                    "SELECT citation_id FROM evidence_citation WHERE version_id=? ORDER BY citation_id",
                    (version_id,),
                ).fetchall()
            else:
                rows = db.execute("SELECT citation_id FROM evidence_citation ORDER BY citation_id").fetchall()
        return [c for r in rows if (c := self.get_citation(r["citation_id"]))]

    def lock_citation(self, citation_id: str, locked: bool = True) -> None:
        with closing(self.connect()) as db, db:
            db.execute("UPDATE evidence_citation SET locked=? WHERE citation_id=?",
                       (1 if locked else 0, citation_id))

    def put_citation_if_absent(self, citation: dict[str, Any]) -> dict[str, Any]:
        """登记扫描派生引用；同 ID 已存在时保留既有（通常是更完整的整句引用）。"""
        cid = citation["citation_id"]
        version_id = citation.get("version_id") or citation["text_version"]
        with closing(self.connect()) as db, db:
            db.execute(
                """INSERT OR IGNORE INTO evidence_citation
                   (citation_id, version_id, quote, payload_json, locked, created_at)
                   VALUES (?,?,?,?,0,?)""",
                (cid, version_id, citation["quote"],
                 json.dumps(citation, ensure_ascii=False), now_iso()),
            )
        existing = self.get_citation(cid)
        return existing or citation  # type: ignore[return-value]

    # ---------------- 采纳回执 ----------------
    def upsert_receipt(self, receipt: dict[str, Any], *, run_id: str | None = None) -> dict[str, Any]:
        rid = receipt["receipt_id"]
        with closing(self.connect()) as db, db:
            db.execute(
                """INSERT INTO adoption_receipt (receipt_id, payload_json, migration_run_id, created_at)
                   VALUES (?,?,?,?)
                   ON CONFLICT(receipt_id) DO UPDATE SET
                     payload_json=excluded.payload_json,
                     migration_run_id=COALESCE(excluded.migration_run_id, adoption_receipt.migration_run_id)""",
                (rid, json.dumps(receipt, ensure_ascii=False), run_id, now_iso()),
            )
        return self.get_receipt(rid)  # type: ignore[return-value]

    def link_receipt_restored(self, receipt_id: str, replacement_id: int, approval_id: int,
                              run_id: str | None = None) -> None:
        with closing(self.connect()) as db, db:
            db.execute(
                "UPDATE adoption_receipt SET restored_replacement_id=?, restored_approval_id=?, "
                "migration_run_id=COALESCE(?, migration_run_id) WHERE receipt_id=?",
                (replacement_id, approval_id, run_id, receipt_id),
            )

    def get_receipt(self, receipt_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM adoption_receipt WHERE receipt_id=?", (receipt_id,)
            ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload_json"])
        payload["restored_replacement_id"] = row["restored_replacement_id"]
        payload["restored_approval_id"] = row["restored_approval_id"]
        payload["migration_run_id"] = row["migration_run_id"]
        return payload

    def list_receipts(self) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            rows = db.execute("SELECT receipt_id FROM adoption_receipt ORDER BY receipt_id").fetchall()
        return [r for row in rows if (r := self.get_receipt(row["receipt_id"]))]

    # ---------------- 迁移运行 ----------------
    def save_run(self, report: dict[str, Any], *, finished: bool = True) -> dict[str, Any]:
        run_id = report["run_id"]
        with closing(self.connect()) as db, db:
            db.execute(
                """INSERT INTO migration_run (run_id, started_at, finished_at, status, legacy_dir, report_json)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(run_id) DO UPDATE SET
                     finished_at=excluded.finished_at, status=excluded.status,
                     report_json=excluded.report_json""",
                (run_id, report.get("started_at", now_iso()),
                 report.get("finished_at", now_iso() if finished else ""),
                 report.get("status", "completed"), report.get("legacy_dir", ""),
                 json.dumps(report, ensure_ascii=False)),
            )
        return report

    def list_runs(self) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT run_id, started_at, finished_at, status, legacy_dir, report_json "
                "FROM migration_run ORDER BY rowid DESC"
            ).fetchall()
        return [
            {
                "run_id": r["run_id"], "started_at": r["started_at"], "finished_at": r["finished_at"],
                "status": r["status"], "legacy_dir": r["legacy_dir"],
                "report": json.loads(r["report_json"] or "{}"),
            }
            for r in rows
        ]

    # ---------------- 解析结论（锁保护） ----------------
    def get_resolution(self, resolution_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM evidence_resolution WHERE resolution_id=?", (resolution_id,)
            ).fetchone()
        if row is None:
            return None
        status = row["status"]
        labels = {"verified": "已核验（唯一位置）", "pending_evidence": "待补证", "not_found": "原文未找到"}
        return {
            "resolution_id": row["resolution_id"],
            "target_kind": row["target_kind"],
            "target_ref": row["target_ref"],
            "excerpt": row["excerpt"],
            "status": status,
            "status_label": labels.get(status, status),
            "reasons": json.loads(row["reasons_json"] or "[]"),
            "candidates": json.loads(row["candidates_json"] or "[]"),
            "locked_citation_id": row["locked_citation_id"],
            "updated_at": row["updated_at"],
        }

    def upsert_resolution(self, resolution: dict[str, Any]) -> dict[str, Any]:
        """写入解析结论；若已有锁定位置则保留锁定，不被重复迁移覆盖。"""
        rid = resolution["resolution_id"]
        with closing(self.connect()) as db, db:
            existing = db.execute(
                "SELECT locked_citation_id FROM evidence_resolution WHERE resolution_id=?", (rid,)
            ).fetchone()
            locked = resolution.get("locked_citation_id")
            if existing is not None and existing["locked_citation_id"]:
                # 已核好的位置受保护：迁移重算只更新候选与状态说明，锁定引用不变。
                locked = existing["locked_citation_id"]
                resolution["locked_citation_id"] = locked
            db.execute(
                """INSERT INTO evidence_resolution
                   (resolution_id, target_kind, target_ref, excerpt, status, reasons_json,
                    candidates_json, locked_citation_id, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(resolution_id) DO UPDATE SET
                     excerpt=excluded.excerpt, status=excluded.status,
                     reasons_json=excluded.reasons_json, candidates_json=excluded.candidates_json,
                     locked_citation_id=COALESCE(evidence_resolution.locked_citation_id,
                                                 excluded.locked_citation_id),
                     updated_at=excluded.updated_at""",
                (rid, resolution["target_kind"], resolution["target_ref"], resolution["excerpt"],
                 resolution["status"], json.dumps(resolution.get("reasons", []), ensure_ascii=False),
                 json.dumps(resolution.get("candidates", []), ensure_ascii=False),
                 locked, now_iso()),
            )
        return self.get_resolution(rid)  # type: ignore[return-value]

    def lock_resolution(self, resolution_id: str, citation_id: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db, db:
            db.execute(
                "UPDATE evidence_resolution SET locked_citation_id=?, updated_at=? WHERE resolution_id=?",
                (citation_id, now_iso(), resolution_id),
            )
            db.execute("UPDATE evidence_citation SET locked=1 WHERE citation_id=?", (citation_id,))
        return self.get_resolution(resolution_id)


def sqlite3_connect(path: str):
    import sqlite3

    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


# 类型别名，供其他模块引用
CitationRecord = dict[str, Any]
ResolutionRecord = dict[str, Any]
