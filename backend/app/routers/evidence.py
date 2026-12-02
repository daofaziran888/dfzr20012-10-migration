"""证据协议与迁移接口：

- ``/api/evidence/versions...``   合同原文版本回查、定位、引用核验、补证锁定、证据型建议
- ``/api/migration/...``          存量包迁移、回执恢复、运行历史
- ``/api/approval/{id}/evidence-decision``  审批人凭证据包作出受理/补证/驳回决定

本路由必须在通用资源路由之前注册：``/api/migration/runs`` 这类两段路径
不能被 ``/api/{module}/{entry_id}``  catch-all 抢先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.evidence.migration import MigrationService, MigrationPackageError
from app.evidence.service import EvidenceService
from app.services.approval import ApprovalService

router = APIRouter(prefix="/api", tags=["证据协议迁移"])

evidence_svc = EvidenceService()
migration_svc = MigrationService(repository=evidence_svc.repo)
approval_svc = ApprovalService()


# ---------------- 请求模型 ----------------
class LocatePayload(BaseModel):
    version_id: str
    quote: str


class CitationPayload(BaseModel):
    version_id: str
    quote: str
    occurrence_index: int = Field(default=1, ge=1)


class ConfirmPositionPayload(BaseModel):
    citation_id: str | None = None
    occurrence_index: int | None = Field(default=None, ge=1)
    confirmed_by: str = "法务"
    note: str = ""


class EvidenceReplacementPayload(BaseModel):
    citation_id: str
    risk_note: str = ""
    fix_plan: str = ""
    supplement_clause: str = ""
    owner: str = "张法务"
    code: str | None = None


class MigrationRunPayload(BaseModel):
    legacy_dir: str | None = None
    repair_dir: str | None = None


class RestoreReceiptPayload(BaseModel):
    receipt_id: str
    legacy_dir: str | None = None
    repair_dir: str | None = None


class EvidenceDecisionPayload(BaseModel):
    decision: str  # accept / supplement / reject
    opinion: str = ""
    approver: str | None = None


# ---------------- 原文版本 ----------------
@router.get("/evidence/versions")
def list_versions(contract_code: str | None = None) -> dict[str, Any]:
    return {"items": evidence_svc.list_versions(contract_code), "total": len(evidence_svc.list_versions(contract_code))}


@router.get("/evidence/versions/{version_id}")
def get_version(version_id: str) -> dict[str, Any]:
    meta = evidence_svc.version_detail(version_id)
    if meta is None:
        raise HTTPException(status_code=404, detail=f"原文版本未入库：{version_id}")
    return meta


@router.get("/evidence/versions/{version_id}/source")
def get_source(
    version_id: str,
    line: int | None = None,
    start: int | None = None,
    end: int | None = None,
    quote: str | None = None,
    context_lines: int = 2,
) -> dict[str, Any]:
    try:
        return evidence_svc.source(
            version_id, line=line, start=start, end=end, quote=quote, context_lines=context_lines
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc


# ---------------- 定位与引用 ----------------
@router.post("/evidence/locate")
def locate(payload: LocatePayload) -> dict[str, Any]:
    try:
        return evidence_svc.locate(payload.version_id, payload.quote)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc


class ScanVersionPayload(BaseModel):
    version_id: str


@router.post("/evidence/scan-version")
def scan_version(payload: ScanVersionPayload) -> dict[str, Any]:
    try:
        return evidence_svc.scan_version(payload.version_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc


@router.post("/evidence/citations")
def create_citation(payload: CitationPayload) -> dict[str, Any]:
    try:
        return {"ok": True, "citation": evidence_svc.create_citation(
            payload.version_id, payload.quote, payload.occurrence_index)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/evidence/citations/{citation_id}")
def get_citation(citation_id: str) -> dict[str, Any]:
    citation = evidence_svc.get_citation(citation_id)
    if citation is None:
        raise HTTPException(status_code=404, detail=f"定位引用不存在：{citation_id}")
    return citation


@router.post("/evidence/citations/{citation_id}/verify")
def verify_citation(citation_id: str) -> dict[str, Any]:
    try:
        return evidence_svc.verify_citation(citation_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc


@router.post("/evidence/resolutions/{resolution_id}/confirm-position")
def confirm_position(resolution_id: str, payload: ConfirmPositionPayload) -> dict[str, Any]:
    try:
        resolution = evidence_svc.confirm_position(
            resolution_id,
            citation_id=payload.citation_id,
            occurrence_index=payload.occurrence_index,
            confirmed_by=payload.confirmed_by,
            note=payload.note,
        )
        return {"ok": True, "resolution": resolution}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------- 证据型修正建议 ----------------
@router.post("/evidence/replacements")
def create_evidence_replacement(payload: EvidenceReplacementPayload) -> dict[str, Any]:
    try:
        record = evidence_svc.create_evidence_replacement(
            citation_id=payload.citation_id,
            risk_note=payload.risk_note or "新协议扫描命中风险条款",
            fix_plan=payload.fix_plan or "请按规则建议修正相关条款",
            supplement_clause=payload.supplement_clause,
            owner=payload.owner,
            code=payload.code,
        )
        return {"ok": True, "message": f"证据型建议已登记：{record['登记编号']}", "entry": record}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc


# ---------------- 迁移 ----------------
@router.post("/migration/run")
def run_migration(payload: MigrationRunPayload) -> dict[str, Any]:
    try:
        report = migration_svc.run(payload.legacy_dir, payload.repair_dir)
        return {"ok": True, "message": "存量证据迁移完成", "report": report}
    except MigrationPackageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/migration/runs")
def migration_runs() -> dict[str, Any]:
    runs = evidence_svc.list_runs()
    return {"items": runs, "total": len(runs)}


@router.get("/migration/receipts")
def list_receipts() -> dict[str, Any]:
    receipts = evidence_svc.list_receipts()
    return {"items": receipts, "total": len(receipts)}


@router.get("/migration/receipts/{receipt_id}")
def get_receipt(receipt_id: str) -> dict[str, Any]:
    receipt = evidence_svc.get_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"采纳回执不存在：{receipt_id}")
    return receipt


@router.post("/migration/restore")
def restore_receipt(payload: RestoreReceiptPayload) -> dict[str, Any]:
    try:
        result = migration_svc.restore_receipt(
            payload.receipt_id, payload.legacy_dir, payload.repair_dir
        )
        return {
            "ok": True,
            "message": f"已按旧协议回执恢复建议 {result['replacement'].get('登记编号')}",
            "replacement": result["replacement"],
            "approval": result["approval"],
            "resolution": result["resolution_brief"],
            "receipt_check": result["receipt_check"],
        }
    except MigrationPackageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------- 审批证据决定 ----------------
@router.post("/approval/{entry_id}/evidence-decision")
def evidence_decision(entry_id: int, payload: EvidenceDecisionPayload) -> dict[str, Any]:
    try:
        entry, message = approval_svc.decide_with_evidence(
            entry_id, payload.decision, payload.opinion, payload.approver
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if entry is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "entry": entry}
