"""修正建议领域服务：采纳建议后触发审批流程，审批通过后触发签章。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ReplacementService(BaseModuleService):
    MODULE = "replacement"
    ENTITY = "建议条目"
    OPERATION_TERM = "采纳建议"
    LIST_FIELDS = ["原文摘录", "风险说明", "修正方案", "增补条款", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["原文摘录", "风险说明", "修正方案"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"采纳建议": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """采纳建议后自动创建审批节点。

        旧协议回执恢复的建议已有对应的旧审批节点（按回执幂等恢复），
        再次走通用「采纳建议」属于重复受理，必须拦截而不是再建一笔审批。
        """
        if action == "采纳建议":
            legacy = store.find(self.MODULE, entry_id)
            if legacy is not None and legacy.get("_legacy_receipt_id"):
                linked = [
                    row for row in store.rows("approval")
                    if row.get("_receipt_id") == legacy["_legacy_receipt_id"]
                    or (row.get("_replacement_id") == entry_id and row.get("_legacy_entry"))
                ]
                if linked:
                    code = linked[0].get("登记编号", "")
                    return None, (
                        f"该建议是旧协议（excerpt-string/v1）凭采纳回执 "
                        f"{legacy['_legacy_receipt_id']} 恢复的已受理事项，"
                        f"旧审批入口 {code} 已在办，不能作为新请求重复受理"
                    )
        with store.edit(self.MODULE):
            entry, msg = super()._run_action(entry_id, action)
        # 在 edit 上下文外创建跨模块记录
        if entry and action == "采纳建议":
            self._create_approval_node(entry)
        return entry, msg

    def _create_approval_node(self, replacement: dict[str, Any]) -> None:
        """为采纳的修正建议创建审批节点到审批流程模块。

        证据协议迁移后，审批节点必须携带证据包：新版建议带定位版命中引用，
        旧协议恢复的建议带旧摘录 + 采纳回执 + 待补证理由，供审批人依据证据决定受理。
        """
        with store.edit("approval"):
            approval_rows = store.rows("approval")
            max_id = max((int(row.get("id", 0)) for row in approval_rows), default=0) + 1

            evidence_packet = replacement.get("_evidence_packet")
            citation_id = replacement.get("_evidence_citation_id")
            if evidence_packet is None and citation_id:
                from app.evidence.service import EvidenceService

                citation = EvidenceService().get_citation(str(citation_id))
                if citation is not None:
                    evidence_packet = {
                        "protocol": "evidence-citation/v2",
                        "citation": citation,
                        "evidence_summary": {
                            "evidence_type": "locatable_citation",
                            "basis": "new_protocol_hit",
                            "citation": citation,
                            "pending_reasons": [],
                        },
                    }

            note_lines = [
                f"修正建议「{replacement.get('登记编号', '')}」已采纳，待审批",
                f"修正方案：{replacement.get('修正方案', '')}",
            ]
            if evidence_packet:
                summary = evidence_packet.get("evidence_summary") or {}
                if summary.get("evidence_type") == "locatable_citation":
                    cite = summary.get("citation") or evidence_packet.get("citation") or {}
                    locator = cite.get("locator", {})
                    note_lines.append(
                        f"定位引用：{cite.get('citation_id', citation_id or '')} "
                        f"（{cite.get('text_version', '')} 第{locator.get('line', '?')}行）"
                    )
                else:
                    reasons = summary.get("pending_reasons", [])
                    note_lines.append(
                        "旧协议待补证：" + "；".join(r.get("message", str(r)) for r in reasons)
                        if reasons else "旧协议摘录与采纳回执已随单提交，位置待补证"
                    )

            approval_record = {
                "id": max_id,
                "审批人": replacement.get("负责人", ""),
                "审批意见": "",
                "审批时间": "",
                "流转状态": "待审批",
                "登记编号": f"APPR-{max_id:04d}",
                "负责人": replacement.get("负责人", ""),
                "生效版本": replacement.get("生效版本", ""),
                "备注说明": "\n".join(note_lines),
                "status": "草稿",
                "pending": True,
                "abnormal": False,
                "_replacement_id": replacement.get("id"),
                "_replacement_code": replacement.get("登记编号", ""),
                "_evidence_protocol": replacement.get("_evidence_protocol", ""),
                "_evidence_citation_id": citation_id,
                "_evidence_packet": evidence_packet,
                "_evidence_decisions": [],
            }
            approval_rows.append(approval_record)

    def get_suggestions_for_contract(self, contract_name: str) -> list[dict[str, Any]]:
        """获取指定合同的所有修正建议。"""
        rows = store.rows(self.MODULE)
        return [
            row for row in rows
            if contract_name in str(row.get("原文摘录", ""))
        ]
