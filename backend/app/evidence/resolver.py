"""旧摘录位置解析：把裸字符串对回具体合同版本，给出可核验结论。

结论状态：

- ``verified``：目标版本语料完整且摘录唯一命中，得到可信定位引用；
- ``pending_evidence``（界面标注「待补证」）：存在重复命中、目标版本缺段或
  版本原文缺失等情况，只能给出候选位置与待核理由，**绝不伪造唯一位置**；
- ``not_found``：完整语料中没有该摘录。

任何候选都带真实坐标；语料不完整时的可见命中标记 ``provisional=True``。
"""
from __future__ import annotations

from typing import Any

from app.evidence.corpus import (
    PROTOCOL_CITATION_V2,
    Occurrence,
    TextVersion,
)

STATUS_VERIFIED = "verified"
STATUS_PENDING = "pending_evidence"
STATUS_NOT_FOUND = "not_found"

REASON_DUPLICATE_MATCH = "DUPLICATE_MATCH"
REASON_MISSING_SEGMENT = "MISSING_TEXT_SEGMENT"
REASON_VERSION_UNAVAILABLE = "TEXT_VERSION_UNAVAILABLE"
REASON_NO_MATCH = "NO_MATCH"

STATUS_LABELS = {
    STATUS_VERIFIED: "已核验（唯一位置）",
    STATUS_PENDING: "待补证",
    STATUS_NOT_FOUND: "原文未找到",
}


def citation_id_for(version_id: str, occ: Occurrence) -> str:
    """确定性引用 ID：同一版本同一出现位置永远得到同一 ID（重复迁移不产生新引用）。"""
    short = version_id.replace("CONT-", "").replace("-", "")
    return f"CITE-{short}-L{occ.line}-O{occ.index}"


def build_citation(version: TextVersion, occ: Occurrence, quote: str) -> dict[str, Any]:
    """构造新版「定位版命中引用」载荷，可凭 citation_id 回查同版原文。"""
    return {
        "citation_id": citation_id_for(version.version_id, occ),
        "protocol": PROTOCOL_CITATION_V2,
        "quote": quote,
        "contract_code": version.contract_code,
        "contract_name": version.contract_name,
        "text_version": version.version_id,
        "text_version_label": version.label,
        "locator": occ.locator(),
        "content_sha256": version.content_sha256,
        "verifiable": True,
        "retrieval": f"/api/evidence/citations/{citation_id_for(version.version_id, occ)}",
        "source_endpoint": (
            f"/api/evidence/versions/{version.version_id}/source?line={occ.line}"
        ),
    }


def _reason(code: str, message: str, **extra: Any) -> dict[str, Any]:
    item = {"code": code, "message": message}
    item.update(extra)
    return item


def resolve_excerpt(
    *,
    resolution_id: str,
    target_kind: str,
    target_ref: str,
    excerpt: str,
    repository: Any,
    target_version_id: str | None = None,
) -> dict[str, Any]:
    """解析一条摘录并返回解析结论（不写 resolution 表；引用候选会登记到 repository）。"""
    reasons: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    cross_version: list[dict[str, Any]] = []

    all_versions = repository.all_versions()
    by_id = {v.version_id: v for v in all_versions}
    target = by_id.get(target_version_id) if target_version_id else None

    if target_version_id and target is None:
        reasons.append(_reason(
            REASON_VERSION_UNAVAILABLE,
            f"回查数据缺失：目标原文版本 {target_version_id} 未装入证据库，无法解析旧摘录位置",
            text_version=target_version_id,
        ))

    if target is not None:
        occurrences = target.occurrences(excerpt)

        if target.missing_segments:
            reasons.append(_reason(
                REASON_MISSING_SEGMENT,
                "目标版本原文不完整，缺少段："
                + "、".join(f"{m['segment_id']}（{m['title']}）" for m in target.missing_segments),
                missing_segments=target.missing_segments,
            ))

        if len(occurrences) == 0:
            if target.missing_segments:
                status = STATUS_PENDING
                reasons.append(_reason(
                    REASON_NO_MATCH,
                    "当前可用段中未命中该摘录；缺失段中可能包含该句，需补回原文后再解析",
                ))
            else:
                status = STATUS_NOT_FOUND
                reasons.append(_reason(
                    REASON_NO_MATCH,
                    f"在完整版本 {target.version_id} 中未找到该摘录的精确匹配",
                ))
        elif len(occurrences) == 1 and target.complete:
            status = STATUS_VERIFIED
        else:
            status = STATUS_PENDING
            if len(occurrences) >= 2:
                reasons.append(_reason(
                    REASON_DUPLICATE_MATCH,
                    f"该摘录在版本 {target.version_id} 中出现 {len(occurrences)} 次，"
                    "裸字符串无法区分来源，需补证选定具体出现位置",
                    match_count=len(occurrences),
                    lines=[o.line for o in occurrences],
                ))
            elif len(occurrences) == 1 and target.missing_segments:
                reasons.append(_reason(
                    REASON_DUPLICATE_MATCH,
                    "语料不完整，当前仅见 1 处可见命中，不能排除缺失段中存在重复原句",
                    match_count_visible=1,
                    lines=[o.line for o in occurrences],
                ))

        for occ in occurrences:
            citation = build_citation(target, occ, excerpt)
            repository.save_citation(citation)
            candidates.append(citation)

        # 跨版本核对：同一裸句在其他已入库版本中的重复情况，作为「字符串不可区分来源」的旁证。
        for other in all_versions:
            if other.version_id == target.version_id:
                continue
            other_occ = other.occurrences(excerpt)
            if other_occ:
                cross_version.append({
                    "text_version": other.version_id,
                    "label": other.label,
                    "occurrence_count": len(other_occ),
                    "lines": [o.line for o in other_occ],
                })
    else:
        # 没有指定目标版本时，在全部已入库版本中寻找候选。
        for version in all_versions:
            occs = version.occurrences(excerpt)
            for occ in occs:
                citation = build_citation(version, occ, excerpt)
                repository.save_citation(citation)
                candidates.append(citation)
        if candidates:
            status = STATUS_VERIFIED if len(candidates) == 1 else STATUS_PENDING
            if len(candidates) > 1:
                reasons.append(_reason(
                    REASON_DUPLICATE_MATCH,
                    f"该摘录在已入库原文中共有 {len(candidates)} 处命中，需指定版本与出现序号",
                ))
        else:
            status = STATUS_NOT_FOUND
            reasons.append(_reason(REASON_NO_MATCH, "所有已入库版本均未找到该摘录"))

    return {
        "resolution_id": resolution_id,
        "target_kind": target_kind,
        "target_ref": target_ref,
        "excerpt": excerpt,
        "status": status,
        "status_label": STATUS_LABELS[status],
        "reasons": reasons,
        "candidates": candidates,
        "cross_version_matches": cross_version,
        "locked_citation_id": None,
        "position_verified": status == STATUS_VERIFIED and not reasons,
    }


def evidence_summary(resolution: dict[str, Any]) -> dict[str, Any]:
    """交给审批人的证据摘要：定位引用，或旧摘录的待核理由 + 候选。"""
    locked_id = resolution.get("locked_citation_id")
    locked_candidate = next(
        (c for c in resolution.get("candidates", []) if c["citation_id"] == locked_id),
        None,
    )
    if locked_candidate:
        return {
            "evidence_type": "locatable_citation",
            "basis": "locked_position",
            "citation": locked_candidate,
            "pending_reasons": [],
        }
    verified = resolution.get("status") == STATUS_VERIFIED and resolution.get("candidates")
    if verified:
        return {
            "evidence_type": "locatable_citation",
            "basis": "unique_match",
            "citation": resolution["candidates"][0],
            "pending_reasons": [],
        }
    return {
        "evidence_type": "legacy_excerpt_pending",
        "basis": "receipt_and_excerpt_only",
        "excerpt": resolution.get("excerpt"),
        "status": resolution.get("status"),
        "status_label": resolution.get("status_label"),
        "pending_reasons": resolution.get("reasons", []),
        "candidates": resolution.get("candidates", []),
        "cross_version_matches": resolution.get("cross_version_matches", []),
        "note": "旧协议摘录缺少唯一匹配或原文不全，位置待补证；不得伪造坐标。"
        "采纳回执可证明切换前请求已被接收，审批人应据此证据决定是否受理。",
    }
