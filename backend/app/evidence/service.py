"""证据协议对外门面：版本回查、定位引用、补证锁定、证据型建议登记。

路由层与场景脚本只依赖本类，不直接拼装仓储/解析细节。
"""
from __future__ import annotations

from typing import Any

from app.evidence.corpus import PROTOCOL_CITATION_V2
from app.evidence.repository import EvidenceRepository, now_iso
from app.evidence.resolver import build_citation
from app.store import store


class EvidenceService:
    def __init__(self, repository: EvidenceRepository | None = None):
        self.repo = repository or EvidenceRepository()

    # ---------------- 原文版本与回查 ----------------
    def list_versions(self, contract_code: str | None = None) -> list[dict[str, Any]]:
        return self.repo.list_versions(contract_code)

    def get_version(self, version_id: str):
        return self.repo.get_version(version_id)

    def version_detail(self, version_id: str) -> dict[str, Any] | None:
        version = self.repo.get_version(version_id)
        return version.to_meta() if version else None

    def source(
        self,
        version_id: str,
        *,
        line: int | None = None,
        start: int | None = None,
        end: int | None = None,
        quote: str | None = None,
        context_lines: int = 2,
    ) -> dict[str, Any]:
        version = self.repo.get_version(version_id)
        if version is None:
            raise KeyError(f"原文版本未入库：{version_id}")
        return version.source_window(
            line=line, start=start, end=end, quote=quote, context_lines=context_lines
        )

    # ---------------- 定位与引用 ----------------
    def locate(self, version_id: str, quote: str) -> dict[str, Any]:
        version = self.repo.get_version(version_id)
        if version is None:
            raise KeyError(f"原文版本未入库：{version_id}")
        occurrences = version.occurrences(quote)
        return {
            "version_id": version_id,
            "quote": quote,
            "complete": version.complete,
            "missing_segments": version.missing_segments,
            "occurrence_count": len(occurrences),
            "occurrences": [
                {"citation_id": build_citation(version, occ, quote)["citation_id"],
                 **occ.locator()}
                for occ in occurrences
            ],
        }

    def create_citation(
        self, version_id: str, quote: str, occurrence_index: int = 1
    ) -> dict[str, Any]:
        version = self.repo.get_version(version_id)
        if version is None:
            raise KeyError(f"原文版本未入库：{version_id}")
        occurrences = version.occurrences(quote)
        if not occurrences:
            raise ValueError(f"在版本 {version_id} 中找不到摘录：{quote[:30]}…")
        if occurrence_index < 1 or occurrence_index > len(occurrences):
            raise ValueError(
                f"出现序号越界：{occurrence_index}（本句共 {len(occurrences)} 处）"
            )
        occ = occurrences[occurrence_index - 1]
        citation = build_citation(version, occ, quote)
        return self.repo.save_citation(citation)

    def scan_version(self, version_id: str) -> dict[str, Any]:
        """对已入库的某一版合同原文执行规则扫描，并为每条命中附定位引用。

        规则引擎返回的 ``matched_excerpts`` 会截断并混有带省略号的关键词上下文，
        因此这里按规则定义中的正则模式在同一版全文上重新取精确命中片段，
        再回查为带坐标的定位引用；同一原句的多次出现分别生成引用。
        """
        import re

        from app.services.rule_engine import RULES, calculate_overall_risk, scan_clause

        version = self.repo.get_version(version_id)
        if version is None:
            raise KeyError(f"原文版本未入库：{version_id}")
        findings = scan_clause(version.full_text)
        rule_by_id = {rule["id"]: rule for rule in RULES}
        enriched: list[dict[str, Any]] = []
        for finding in findings:
            rule = rule_by_id.get(finding["rule_id"], {})
            exact_excerpts: list[str] = []
            for pattern in rule.get("patterns", []):
                for match in re.finditer(pattern, version.full_text):
                    if match.group() and match.group() not in exact_excerpts:
                        exact_excerpts.append(match.group())

            citations: list[dict[str, Any]] = []
            seen: set[str] = set()
            for excerpt in exact_excerpts:
                for occ in version.occurrences(excerpt):
                    citation = build_citation(version, occ, excerpt)
                    if citation["citation_id"] in seen:
                        continue
                    seen.add(citation["citation_id"])
                    citations.append(self.repo.put_citation_if_absent(citation))
            enriched.append({
                "rule_id": finding["rule_id"],
                "rule_name": finding["rule_name"],
                "risk_level": finding["risk_level"],
                "risk_category": finding["risk_category"],
                "suggestion": finding["suggestion"],
                "resolution": finding["resolution"],
                "citations": citations,
            })
        return {
            "version_id": version_id,
            "label": version.label,
            "risk_summary": calculate_overall_risk(findings),
            "findings_count": len(enriched),
            "findings": enriched,
        }

    def get_citation(self, citation_id: str, *, verify: bool = True) -> dict[str, Any] | None:
        citation = self.repo.get_citation(citation_id)
        if citation is None:
            return None
        if verify:
            citation["live_verification"] = self._verify_payload(citation)
        return citation

    def verify_citation(self, citation_id: str) -> dict[str, Any]:
        citation = self.repo.get_citation(citation_id)
        if citation is None:
            raise KeyError(f"定位引用不存在：{citation_id}")
        result = self._verify_payload(citation)
        citation["live_verification"] = result
        return citation

    def _verify_payload(self, citation: dict[str, Any]) -> dict[str, Any]:
        version = self.repo.get_version(citation["text_version"])
        if version is None:
            return {"still_matches": False, "reason": "TEXT_VERSION_UNAVAILABLE"}
        expected = citation["locator"]
        occs = version.occurrences(citation["quote"])
        matched = next(
            (o for o in occs
             if o.start == expected["start"] and o.end == expected["end"]
             and o.line == expected["line"]),
            None,
        )
        return {
            "still_matches": matched is not None,
            "current_occurrence_index": matched.index if matched else None,
            "current_occurrence_count": len(occs),
            "content_sha256": version.content_sha256,
            "sha_matches": version.content_sha256 == citation.get("content_sha256"),
            "source_line_text": version.line_text(expected["line"]) if matched else "",
        }

    # ---------------- 补证锁定 ----------------
    def confirm_position(
        self,
        resolution_id: str,
        *,
        citation_id: str | None = None,
        occurrence_index: int | None = None,
        confirmed_by: str = "法务",
        note: str = "",
    ) -> dict[str, Any]:
        resolution = self.repo.get_resolution(resolution_id)
        if resolution is None:
            raise KeyError(f"解析结论不存在：{resolution_id}")
        candidates = resolution.get("candidates", [])
        if citation_id:
            candidate = next((c for c in candidates if c["citation_id"] == citation_id), None)
            if candidate is None:
                # 允许直接锁定一个已登记的引用
                candidate = self.repo.get_citation(citation_id)
                if candidate is None:
                    raise ValueError(f"候选引用不存在：{citation_id}")
        else:
            idx = occurrence_index or 1
            if idx < 1 or idx > len(candidates):
                raise ValueError(f"候选序号越界：{idx}（共 {len(candidates)} 个候选）")
            candidate = candidates[idx - 1]
        locked = self.repo.lock_resolution(resolution_id, candidate["citation_id"])
        assert locked is not None
        locked["confirmed_by"] = confirmed_by
        locked["confirm_note"] = note
        locked["confirmed_at"] = now_iso()
        # 同步刷新业务记录上的证据包（修正建议/审批节点）
        self._sync_business_packets(resolution["target_kind"], resolution["target_ref"], locked)
        return locked

    def _sync_business_packets(self, target_kind: str, target_ref: str, resolution: dict[str, Any]) -> None:
        """补证锁定后，把最新证据摘要写回对应修正建议与审批节点。"""
        from app.evidence.resolver import evidence_summary

        summary = evidence_summary(resolution)
        if target_kind == "legacy_replacement":
            code = target_ref
            with store.edit("replacement"):
                for row in store.rows("replacement"):
                    if row.get("登记编号") == code or row.get("_replacement_code") == code:
                        packet = row.get("_evidence_packet") or {}
                        packet["resolution"] = resolution
                        packet["evidence_summary"] = summary
                        row["_evidence_packet"] = packet
                        row["证据协议"] = "旧协议摘录+回执（位置已补证锁定）"
                        row["证据状态"] = resolution.get("status_label", "已核验")
            with store.edit("approval"):
                for row in store.rows("approval"):
                    if row.get("_replacement_code") == code:
                        packet = row.get("_evidence_packet") or {}
                        packet["resolution"] = resolution
                        packet["evidence_summary"] = summary
                        row["_evidence_packet"] = packet
                        row["证据状态"] = "位置已补证锁定"

    # ---------------- 证据型修正建议 ----------------
    def create_evidence_replacement(
        self,
        *,
        citation_id: str,
        risk_note: str,
        fix_plan: str,
        supplement_clause: str = "",
        owner: str = "张法务",
        code: str | None = None,
    ) -> dict[str, Any]:
        """用定位版命中引用登记一条新修正建议（原文摘录仍是同一句，但携带坐标引用）。"""
        citation = self.get_citation(citation_id, verify=False)
        if citation is None:
            raise KeyError(f"定位引用不存在：{citation_id}")
        with store.edit("replacement"):
            rows = store.rows("replacement")
            new_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            record = {
                "id": new_id,
                "status": "草稿",
                "pending": True,
                "abnormal": True,
                "原文摘录": citation["quote"],
                "风险说明": risk_note,
                "修正方案": fix_plan,
                "增补条款": supplement_clause,
                "登记编号": code or f"REPL-EV-{new_id:04d}",
                "负责人": owner,
                "生效版本": citation["text_version"],
                "备注说明": (
                    f"新证据协议建议：命中引用 {citation['citation_id']}，"
                    f"定位 {citation['text_version']} 第{citation['locator']['line']}行"
                    f"（第{citation['locator']['occurrence_index']}/"
                    f"{citation['locator']['occurrence_count']}处）"
                ),
                "证据协议": PROTOCOL_CITATION_V2,
                "_evidence_protocol": PROTOCOL_CITATION_V2,
                "_evidence_citation_id": citation["citation_id"],
                "_evidence_packet": {
                    "protocol": PROTOCOL_CITATION_V2,
                    "citation": citation,
                    "evidence_summary": {
                        "evidence_type": "locatable_citation",
                        "basis": "new_protocol_hit",
                        "citation": citation,
                        "pending_reasons": [],
                    },
                },
            }
            rows.append(record)
            return record

    # ---------------- 回执/运行查询 ----------------
    def get_receipt(self, receipt_id: str) -> dict[str, Any] | None:
        return self.repo.get_receipt(receipt_id)

    def list_receipts(self) -> list[dict[str, Any]]:
        return self.repo.list_receipts()

    def list_runs(self) -> list[dict[str, Any]]:
        return self.repo.list_runs()
