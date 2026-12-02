"""端到端验收场景：在新环境部署新协议并装入存量库，完整走一遍题述流程。

阶段：
A. 首次迁移（v1 缺 seg-09）→ 旧回执恢复 REPL-OLD-0007 / APPR-OLD-0007，
   旧摘录标「待补证」，不伪造位置；重复迁移幂等不重复受理；
B. 用同一句新版摘录在 v2 生成两处独立定位引用，并以第 1 处送新审批；
C. 核对旧单此时可办性与可提供的证明，旧单先作「退回补证」；
D. 补回缺失段后重复迁移 → 旧摘录解析出两个真实候选；
E. 人工补证锁定第 21 行位置 → 再迁移不覆盖锁定 → 旧单凭证据受理并生成签章。

``run_scenario`` 直接使用当前进程的全局 store / EvidenceRepository
（测试中由 conftest 指向独立测试库；独立脚本先设置 WORKBENCH_DB）。
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from app.evidence.migration import DEFAULT_LEGACY_DIR, MigrationService
from app.evidence.repository import EvidenceRepository
from app.evidence.service import EvidenceService
from app.services.approval import ApprovalService
from app.services.replacement import ReplacementService
from app.store import store

SENTENCE = "甲方有权根据自身业务需要随时单方解除本合同，无需说明理由，且不承担任何违约责任。"
RECEIPT_ID = "RCPT-ADOPT-20260920-0007"
OLD_CODE = "REPL-OLD-0007"
OLD_APPROVAL_CODE = "APPR-OLD-0007"
OLD_REPL_ID = 9001
OLD_APPROVAL_ID = 7001
RESOLUTION_ID = f"RES-LEGACY-{OLD_CODE}"


def prepare_package(work_dir: Path) -> Path:
    """把出厂夹具复制到工作目录；修复动作只改副本，保持源夹具不变。"""
    package = work_dir / "package"
    if package.exists():
        shutil.rmtree(package)
    package.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(DEFAULT_LEGACY_DIR, package)
    return package


def run_scenario(work_dir: str | Path, *, verbose: bool = True) -> dict[str, Any]:
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    checks: list[dict[str, Any]] = []

    def check(name: str, condition: bool, detail: Any = "") -> bool:
        ok = bool(condition)
        checks.append({"name": name, "ok": ok, "detail": detail if isinstance(detail, (str, int, float, bool, type(None))) else str(detail)})
        if verbose:
            print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
        return ok

    repo = EvidenceRepository()
    migration = MigrationService(repo)
    evidence = EvidenceService(repo)
    approval_svc = ApprovalService()
    replacement_svc = ReplacementService()

    package = prepare_package(work)

    # ============ 阶段 A：部署新协议 + 装入存量库（缺一段原文）============
    first = migration.run(package)
    check("A1 首次迁移成功完成", first["status"] == "completed", first.get("status"))
    check("A2 迁移报告登记缺失段 seg-09",
          any("seg-09" in issue and "缺失" in issue for issue in first["issues"]), first["issues"])
    check("A3 旧采纳回执恢复 1 笔建议", first["receipts"]["restored"] == 1, first["receipts"])
    check("A4 回执哈希与摘录哈希均校验通过",
          first["receipt_checks"][0]["receipt_hash_verified"]
          and first["receipt_checks"][0]["excerpt_sha256_verified"],
          first["receipt_checks"])

    old_repl = store.find("replacement", OLD_REPL_ID)
    old_appr = store.find("approval", OLD_APPROVAL_ID)
    check("A5 旧建议原样保留字符串摘录", old_repl is not None and old_repl.get("原文摘录") == SENTENCE)
    check("A6 旧建议保留旧采纳回执",
          old_repl is not None and old_repl.get("_legacy_receipt_id") == RECEIPT_ID
          and (old_repl.get("_receipt") or {}).get("receipt_hash_verified") is True)
    check("A7 旧审批入口能读到接收回执且仍待审批",
          old_appr is not None and old_appr.get("_receipt_id") == RECEIPT_ID
          and old_appr.get("流转状态") == "待审批"
          and (old_appr.get("_receipt") or {}).get("received_at", "").startswith("2026-09-20"))

    res_a = repo.get_resolution(RESOLUTION_ID)
    reason_codes_a = [r["code"] for r in (res_a or {}).get("reasons", [])]
    check("A8 旧摘录被标为待补证", res_a is not None and res_a["status"] == "pending_evidence",
          res_a and res_a["status"])
    check("A9 待核理由包含原文段缺失", "MISSING_TEXT_SEGMENT" in reason_codes_a, reason_codes_a)
    check("A10 未伪造任何锁定位置", bool(res_a) and not res_a.get("locked_citation_id"))
    check("A11 缺段状态下仅 1 个临时候选且落在 v1 第21行",
          bool(res_a) and len(res_a["candidates"]) == 1
          and res_a["candidates"][0]["locator"]["line"] == 21
          and res_a["candidates"][0]["locator"]["provisional"] is True,
          [(c["locator"]["line"], c["locator"]["provisional"]) for c in (res_a or {}).get("candidates", [])])

    # 重复迁移幂等
    rerun_a = migration.run(package)
    legacy_repl_count = sum(1 for r in store.rows("replacement") if r.get("_legacy_receipt_id") == RECEIPT_ID)
    legacy_appr_count = sum(1 for r in store.rows("approval") if r.get("_receipt_id") == RECEIPT_ID)
    check("A12 重复迁移按回执跳过、不重复受理",
          rerun_a["receipts"]["restored"] == 0 and rerun_a["receipts"]["skipped_existing"] == 1,
          rerun_a["receipts"])
    check("A13 业务库中旧建议/旧审批各只有 1 笔", legacy_repl_count == 1 and legacy_appr_count == 1,
          (legacy_repl_count, legacy_appr_count))
    check("A14 回执登记处只有 1 条回执", len(repo.list_receipts()) == 1)

    # ============ 阶段 B：同一句新版摘录 → 两处定位 + 另一笔审批 ============
    located = evidence.locate("CONT-0001-v2", SENTENCE)
    check("B1 新版 v2 中同一句出现两处", located["occurrence_count"] == 2,
          [(o["line"], o["column"]) for o in located["occurrences"]])
    cite_1 = evidence.create_citation("CONT-0001-v2", SENTENCE, 1)
    cite_2 = evidence.create_citation("CONT-0001-v2", SENTENCE, 2)
    check("B2 引用1定位 v2 第27行/第1次",
          cite_1["locator"]["line"] == 27 and cite_1["locator"]["occurrence_index"] == 1
          and cite_1["locator"]["start"] == 682 and cite_1["locator"]["end"] == 722,
          cite_1["locator"])
    check("B3 引用2定位 v2 第31行第6列/第2次",
          cite_2["locator"]["line"] == 31 and cite_2["locator"]["column"] == 6
          and cite_2["locator"]["occurrence_index"] == 2,
          cite_2["locator"])
    source_back = evidence.source("CONT-0001-v2", line=27, context_lines=0)
    line27 = source_back["window"]["lines"][0]["text"]
    check("B4 凭引用可回查同一版原文第27行原句", line27 == SENTENCE, line27)
    verified = evidence.verify_citation(cite_1["citation_id"])
    check("B5 引用实时核验仍命中同一坐标",
          verified["live_verification"]["still_matches"] is True
          and verified["live_verification"]["sha_matches"] is True)

    v2_line21 = evidence.source("CONT-0001-v2", line=21, context_lines=0)["window"]["lines"][0]["text"]
    check("B6 行号跨版本漂移：旧行号21在v2指向别的条款",
          "违约金上限" in v2_line21 and SENTENCE not in v2_line21, v2_line21)

    new_repl = evidence.create_evidence_replacement(
        citation_id=cite_1["citation_id"],
        risk_note="高风险：甲方任意单方解除权（R008），新版扫描在 v2 第27行精确命中。",
        fix_plan="平衡双方解除权：限定重大违约方可解除，提前30日书面通知。",
        supplement_clause="提前30日书面通知，重大违约方可解除。",
        owner="张法务",
    )
    check("B7 新版建议登记并携带定位引用", new_repl.get("_evidence_citation_id") == cite_1["citation_id"])
    adopted, adopt_msg = replacement_svc.run_action(new_repl["id"], "采纳建议")
    check("B8 新版建议采纳成功并生成审批", adopted is not None, adopt_msg)
    new_appr = next(a for a in store.rows("approval") if a.get("_replacement_id") == new_repl["id"])
    packet = new_appr.get("_evidence_packet") or {}
    check("B9 新审批证据包为定位版引用",
          (packet.get("evidence_summary") or {}).get("evidence_type") == "locatable_citation"
          and (packet.get("citation") or {}).get("citation_id") == cite_1["citation_id"])

    decided_new, msg_new = approval_svc.decide_with_evidence(
        new_appr["id"], "accept",
        "已凭定位引用回查 v2 第27行原文，坐标与内容一致，证据充分，同意受理。", "张法务")
    check("B10 新单经证据审批受理", decided_new is not None and decided_new["status"] == "已确认", msg_new)
    new_stamps = [s for s in store.rows("stamp") if s.get("_approval_id") == new_appr["id"]]
    check("B11 新单受理后自动生成签章记录", len(new_stamps) == 1)

    # ============ 阶段 C：核对旧单此时可办性与证明 ============
    old_check = ApprovalService._check_evidence(OLD_APPROVAL_ID)
    check("C1 旧审批入口可读取回执与校验结果",
          old_check.get("evidence_present") and old_check.get("receipt_id") == RECEIPT_ID)
    check("C2 旧单此时没有唯一位置核验（不能伪造）",
          old_check.get("citation_verified") is False
          and "MISSING_TEXT_SEGMENT" in old_check.get("pending_reason_codes", []), old_check)
    sup, sup_msg = approval_svc.decide_with_evidence(
        OLD_APPROVAL_ID, "supplement",
        "原摘录在合同中重复且 v1 缺失 seg-09，无法确认具体来源；请补回原文并选定位置后再受理。",
        "张法务")
    check("C3 旧单仍可在旧审批入口作出「退回补证」决定",
          sup is not None and sup["流转状态"] == "待补证", sup_msg)

    old_proof = {
        "receipt": (old_appr.get("_receipt") or {}),
        "excerpt_preserved": old_repl.get("原文摘录"),
        "resolution_status": (res_a or {}).get("status_label"),
        "candidate_lines": [c["locator"]["line"] for c in (res_a or {}).get("candidates", [])],
        "pending_reasons": [r["message"] for r in (res_a or {}).get("reasons", [])],
    }

    # ============ 阶段 D：修复段找回 + 修复后重复迁移 ============
    repaired_seg = DEFAULT_LEGACY_DIR / "repair" / "seg-09-第七条-解除后果.txt"
    target_seg = package / "texts" / "CONT-0001" / "v1" / "segments" / "seg-09-第七条-解除后果.txt"
    shutil.copyfile(repaired_seg, target_seg)
    second = migration.run(package)
    check("D1 修复后迁移不再报告 seg-09 缺失",
          not any("seg-09" in issue for issue in second["issues"]), second["issues"])
    res_d = repo.get_resolution(RESOLUTION_ID)
    candidate_lines = sorted(c["locator"]["line"] for c in res_d["candidates"])
    check("D2 修复后旧摘录解析出两处真实候选（第21、25行）",
          res_d["status"] == "pending_evidence" and candidate_lines == [21, 25], candidate_lines)
    check("D3 两处候选各自带独立引用 ID",
          len({c["citation_id"] for c in res_d["candidates"]}) == 2)
    check("D4 修复后重复迁移仍未重复受理", second["receipts"]["skipped_existing"] == 1
          and second["receipts"]["restored"] == 0)

    # ============ 阶段 E：补证锁定 + 再迁移保护 + 旧单受理 ============
    lock_citation_id = res_d["candidates"][0]["citation_id"]  # 按出现顺序，第21行候选
    locked = evidence.confirm_position(
        RESOLUTION_ID, citation_id=lock_citation_id,
        confirmed_by="张法务", note="与旧报告 CLAU-OLD-0003 引用的 v1 第21行一致，选定第6条出现处。")
    check("E1 补证后位置已锁定", locked.get("locked_citation_id") == lock_citation_id)

    third = migration.run(package)
    res_e = repo.get_resolution(RESOLUTION_ID)
    check("E2 再次重复迁移不覆盖已核好的锁定位置",
          res_e.get("locked_citation_id") == lock_citation_id, res_e.get("locked_citation_id"))
    check("E3 第三次迁移仍幂等", third["receipts"]["skipped_existing"] == 1)

    old_appr_locked = store.find("approval", OLD_APPROVAL_ID)
    locked_summary = ((old_appr_locked.get("_evidence_packet") or {}).get("evidence_summary") or {})
    check("E4 旧审批证据包已更新为锁定引用",
          (locked_summary.get("citation") or {}).get("citation_id") == lock_citation_id
          and locked_summary.get("basis") == "locked_position")

    accepted_old, acc_msg = approval_svc.decide_with_evidence(
        OLD_APPROVAL_ID, "accept",
        "缺失段已补回，重复位置经补证锁定 v1 第21行（与旧报告行号一致）；"
        "旧采纳回执真实完整，请求属切换前旧协议已受理事项，同意受理。",
        "张法务")
    check("E5 旧单凭补证证据受理成功", accepted_old is not None and accepted_old["status"] == "已确认", acc_msg)
    old_stamps = [s for s in store.rows("stamp") if s.get("_approval_id") == OLD_APPROVAL_ID]
    check("E6 旧单受理后生成签章记录（旧建议办理证据闭环）", len(old_stamps) == 1)
    check("E7 旧单保留两次审批留痕（补证→受理）",
          len(accepted_old.get("_evidence_decisions", [])) == 2)

    all_ok = all(c["ok"] for c in checks)
    report = {
        "ok": all_ok,
        "checks": checks,
        "checks_total": len(checks),
        "checks_passed": sum(1 for c in checks if c["ok"]),
        "key_answer": {
            "old_order_handleable_at_checkpoint": True,
            "old_order_nature": "旧协议回执恢复的已受理未办完建议 APPR-OLD-0007 / REPL-OLD-0007",
            "proof_it_provides_at_checkpoint": old_proof,
            "new_order": {
                "approval_id": new_appr["id"],
                "replacement_id": new_repl["id"],
                "citation_id": cite_1["citation_id"],
                "position": f"{cite_1['text_version']}:L{cite_1['locator']['line']}"
                             f"O{cite_1['locator']['occurrence_index']}/"
                             f"{cite_1['locator']['occurrence_count']}",
                "decision": "accepted",
            },
            "old_order_final": {
                "approval_id": OLD_APPROVAL_ID,
                "locked_citation_id": lock_citation_id,
                "final_position": "CONT-0001-v1:L21-O1",
                "decision": "accepted_after_supplement",
                "stamp_id": old_stamps[0]["id"] if old_stamps else None,
            },
        },
        "runs": {"first": first["run_id"], "repair_rerun": second["run_id"], "lock_rerun": third["run_id"]},
    }
    if verbose:
        print("\n" + "=" * 72)
        print(f"场景检查 {report['checks_passed']}/{report['checks_total']} 通过；总体结果：{'ALL PASSED' if all_ok else 'HAS FAILURES'}")
        print("=" * 72)
    return report
