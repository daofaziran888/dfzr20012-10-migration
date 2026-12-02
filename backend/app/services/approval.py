"""审批流程领域服务：审批通过后触发签章流程，关联修正建议。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


EVIDENCE_DECISIONS = {
    "accept": "受理通过",
    "supplement": "退回补证",
    "reject": "驳回",
}


class ApprovalService(BaseModuleService):
    MODULE = "approval"
    ENTITY = "审批节点"
    OPERATION_TERM = "审批通过"
    LIST_FIELDS = ["审批人", "审批意见", "审批时间", "流转状态", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["审批人", "审批意见", "审批时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"审批通过": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """审批通过后自动创建签章记录。"""
        with store.edit(self.MODULE):
            entry, msg = super()._run_action(entry_id, action)
            if entry and action == "审批通过":
                # 流转状态在事务内一并落库，避免事务外修改丢失。
                entry["流转状态"] = str(entry.get("流转状态", "")).replace("待审批", "已审批")
                entry["审批时间"] = entry.get("审批时间") or datetime.now().isoformat(timespec="seconds")
        # 在 edit 上下文外创建跨模块记录
        if entry and action == "审批通过":
            self._create_stamp_record(entry)
        return entry, msg

    def decide_with_evidence(
        self,
        entry_id: int,
        decision: str,
        opinion: str,
        approver: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """审批人依据证据包作出受理/补证/驳回决定。

        证据包可能是新版定位引用（可实时回查），也可能是旧协议摘录 + 回执 +
        待补证理由。系统不替审批人判断证据是否充分，只把核验结果随决定留痕。
        """
        if decision not in EVIDENCE_DECISIONS:
            raise ValueError(f"未知审批决定：{decision}（允许 accept/supplement/reject）")

        evidence_check = self._check_evidence(entry_id)
        ts = datetime.now().isoformat(timespec="seconds")
        stamp_snapshot: dict[str, Any] | None = None

        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

            if approver:
                entry["审批人"] = approver
            entry["审批意见"] = opinion or entry.get("审批意见", "")
            entry["审批时间"] = ts

            decision_record = {
                "decision": decision,
                "decision_label": EVIDENCE_DECISIONS[decision],
                "opinion": opinion or "",
                "approver": entry.get("审批人", ""),
                "at": ts,
                "evidence_check": evidence_check,
            }
            decisions = entry.setdefault("_evidence_decisions", [])
            decisions.append(decision_record)

            if decision == "accept":
                entry["status"] = "已确认"
                entry["pending"] = False
                entry["abnormal"] = False
                entry["流转状态"] = "已审批（依据证据受理）"
                stamp_snapshot = dict(entry)
            elif decision == "supplement":
                entry["流转状态"] = "待补证"
                entry["pending"] = True
                entry["_supplement_reason"] = opinion or self._pending_reason_text(entry)
            else:
                entry["status"] = "已撤回"
                entry["pending"] = False
                entry["abnormal"] = True
                entry["流转状态"] = "已驳回"

        if decision == "accept" and stamp_snapshot is not None:
            self._create_stamp_record(stamp_snapshot)

        label = EVIDENCE_DECISIONS[decision]
        return entry, f"审批决定已记录：{label}"

    @staticmethod
    def _check_evidence(entry_id: int) -> dict[str, Any]:
        """读取审批节点证据包并对定位引用做一次实时回查（只读）。"""
        entry = store.find("approval", entry_id)
        if entry is None:
            return {"evidence_present": False}
        packet = entry.get("_evidence_packet") or {}
        summary = packet.get("evidence_summary") or {}
        citation = summary.get("citation") or packet.get("citation")
        if not citation or not citation.get("citation_id"):
            reasons = summary.get("pending_reasons") or packet.get("resolution", {}).get("reasons", [])
            return {
                "evidence_present": bool(packet),
                "evidence_type": summary.get("evidence_type", "legacy_excerpt_pending"),
                "citation_verified": False,
                "pending_reason_codes": [r.get("code") for r in reasons if isinstance(r, dict)],
                "receipt_id": (packet.get("receipt") or {}).get("receipt_id") or entry.get("_receipt_id"),
            }
        try:
            from app.evidence.service import EvidenceService

            live = EvidenceService().get_citation(citation["citation_id"])
            check = (live or {}).get("live_verification", {})
            return {
                "evidence_present": True,
                "evidence_type": "locatable_citation",
                "citation_id": citation["citation_id"],
                "citation_verified": bool(check.get("still_matches")),
                "live": check,
            }
        except Exception as exc:  # 回查失败不应阻断审批决定，只留痕
            return {"evidence_present": True, "evidence_type": "locatable_citation",
                    "citation_id": citation.get("citation_id"),
                    "citation_verified": False, "error": str(exc)}

    @staticmethod
    def _pending_reason_text(entry: dict[str, Any]) -> str:
        packet = entry.get("_evidence_packet") or {}
        summary = packet.get("evidence_summary") or {}
        reasons = summary.get("pending_reasons") or packet.get("resolution", {}).get("reasons", [])
        return "；".join(r.get("message", str(r)) for r in reasons if isinstance(r, dict))

    def _create_stamp_record(self, approval: dict[str, Any]) -> None:
        """审批通过后自动创建签章记录到签章管理模块。"""
        with store.edit("stamp"):
            stamp_rows = store.rows("stamp")
            max_id = max((int(row.get("id", 0)) for row in stamp_rows), default=0) + 1

            stamp_record = {
                "id": max_id,
                "签章类型": "合同专用章",
                "用章时间": approval.get("审批时间", ""),
                "用章人员": approval.get("审批人", ""),
                "审批单号": approval.get("登记编号", ""),
                "登记编号": f"STAM-{max_id:04d}",
                "负责人": approval.get("审批人", ""),
                "生效版本": approval.get("生效版本", ""),
                "备注说明": f"审批通过后自动生成签章申请\n"
                           f"关联审批：{approval.get('登记编号', '')}\n"
                           f"原修正建议：{approval.get('_replacement_code', '')}",
                "status": "草稿",
                "pending": True,
                "abnormal": False,
                "_approval_id": approval.get("id"),
                "_approval_code": approval.get("登记编号", ""),
            }
            stamp_rows.append(stamp_record)

    def get_approval_chain(self, replacement_id: int) -> list[dict[str, Any]]:
        """获取某个修正建议的审批流转链。"""
        rows = store.rows(self.MODULE)
        return sorted(
            [row for row in rows if row.get("_replacement_id") == replacement_id],
            key=lambda r: r.get("id", 0),
        )
