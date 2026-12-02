"""证据协议迁移测试：回执恢复、定位引用、重复原句分离、缺段待补证、
修复后幂等与锁定保护、审批证据决定，以及 HTTP 端到端接口。

约定与 tests/conftest.py 一致：app 模块在测试函数内导入，
每个测试使用重建的 runtime/test_workbench.sqlite3。
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parents[1] / "legacy_fixture"
SENTENCE = "甲方有权根据自身业务需要随时单方解除本合同，无需说明理由，且不承担任何违约责任。"
RECEIPT_ID = "RCPT-ADOPT-20260920-0007"
OLD_CODE = "REPL-OLD-0007"
RESOLUTION_ID = f"RES-LEGACY-{OLD_CODE}"


@pytest.fixture
def package_dir(tmp_path: Path) -> Path:
    """复制出厂迁移包到临时目录，修复动作只作用于副本。"""
    target = tmp_path / "legacy_package"
    shutil.copytree(FIXTURE, target)
    return target


def _migrate(package: Path, repair_dir: str | None = None):
    from app.evidence.migration import MigrationService
    from app.evidence.repository import EvidenceRepository

    repo = EvidenceRepository()
    return MigrationService(repo), repo


# ============================================================
# 1. 夹具坐标：版本差异、重复句、缺失段、修复覆盖
# ============================================================
def test_fixture_coordinates_and_missing_segment():
    from app.evidence.corpus import CorpusLoader

    v1 = CorpusLoader.load_version_dir(FIXTURE / "texts" / "CONT-0001" / "v1")
    assert v1.complete is False
    assert [m["segment_id"] for m in v1.missing_segments] == ["seg-09"]
    occ_v1 = v1.occurrences(SENTENCE)
    assert len(occ_v1) == 1
    assert occ_v1[0].line == 21 and occ_v1[0].column == 1

    v2 = CorpusLoader.load_version_dir(FIXTURE / "texts" / "CONT-0001" / "v2")
    assert v2.complete is True
    occ_v2 = v2.occurrences(SENTENCE)
    assert [(o.line, o.column, o.index) for o in occ_v2] == [(27, 1, 1), (31, 6, 2)]

    # 修复覆盖件补回 seg-09 后，v1 出现两处（第21、25行）
    v1_repaired = CorpusLoader.load_version_dir(
        FIXTURE / "texts" / "CONT-0001" / "v1",
        overlay_dirs=[FIXTURE / "repair"],
    )
    assert v1_repaired.complete is True
    assert sorted(o.line for o in v1_repaired.occurrences(SENTENCE)) == [21, 25]


# ============================================================
# 2. 旧回执恢复一笔已受理未办完建议，且幂等不重复受理
# ============================================================
def test_receipt_restore_idempotent(package_dir: Path):
    from app.store import store

    mig, repo = _migrate(package_dir)
    report = mig.run(package_dir)

    assert report["status"] == "completed"
    assert report["receipts"]["restored"] == 1
    assert report["receipt_checks"][0]["receipt_hash_verified"] is True
    assert report["receipt_checks"][0]["excerpt_sha256_verified"] is True

    old_repl = store.find("replacement", 9001)
    old_appr = store.find("approval", 7001)
    assert old_repl is not None and old_repl["原文摘录"] == SENTENCE
    assert old_repl["_legacy_receipt_id"] == RECEIPT_ID
    assert old_repl["_receipt"]["receipt_hash_verified"] is True
    assert old_appr is not None and old_appr["_receipt_id"] == RECEIPT_ID
    assert old_appr["流转状态"] == "待审批"
    assert old_appr["_replacement_id"] == 9001

    # 位置解析：缺段 + 仅见一处临时命中 → 待补证，无锁定位置
    resolution = repo.get_resolution(RESOLUTION_ID)
    assert resolution["status"] == "pending_evidence"
    codes = [r["code"] for r in resolution["reasons"]]
    assert "MISSING_TEXT_SEGMENT" in codes
    assert resolution["locked_citation_id"] is None
    assert len(resolution["candidates"]) == 1
    assert resolution["candidates"][0]["locator"]["provisional"] is True

    # 再次迁移：按回执跳过，业务记录不重复
    second = mig.run(package_dir)
    assert second["receipts"]["restored"] == 0
    assert second["receipts"]["skipped_existing"] == 1
    assert sum(1 for r in store.rows("replacement") if r.get("_legacy_receipt_id") == RECEIPT_ID) == 1
    assert sum(1 for r in store.rows("approval") if r.get("_receipt_id") == RECEIPT_ID) == 1
    assert len(repo.list_receipts()) == 1


# ============================================================
# 2b. 对回执恢复单再次调用通用「采纳建议」不得重复受理
# ============================================================
def test_legacy_restored_adoption_cannot_be_reaccepted(package_dir: Path):
    from app.store import store
    from app.services.replacement import ReplacementService

    mig, _ = _migrate(package_dir)
    mig.run(package_dir)

    entry, msg = ReplacementService().run_action(9001, "采纳建议")
    assert entry is None
    assert RECEIPT_ID in msg and "重复受理" in msg

    approval_count = sum(1 for r in store.rows("approval") if r.get("_receipt_id") == RECEIPT_ID)
    assert approval_count == 1


# ============================================================
# 3. 新版定位引用区分重复原句，并能回查同一版原文
# ============================================================
def test_new_citations_disambiguate_duplicates_and_drift(package_dir: Path):
    from app.evidence.service import EvidenceService

    mig, _ = _migrate(package_dir)
    mig.run(package_dir)
    svc = EvidenceService()

    located = svc.locate("CONT-0001-v2", SENTENCE)
    assert located["occurrence_count"] == 2

    cite1 = svc.create_citation("CONT-0001-v2", SENTENCE, 1)
    cite2 = svc.create_citation("CONT-0001-v2", SENTENCE, 2)
    assert cite1["citation_id"] != cite2["citation_id"]
    assert cite1["locator"]["line"] == 27 and cite1["locator"]["start"] == 682
    assert cite2["locator"]["line"] == 31 and cite2["locator"]["column"] == 6

    # 凭引用回查同一版原文的具体行
    source = svc.source("CONT-0001-v2", line=27, context_lines=0)
    assert source["window"]["lines"][0]["text"] == SENTENCE
    verified = svc.verify_citation(cite1["citation_id"])
    assert verified["live_verification"]["still_matches"] is True

    # 旧报告行号 21 来自 v1；同一行号在 v2 是另一条条款（版本漂移）
    line21_v2 = svc.source("CONT-0001-v2", line=21, context_lines=0)["window"]["lines"][0]["text"]
    assert "违约金上限" in line21_v2 and SENTENCE not in line21_v2

    # 确定性 ID：重复创建同一出现得到同一引用
    again = svc.create_citation("CONT-0001-v2", SENTENCE, 1)
    assert again["citation_id"] == cite1["citation_id"]


# ============================================================
# 3b. 版本扫描结果原生携带定位引用（重复命中分开）
# ============================================================
def test_scan_version_attaches_citations(package_dir: Path):
    from app.evidence.service import EvidenceService

    mig, _ = _migrate(package_dir)
    mig.run(package_dir)
    result = EvidenceService().scan_version("CONT-0001-v2")
    assert result["findings_count"] > 0
    unilateral = next(f for f in result["findings"] if f["rule_id"] == "R008")
    lines = sorted(c["locator"]["line"] for c in unilateral["citations"])
    assert lines == [27, 31], lines
    assert all(c["protocol"] == "evidence-citation/v2" for c in unilateral["citations"])


# ============================================================
# 4. 新证据建议采纳 → 审批携带定位引用 → 受理 → 签章
# ============================================================
def test_evidence_replacement_adoption_and_acceptance(package_dir: Path):
    from app.evidence.service import EvidenceService
    from app.services.replacement import ReplacementService
    from app.services.approval import ApprovalService
    from app.store import store

    mig, _ = _migrate(package_dir)
    mig.run(package_dir)
    svc = EvidenceService()
    cite = svc.create_citation("CONT-0001-v2", SENTENCE, 1)

    repl = svc.create_evidence_replacement(
        citation_id=cite["citation_id"],
        risk_note="单方解约权不平衡（高风险）",
        fix_plan="平衡解除权，提前30日通知",
        owner="张法务",
    )
    assert repl["_evidence_citation_id"] == cite["citation_id"]

    adopted, msg = ReplacementService().run_action(repl["id"], "采纳建议")
    assert adopted is not None, msg
    approvals = [a for a in store.rows("approval") if a.get("_replacement_id") == repl["id"]]
    assert len(approvals) == 1
    approval = approvals[0]
    packet = approval["_evidence_packet"]
    assert packet["evidence_summary"]["evidence_type"] == "locatable_citation"
    assert packet["citation"]["citation_id"] == cite["citation_id"]

    decided, dmsg = ApprovalService().decide_with_evidence(
        approval["id"], "accept", "引用可回查 v2 第27行，同意受理。", "张法务")
    assert decided is not None, dmsg
    assert decided["status"] == "已确认"
    stamps = [s for s in store.rows("stamp") if s.get("_approval_id") == approval["id"]]
    assert len(stamps) == 1


# ============================================================
# 5. 修复段后重复迁移：两处候选；锁定位置不被覆盖；旧单可受理
# ============================================================
def test_repair_rerun_lock_protects_verified_position(package_dir: Path):
    from app.evidence.service import EvidenceService
    from app.services.approval import ApprovalService
    from app.store import store

    mig, repo = _migrate(package_dir)
    mig.run(package_dir)

    # 找回缺失段并放入工作副本
    recovered = FIXTURE / "repair" / "seg-09-第七条-解除后果.txt"
    target = package_dir / "texts" / "CONT-0001" / "v1" / "segments" / "seg-09-第七条-解除后果.txt"
    shutil.copyfile(recovered, target)

    second = mig.run(package_dir)
    assert not any("seg-09" in i for i in second["issues"])
    resolution = repo.get_resolution(RESOLUTION_ID)
    assert sorted(c["locator"]["line"] for c in resolution["candidates"]) == [21, 25]

    svc = EvidenceService()
    lock_id = resolution["candidates"][0]["citation_id"]
    locked = svc.confirm_position(
        RESOLUTION_ID, citation_id=lock_id, confirmed_by="张法务", note="与旧报告行21一致")
    assert locked["locked_citation_id"] == lock_id

    # 再迁移：锁定位置受保护
    mig.run(package_dir)
    after = repo.get_resolution(RESOLUTION_ID)
    assert after["locked_citation_id"] == lock_id

    old_approval = store.find("approval", 7001)
    packet_summary = old_approval["_evidence_packet"]["evidence_summary"]
    assert packet_summary["basis"] == "locked_position"
    assert packet_summary["citation"]["citation_id"] == lock_id

    decided, msg = ApprovalService().decide_with_evidence(
        7001, "accept", "位置已锁定，回执完整，同意受理。", "张法务")
    assert decided is not None, msg
    assert decided["status"] == "已确认"
    stamps = [s for s in store.rows("stamp") if s.get("_approval_id") == 7001]
    assert len(stamps) == 1


# ============================================================
# 6. 旧单在缺证阶段可作补证决定，且证据检查如实报告
# ============================================================
def test_old_order_supplement_decision_at_checkpoint(package_dir: Path):
    from app.services.approval import ApprovalService

    mig, _ = _migrate(package_dir)
    mig.run(package_dir)

    check = ApprovalService._check_evidence(7001)
    assert check["evidence_present"] is True
    assert check["receipt_id"] == RECEIPT_ID
    assert check["citation_verified"] is False
    assert "MISSING_TEXT_SEGMENT" in check["pending_reason_codes"]

    decided, msg = ApprovalService().decide_with_evidence(
        7001, "supplement", "重复且缺段，先补证。", "张法务")
    assert decided is not None, msg
    assert decided["流转状态"] == "待补证"
    assert decided["_evidence_decisions"][-1]["decision"] == "supplement"


# ============================================================
# 7. 完整叙事场景（39 项检查）一键通过
# ============================================================
def test_full_narrative_scenario(tmp_path: Path):
    from app.evidence.scenario import run_scenario

    report = run_scenario(tmp_path / "scenario_work", verbose=False)
    assert report["ok"] is True, [c for c in report["checks"] if not c["ok"]]
    assert report["checks_passed"] == report["checks_total"] == 39
    answer = report["key_answer"]
    assert answer["old_order_handleable_at_checkpoint"] is True
    assert answer["new_order"]["citation_id"].startswith("CITE-0001v2-L27")
    assert answer["old_order_final"]["locked_citation_id"].startswith("CITE-0001v1-L21")


# ============================================================
# 8. HTTP 端到端：路由顺序、迁移接口、审批决定
# ============================================================
def test_http_evidence_flow(package_dir: Path):
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    health = client.get("/api/health")
    assert health.status_code == 200 and health.json()["ok"] is True

    # 首次迁移（缺段）
    resp = client.post("/api/migration/run", json={"legacy_dir": str(package_dir)})
    assert resp.status_code == 200, resp.text
    report = resp.json()["report"]
    assert report["receipts"]["restored"] == 1

    # 回执查询
    r = client.get(f"/api/migration/receipts/{RECEIPT_ID}")
    assert r.status_code == 200
    assert r.json()["receipt_hash_verified"] is True

    # 版本与定位
    versions = client.get("/api/evidence/versions")
    assert versions.status_code == 200 and versions.json()["total"] == 2
    located = client.post("/api/evidence/locate",
                          json={"version_id": "CONT-0001-v2", "quote": SENTENCE})
    assert located.status_code == 200 and located.json()["occurrence_count"] == 2
    cite = client.post("/api/evidence/citations",
                       json={"version_id": "CONT-0001-v2", "quote": SENTENCE, "occurrence_index": 1})
    assert cite.status_code == 200
    citation_id = cite.json()["citation"]["citation_id"]
    got = client.get(f"/api/evidence/citations/{citation_id}")
    assert got.status_code == 200 and got.json()["live_verification"]["still_matches"] is True

    # 登记证据建议并采纳
    created = client.post("/api/evidence/replacements", json={
        "citation_id": citation_id, "risk_note": "单方解约高风险",
        "fix_plan": "平衡解除权", "owner": "张法务"})
    assert created.status_code == 200, created.text
    new_repl_id = created.json()["entry"]["id"]
    adopted = client.post(f"/api/replacement/{new_repl_id}/actions", json={"action": "采纳建议"})
    assert adopted.status_code == 200 and adopted.json()["ok"] is True

    approvals = client.get("/api/approval", params={"size": 200}).json()["items"]
    new_appr = next(a for a in approvals if a.get("_replacement_id") == new_repl_id)
    decision = client.post(f"/api/approval/{new_appr['id']}/evidence-decision",
                           json={"decision": "accept", "opinion": "引用可回查，受理。", "approver": "张法务"})
    assert decision.status_code == 200 and decision.json()["ok"] is True
    assert decision.json()["entry"]["status"] == "已确认"

    # 旧单：先补证
    sup = client.post("/api/approval/7001/evidence-decision",
                      json={"decision": "supplement", "opinion": "缺段+重复，待补证。"})
    assert sup.status_code == 200 and sup.json()["entry"]["流转状态"] == "待补证"

    # 带修复目录重复迁移（overlay 补回 seg-09）
    repaired = client.post("/api/migration/run", json={
        "legacy_dir": str(package_dir), "repair_dir": str(FIXTURE / "repair")})
    assert repaired.status_code == 200
    assert not any("seg-09" in i for i in repaired.json()["report"]["issues"])

    # 锁定第21行候选（确定性 ID）
    lock = client.post("/api/evidence/resolutions/RES-LEGACY-REPL-OLD-0007/confirm-position",
                       json={"citation_id": "CITE-0001v1-L21-O1", "confirmed_by": "张法务"})
    assert lock.status_code == 200, lock.text
    assert lock.json()["resolution"]["locked_citation_id"] == "CITE-0001v1-L21-O1"

    # 再迁移不覆盖锁定
    again = client.post("/api/migration/run", json={"legacy_dir": str(package_dir)})
    assert again.status_code == 200
    runs = client.get("/api/migration/runs").json()
    assert runs["total"] >= 3

    # 旧单受理
    accept_old = client.post("/api/approval/7001/evidence-decision",
                             json={"decision": "accept", "opinion": "位置锁定，回执完整，受理。"})
    assert accept_old.status_code == 200
    assert accept_old.json()["entry"]["status"] == "已确认"

    # 通用资源接口仍可读取恢复的旧记录（旧审批入口）
    old_detail = client.get("/api/approval/7001")
    assert old_detail.status_code == 200
    assert old_detail.json()["_receipt_id"] == RECEIPT_ID

    # 非法审批决定返回 400
    bad_decision = client.post("/api/approval/7001/evidence-decision",
                               json={"decision": "maybe", "opinion": ""})
    assert bad_decision.status_code == 400


# ============================================================
# 9. 迁移包缺失时给出明确错误
# ============================================================
def test_missing_package_raises(tmp_path: Path):
    from app.evidence.migration import MigrationService, MigrationPackageError

    svc = MigrationService()
    with pytest.raises(MigrationPackageError):
        svc.run(tmp_path / "does_not_exist")
