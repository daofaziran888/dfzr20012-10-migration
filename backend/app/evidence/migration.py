"""证据协议迁移：把旧环境存量包装入新协议库，并用旧采纳回执恢复已受理未办完的建议。

核心保证：

1. 旧建议的原摘录字符串与采纳回执原样保留（不重写、不伪造位置）；
2. 回执 ID 是恢复的幂等键：重复迁移只跳过已恢复记录，绝不当成新请求重复受理；
3. 原文段/回查数据缺失时，仍恢复建议与回执证据，并把位置解析标为「待补证」；
4. 修复后重复迁移会重算解析，但已人工核好并锁定的位置不会被覆盖
   （见 ``EvidenceRepository.upsert_resolution`` 的锁保护）。
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app.evidence.corpus import CorpusLoader
from app.evidence.repository import EvidenceRepository, now_iso
from app.evidence.resolver import resolve_excerpt, evidence_summary
from app.store import store

DEFAULT_LEGACY_DIR = Path(__file__).resolve().parents[2] / "legacy_fixture"


class MigrationPackageError(ValueError):
    """迁移包结构缺失（没有 legacy_export.json 等）。"""


@dataclass
class LegacyPackage:
    legacy_dir: Path
    export: dict[str, Any]
    texts_root: Path

    @property
    def receipts(self) -> list[dict[str, Any]]:
        return self.export.get("adoption_receipts", [])

    @property
    def legacy_replacements(self) -> list[dict[str, Any]]:
        return self.export.get("modules", {}).get("replacement", [])

    @property
    def legacy_approvals(self) -> list[dict[str, Any]]:
        return self.export.get("modules", {}).get("approval", [])

    @property
    def scan_reports(self) -> list[dict[str, Any]]:
        return self.export.get("scan_reports", [])


def _canonical_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_receipt(receipt: dict[str, Any]) -> dict[str, bool]:
    """校验回执完整性：回执哈希与摘录 sha256。"""
    stored_hash = str(receipt.get("receipt_hash", ""))
    expected_receipt = stored_hash.removeprefix("sha256:") if stored_hash else ""
    body = {k: v for k, v in receipt.items() if k != "receipt_hash"}
    receipt_ok = bool(expected_receipt) and _canonical_hash(body) == expected_receipt
    excerpt = str(receipt.get("excerpt", ""))
    excerpt_ok = (
        bool(receipt.get("excerpt_sha256"))
        and hashlib.sha256(excerpt.encode("utf-8")).hexdigest() == receipt["excerpt_sha256"]
    )
    return {"receipt_hash_verified": receipt_ok, "excerpt_sha256_verified": excerpt_ok}


class MigrationService:
    def __init__(self, repository: EvidenceRepository | None = None):
        self.repo = repository or EvidenceRepository()

    # ---------------- 包装载 ----------------
    def load_package(self, legacy_dir: str | Path | None = None) -> LegacyPackage:
        root = Path(legacy_dir) if legacy_dir else DEFAULT_LEGACY_DIR
        export_path = root / "legacy_export.json"
        if not export_path.exists():
            raise MigrationPackageError(f"迁移包缺少 legacy_export.json：{export_path}")
        export = json.loads(export_path.read_text(encoding="utf-8"))
        return LegacyPackage(
            legacy_dir=root, export=export, texts_root=root / "texts"
        )

    def import_texts(self, pkg: LegacyPackage, repair_dir: str | Path | None = None) -> list[dict[str, Any]]:
        overlays = [repair_dir] if repair_dir else []
        versions = CorpusLoader.load_tree(pkg.texts_root, overlay_dirs=overlays)
        metas: list[dict[str, Any]] = []
        for version in versions:
            self.repo.upsert_version(version)
            metas.append(version.to_meta())
        return metas

    # ---------------- 主迁移 ----------------
    def run(
        self,
        legacy_dir: str | Path | None = None,
        repair_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        started = now_iso()
        run_id = f"RUN-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
        pkg = self.load_package(legacy_dir)
        issues: list[str] = []

        version_metas = self.import_texts(pkg, repair_dir)
        missing_segments = [
            {"version_id": m["version_id"], "missing": m["missing_segments"]}
            for m in version_metas if m["missing_segments"]
        ]
        for vm in missing_segments:
            for seg in vm["missing"]:
                issues.append(
                    f"原文段缺失：{vm['version_id']}/{seg['segment_id']}（{seg['title']}）：{seg['file']}"
                )
        if repair_dir and not Path(repair_dir).exists():
            issues.append(f"修复目录不存在：{repair_dir}")

        report: dict[str, Any] = {
            "run_id": run_id,
            "started_at": started,
            "finished_at": "",
            "status": "completed",
            "legacy_dir": str(pkg.legacy_dir),
            "repair_dir": str(repair_dir) if repair_dir else "",
            "issues": issues,
            "texts": {
                "versions_imported": len(version_metas),
                "segments_total": sum(len(m["segments"]) for m in version_metas),
                "missing_segments": missing_segments,
            },
            "receipts": {"total": len(pkg.receipts), "restored": 0, "skipped_existing": 0},
            "replacements": {"restored": 0, "skipped_existing": 0},
            "approvals": {"restored": 0, "skipped_existing": 0},
            "receipt_checks": [],
            "resolutions": [],
        }

        for receipt in pkg.receipts:
            one = self._restore_receipt(pkg, receipt, run_id)
            report["receipt_checks"].append(one["receipt_check"])
            if one["action"] == "restored":
                report["receipts"]["restored"] += 1
                report["replacements"]["restored"] += 1
                report["approvals"]["restored"] += 1
            else:
                report["receipts"]["skipped_existing"] += 1
                report["replacements"]["skipped_existing"] += 1
                report["approvals"]["skipped_existing"] += 1
            report["resolutions"].append(one["resolution_brief"])

        report["finished_at"] = now_iso()
        self.repo.save_run(report)
        return report

    def restore_receipt(
        self,
        receipt_id: str,
        legacy_dir: str | Path | None = None,
        repair_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """用指定旧采纳回执恢复单笔建议（幂等；已恢复则返回既有记录）。"""
        pkg = self.load_package(legacy_dir)
        self.import_texts(pkg, repair_dir)
        receipt = next((r for r in pkg.receipts if r["receipt_id"] == receipt_id), None)
        if receipt is None:
            raise MigrationPackageError(f"迁移包中找不到采纳回执：{receipt_id}")
        run_id = f"RUN-RESTORE-{uuid.uuid4().hex[:8]}"
        return self._restore_receipt(pkg, receipt, run_id)

    # ---------------- 单笔恢复 ----------------
    def _restore_receipt(self, pkg: LegacyPackage, receipt: dict[str, Any], run_id: str) -> dict[str, Any]:
        rid = receipt["receipt_id"]
        code = receipt["replacement_code"]
        legacy_repl = next(
            (r for r in pkg.legacy_replacements if r.get("登记编号") == code
             or r.get("id") == receipt.get("legacy_replacement_id")),
            {},
        )
        legacy_appr = next(
            (a for a in pkg.legacy_approvals if a.get("_receipt_id") == rid
             or a.get("登记编号") == receipt.get("approver_entry_code")),
            {},
        )
        scan = next((s for s in pkg.scan_reports if s.get("登记编号") == legacy_repl.get("_legacy_scan_code")), {})

        checks = verify_receipt(receipt)
        stored_receipt = dict(receipt)
        stored_receipt.update(checks)
        self.repo.upsert_receipt(stored_receipt, run_id=run_id)

        excerpt = str(receipt.get("excerpt") or legacy_repl.get("原文摘录") or "")
        target_version = receipt.get("text_version_hint") or legacy_repl.get("_legacy_text_version")
        resolution_id = f"RES-LEGACY-{code}"
        resolution = resolve_excerpt(
            resolution_id=resolution_id,
            target_kind="legacy_replacement",
            target_ref=code,
            excerpt=excerpt,
            repository=self.repo,
            target_version_id=target_version,
        )
        persisted = self.repo.upsert_resolution(resolution)
        # 仓储只持久化结论字段；把跨版本旁证等内存字段补回证据包。
        persisted["cross_version_matches"] = resolution.get("cross_version_matches", [])
        persisted["position_verified"] = resolution.get("position_verified", False)
        packet_summary = evidence_summary(persisted)
        packet = {
            "protocol": "evidence-migration/v1",
            "source_protocol": "excerpt-string/v1",
            "migration_run_id": run_id,
            "migrated_at": now_iso(),
            "receipt": {
                "receipt_id": rid,
                "protocol": receipt.get("protocol", "adoption-receipt/v1"),
                "received_at": receipt.get("received_at", ""),
                "adopter": receipt.get("adopter", ""),
                "channel": receipt.get("channel", "legacy-workbench"),
                "status": receipt.get("status", "received"),
                **checks,
            },
            "old_report": {
                "scan_code": scan.get("登记编号", legacy_repl.get("_legacy_scan_code", "")),
                "text_version": scan.get("文本版本", target_version),
                "legacy_line": scan.get("引用行号", legacy_repl.get("_legacy_report_line")),
            },
            "resolution": persisted,
            "evidence_summary": packet_summary,
            "preservation_note": (
                "旧建议保留原摘录字符串与采纳接收回执；位置解析结论为待补证时，"
                "只提供候选与理由，不伪造坐标；审批人凭证据决定是否受理。"
            ),
        }

        # ---- 恢复/更新标准业务模块中的修正建议（幂等键：回执 ID / 旧编号）----
        replacement_row, repl_action = self._upsert_replacement(
            legacy_repl=legacy_repl, receipt=stored_receipt, packet=packet, code=code, rid=rid
        )
        # ---- 恢复/更新旧审批入口节点 ----
        approval_row, appr_action = self._upsert_approval(
            legacy_appr=legacy_appr, replacement_row=replacement_row,
            receipt=stored_receipt, packet=packet, code=code, rid=rid,
        )
        self.repo.link_receipt_restored(
            rid, int(replacement_row["id"]), int(approval_row["id"]), run_id
        )

        return {
            "action": repl_action if repl_action == appr_action else "restored",
            "replacement": replacement_row,
            "approval": approval_row,
            "receipt_check": {"receipt_id": rid, **checks},
            "resolution_brief": {
                "resolution_id": resolution_id,
                "target": code,
                "status": persisted["status"],
                "status_label": persisted["status_label"],
                "reasons": [r["code"] for r in persisted["reasons"]],
                "candidate_count": len(persisted["candidates"]),
                "locked_citation_id": persisted.get("locked_citation_id"),
            },
        }

    def _find_legacy_replacement(self, code: str, rid: str) -> dict[str, Any] | None:
        for row in store.rows("replacement"):
            if row.get("_legacy_receipt_id") == rid or (
                row.get("_protocol_generation") == "legacy-excerpt-v1"
                and row.get("登记编号") == code
            ):
                return row
        return None

    def _upsert_replacement(
        self, *, legacy_repl: dict[str, Any], receipt: dict[str, Any],
        packet: dict[str, Any], code: str, rid: str,
    ) -> tuple[dict[str, Any], str]:
        with store.edit("replacement"):
            rows = store.rows("replacement")
            existing = next(
                (r for r in rows if r.get("_legacy_receipt_id") == rid
                 or (r.get("_protocol_generation") == "legacy-excerpt-v1" and r.get("登记编号") == code)),
                None,
            )
            if existing is not None:
                # 重复迁移：只刷新证据包，不覆盖状态、审批决定与已核位置关联。
                existing["_evidence_packet"] = packet
                existing["_evidence_resolution_id"] = packet["resolution"]["resolution_id"]
                existing["证据协议"] = "旧协议摘录+回执（迁移恢复）"
                return existing, "skipped_existing"

            legacy_id = legacy_repl.get("id")
            if legacy_id is not None and store.find("replacement", int(legacy_id)) is not None:
                new_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            else:
                new_id = int(legacy_id) if legacy_id is not None else max(
                    (int(r.get("id", 0)) for r in rows), default=0
                ) + 1

            record = dict(legacy_repl)  # 原样保留旧字段，尤其是「原文摘录」字符串
            record.update({
                "id": new_id,
                "证据协议": "旧协议摘录+回执（迁移恢复，待定位补证）",
                "_protocol_generation": "legacy-excerpt-v1",
                "_migration_source": "legacy_fixture_export",
                "_legacy_id": legacy_id,
                "_legacy_receipt_id": rid,
                "_receipt": {k: receipt.get(k) for k in (
                    "receipt_id", "protocol", "received_at", "adopter", "channel",
                    "status", "receipt_hash_verified", "excerpt_sha256_verified")},
                "_evidence_resolution_id": packet["resolution"]["resolution_id"],
                "_evidence_packet": packet,
            })
            rows.append(record)
            return record, "restored"

    def _upsert_approval(
        self, *, legacy_appr: dict[str, Any], replacement_row: dict[str, Any],
        receipt: dict[str, Any], packet: dict[str, Any], code: str, rid: str,
    ) -> tuple[dict[str, Any], str]:
        with store.edit("approval"):
            rows = store.rows("approval")
            existing = next(
                (r for r in rows if r.get("_receipt_id") == rid
                 or (r.get("_legacy_entry") and r.get("_replacement_code") == code)),
                None,
            )
            if existing is not None:
                existing["_evidence_packet"] = packet
                existing["_evidence_resolution_id"] = packet["resolution"]["resolution_id"]
                existing["证据状态"] = packet["resolution"]["status_label"]
                return existing, "skipped_existing"

            legacy_id = legacy_appr.get("id")
            if legacy_id is not None and store.find("approval", int(legacy_id)) is not None:
                new_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            else:
                new_id = int(legacy_id) if legacy_id is not None else max(
                    (int(r.get("id", 0)) for r in rows), default=0
                ) + 1

            record = dict(legacy_appr)
            record.update({
                "id": new_id,
                "证据状态": packet["resolution"]["status_label"],
                "_protocol_generation": "legacy-approval-entry-v1",
                "_legacy_entry": True,
                "_receipt_id": rid,
                "_receipt": {k: receipt.get(k) for k in (
                    "receipt_id", "protocol", "received_at", "adopter", "channel",
                    "status", "receipt_hash_verified", "excerpt_sha256_verified")},
                "_replacement_id": replacement_row["id"],
                "_replacement_code": code,
                "_evidence_resolution_id": packet["resolution"]["resolution_id"],
                "_evidence_packet": packet,
                "_evidence_decisions": record.get("_evidence_decisions", []),
            })
            rows.append(record)
            return record, "restored"
