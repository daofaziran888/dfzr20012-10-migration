#!/usr/bin/env python3
"""证据协议迁移端到端场景的独立运行入口。

用法（在 backend/ 目录下）：

    .venv/bin/python scripts/evidence_scenario.py

使用独立数据库 runtime/evidence_scenario.sqlite3 与工作副本 runtime/scenario_work/，
不影响默认工作台数据库；所有检查通过时退出码为 0。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

# 必须在导入 app.store 之前指定独立数据库。
DB_PATH = BACKEND_ROOT / "runtime" / "evidence_scenario.sqlite3"
WORK_DIR = BACKEND_ROOT / "runtime" / "scenario_work"
os.environ["WORKBENCH_DB"] = str(DB_PATH)

if DB_PATH.exists():
    DB_PATH.unlink()
shutil.rmtree(WORK_DIR, ignore_errors=True)

from app.evidence.scenario import run_scenario  # noqa: E402


def main() -> int:
    report = run_scenario(WORK_DIR, verbose=True)
    out = BACKEND_ROOT / "runtime" / "evidence_scenario_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结构化报告已写入：{out}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
