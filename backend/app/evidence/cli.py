"""证据协议迁移命令行。

子命令：

- ``migrate``         把存量迁移包装入当前 WORKBENCH_DB（默认 legacy_fixture/）
- ``restore-receipt`` 用指定旧采纳回执恢复单笔已受理未办完建议
- ``scenario``        运行完整端到端验收场景（独立库，见 scripts/evidence_scenario.py）

示例：

    cd backend
    .venv/bin/python -m app.evidence.cli migrate
    .venv/bin/python -m app.evidence.cli migrate --repair-dir legacy_fixture/repair
    .venv/bin/python -m app.evidence.cli restore-receipt --receipt-id RCPT-ADOPT-20260920-0007
    .venv/bin/python -m app.evidence.cli scenario
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

# 未显式指定数据库时，CLI 默认使用工作台运行库；scenario 子命令会走独立脚本。
os.environ.setdefault("WORKBENCH_DB", "runtime/workbench.sqlite3")

from app.evidence.migration import DEFAULT_LEGACY_DIR, MigrationService  # noqa: E402
from app.evidence.repository import EvidenceRepository  # noqa: E402


def _print_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.evidence.cli", description="证据协议迁移工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_migrate = sub.add_parser("migrate", help="迁移存量证据包")
    p_migrate.add_argument("--legacy-dir", default=str(DEFAULT_LEGACY_DIR))
    p_migrate.add_argument("--repair-dir", default=None)

    p_restore = sub.add_parser("restore-receipt", help="按旧采纳回执恢复单笔建议")
    p_restore.add_argument("--receipt-id", required=True)
    p_restore.add_argument("--legacy-dir", default=str(DEFAULT_LEGACY_DIR))
    p_restore.add_argument("--repair-dir", default=None)

    sub.add_parser("scenario", help="运行端到端验收场景（独立数据库）")

    args = parser.parse_args(argv)

    if args.command == "scenario":
        script = Path(__file__).resolve().parents[2] / "scripts" / "evidence_scenario.py"
        return subprocess.run([sys.executable, str(script)], cwd=str(Path(__file__).resolve().parents[2])).returncode

    # 业务模块与证据登记表共用 WORKBENCH_DB（默认 runtime/workbench.sqlite3）。
    repo = EvidenceRepository(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
    service = MigrationService(repo)

    if args.command == "migrate":
        report = service.run(args.legacy_dir, args.repair_dir)
        _print_json(report)
        return 0 if report["status"] == "completed" else 1

    if args.command == "restore-receipt":
        result = service.restore_receipt(args.receipt_id, args.legacy_dir, args.repair_dir)
        _print_json({
            "ok": True,
            "replacement": {"id": result["replacement"].get("id"),
                           "登记编号": result["replacement"].get("登记编号"),
                           "原文摘录": result["replacement"].get("原文摘录")},
            "approval": {"id": result["approval"].get("id"),
                         "登记编号": result["approval"].get("登记编号"),
                         "流转状态": result["approval"].get("流转状态")},
            "resolution": result["resolution_brief"],
            "receipt_check": result["receipt_check"],
        })
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
