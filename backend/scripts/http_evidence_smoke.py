#!/usr/bin/env python3
"""对运行中的审查台执行证据协议迁移的 HTTP 端到端冒烟。

用法：

    cd backend
    WORKBENCH_DB=runtime/demo_http.sqlite3 .venv/bin/uvicorn app.main:app --port 8011 &
    .venv/bin/python scripts/http_evidence_smoke.py --base-url http://127.0.0.1:8011

脚本只依赖标准库，按题述顺序调用真实 HTTP 接口并断言关键事实。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

SENTENCE = "甲方有权根据自身业务需要随时单方解除本合同，无需说明理由，且不承担任何违约责任。"
RECEIPT_ID = "RCPT-ADOPT-20260920-0007"
OLD_APPROVAL_ID = 7001
RESOLUTION_ID = "RES-LEGACY-REPL-OLD-0007"
DEFAULT_FIXTURE = Path(__file__).resolve().parents[1] / "legacy_fixture"


class Client:
    def __init__(self, base_url: str):
        self.base = base_url.rstrip("/")
        self.failures: list[str] = []
        self.passes = 0

    def call(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base}{path}", data=data, method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def check(self, name: str, condition: bool, detail=""):
        if condition:
            self.passes += 1
            print(f"[PASS] {name}")
        else:
            self.failures.append(f"{name} — {detail}")
            print(f"[FAIL] {name} — {detail}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--legacy-dir", default=str(DEFAULT_FIXTURE))
    args = parser.parse_args()
    c = Client(args.base_url)

    status, health = c.call("GET", "/api/health")
    c.check("健康检查", status == 200 and health.get("ok") is True, (status, health))

    # 1) 首次迁移（夹具包 v1 缺 seg-09）
    status, rep = c.call("POST", "/api/migration/run", {"legacy_dir": args.legacy_dir})
    report = rep.get("report", {})
    c.check("首次迁移 200", status == 200, (status, rep))
    c.check("恢复旧回执 1 笔", report.get("receipts", {}).get("restored") == 1, report.get("receipts"))
    c.check("登记 seg-09 缺失", any("seg-09" in i for i in report.get("issues", [])), report.get("issues"))

    status, receipt = c.call("GET", f"/api/migration/receipts/{RECEIPT_ID}")
    c.check("旧审批入口可读回执", status == 200 and receipt.get("receipt_hash_verified") is True, receipt)

    # 2) 新版同句两处定位 + 引用回查
    status, located = c.call("POST", "/api/evidence/locate",
                             {"version_id": "CONT-0001-v2", "quote": SENTENCE})
    c.check("v2 同句两处", status == 200 and located.get("occurrence_count") == 2, located)
    status, cite_resp = c.call("POST", "/api/evidence/citations",
                               {"version_id": "CONT-0001-v2", "quote": SENTENCE, "occurrence_index": 1})
    cite = cite_resp.get("citation", {})
    cid = cite.get("citation_id", "")
    c.check("新引用指向 v2 第27行", cite.get("locator", {}).get("line") == 27, cite.get("locator"))
    status, got = c.call("GET", f"/api/evidence/citations/{cid}")
    c.check("引用实时核验命中", got.get("live_verification", {}).get("still_matches") is True, got.get("live_verification"))

    # 3) 同句新版摘录送另一笔审批
    status, created = c.call("POST", "/api/evidence/replacements", {
        "citation_id": cid, "risk_note": "单方解约权不平衡（高风险）",
        "fix_plan": "平衡解除权，提前30日书面通知", "owner": "张法务"})
    new_repl_id = created.get("entry", {}).get("id")
    c.check("证据型建议登记", status == 200 and new_repl_id is not None, created)
    status, adopted = c.call("POST", f"/api/replacement/{new_repl_id}/actions", {"action": "采纳建议"})
    c.check("新建议采纳", status == 200 and adopted.get("ok") is True, adopted)
    status, approvals = c.call("GET", "/api/approval?size=200")
    new_appr = next((a for a in approvals.get("items", []) if a.get("_replacement_id") == new_repl_id), None)
    c.check("新审批节点生成且带引用证据",
            new_appr is not None
            and new_appr.get("_evidence_packet", {}).get("evidence_summary", {}).get("evidence_type") == "locatable_citation",
            new_appr and new_appr.get("_evidence_packet"))
    status, dec = c.call("POST", f"/api/approval/{new_appr['id']}/evidence-decision",
                         {"decision": "accept", "opinion": "引用可回查 v2 第27行，证据充分，受理。", "approver": "张法务"})
    c.check("新单审批受理", status == 200 and dec.get("entry", {}).get("status") == "已确认", dec)

    # 4) 核对旧单此时可办性：可读回执、位置待补证；先退回补证
    status, old_detail = c.call("GET", f"/api/approval/{OLD_APPROVAL_ID}")
    c.check("旧单详情含回执", status == 200 and old_detail.get("_receipt_id") == RECEIPT_ID, old_detail)
    status, sup = c.call("POST", f"/api/approval/{OLD_APPROVAL_ID}/evidence-decision",
                         {"decision": "supplement", "opinion": "原句两处重复且 v1 缺 seg-09，待补证。"})
    c.check("旧单可作退回补证", status == 200 and sup.get("entry", {}).get("流转状态") == "待补证", sup)

    # 5) 带修复目录重复迁移（overlay 补段）→ 两候选 → 锁定 → 再迁移保护 → 受理
    repair_dir = str(Path(args.legacy_dir) / "repair")
    status, repaired = c.call("POST", "/api/migration/run",
                              {"legacy_dir": args.legacy_dir, "repair_dir": repair_dir})
    rep2 = repaired.get("report", {})
    c.check("修复迁移无缺段", status == 200 and not any("seg-09" in i for i in rep2.get("issues", [])), rep2.get("issues"))
    status, lock = c.call("POST", f"/api/evidence/resolutions/{RESOLUTION_ID}/confirm-position",
                          {"citation_id": "CITE-0001v1-L21-O1", "confirmed_by": "张法务", "note": "与旧报告行21一致"})
    c.check("锁定 v1 第21行位置",
            status == 200 and lock.get("resolution", {}).get("locked_citation_id") == "CITE-0001v1-L21-O1", lock)
    status, rerun = c.call("POST", "/api/migration/run", {"legacy_dir": args.legacy_dir})
    c.check("重复迁移成功且幂等", status == 200 and rerun.get("report", {}).get("receipts", {}).get("skipped_existing") == 1, rerun)
    status, old_acc = c.call("POST", f"/api/approval/{OLD_APPROVAL_ID}/evidence-decision",
                             {"decision": "accept", "opinion": "位置已锁定，回执完整，属旧协议已受理事项，同意受理。"})
    c.check("旧单补证后受理", status == 200 and old_acc.get("entry", {}).get("status") == "已确认", old_acc)

    print(f"\nHTTP 冒烟：{c.passes} 项通过，{len(c.failures)} 项失败")
    if c.failures:
        for f in c.failures:
            print(" -", f)
        return 1
    print("HTTP SMOKE ALL PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
