# 存量迁移证据包（legacy_fixture）

本目录是「条款扫描证据协议迁移」场景的**旧环境导出包**，用于在新环境部署
`evidence-citation/v2` 协议并装入存量数据库时，恢复切换前已取得采纳接收回执、
但尚无审批结果的修正建议 `REPL-OLD-0007`（回执 `RCPT-ADOPT-20260920-0007`，
旧审批入口 `APPR-OLD-0007`）。

## 目录内容

```text
legacy_fixture/
├── legacy_export.json            # 旧库导出：replacement / approval / adoption_receipts / scan_reports
├── README.md
├── texts/
│   └── CONT-0001/
│       ├── v1/                   # 旧协议报告 CLAU-OLD-0003 行号来源版本（excerpt-string/v1）
│       │   ├── manifest.json     # 段清单与完整版本的声明行号
│       │   └── segments/
│       │       ├── seg-01..seg-08、seg-10   # 在包内
│       │       └── seg-09-第七条-解除后果.txt  # 故意缺失：迁移中一段原文暂时不可用
│       └── v2/                   # 新协议定位版本（完整）：同一句解除条款出现两次
│           ├── manifest.json
│           └── segments/seg-01..seg-12
└── repair/
    ├── repair_manifest.json
    └── seg-09-第七条-解除后果.txt  # 修复件：补回 v1 缺失段
```

## 关键事实（验收场景）

- 被追踪原句 S：
  `甲方有权根据自身业务需要随时单方解除本合同，无需说明理由，且不承担任何违约责任。`
- v1（旧版，含修复段后完整）：S 出现 **2 次**，分别在第 21 行（第6条）与第 25 行
  （第7条，前缀“双方确认：”）。首次迁移包缺少 seg-09，只能在可用文本中见到第 21 行一处，
  且版本语料不完整 → 旧摘录只能标 `待补证`，**不得伪造唯一位置**。
- v2（新版，完整）：S 出现 **2 次**，位于第 27 行（offset 682–722）与第 31 行
  （col 6，offset 796–836）。新协议为每次出现生成独立定位引用，重复原句可分开送审。
- 版本行号漂移：旧报告引用 v1 第 21 行；同一行号在 v2 指向的是
  “违约金上限为合同总额的20%……”（第 21 行），并非解除条款——所以定位必须带
  **合同编码 + 文本版本 + 字符区间/行列 + 出现序号**，不能只传行号或裸字符串。

## 运行

```bash
cd backend
.venv/bin/python -m app.evidence.cli scenario          # 端到端场景（独立 runtime/evidence_scenario.sqlite3）
.venv/bin/python -m app.evidence.cli migrate            # 把本包迁入默认 WORKBENCH_DB
.venv/bin/python -m app.evidence.cli restore-receipt \
    --receipt-id RCPT-ADOPT-20260920-0007
pytest tests/test_evidence_migration.py -q
```
