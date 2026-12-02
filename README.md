# 合同风险条款审查台

法务、业务人员和签约方在审查台中对合同条款进行文本比对、风险提示和条款修正，系统基于本地规则匹配识别常见条款陷阱并提供替换建议。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 合同登记 | `contract` | 合同 | 合同名称、签约主体、合同金额 |
| 条款扫描 | `clause_scanner` | 扫描报告 | 被扫合同、扫描范围、扫描结果 |
| 风险记录 | `risk_entry` | 风险条目 | 风险类型、涉及条款、严重程度 |
| 修正建议 | `replacement` | 建议条目 | 原文摘录、风险说明、修正方案 |
| 审查规则 | `rule_set` | 规则 | 规则名称、适用情形、触发条件 |
| 模板管理 | `template` | 模板 | 模板名称、合同类型、版本号 |
| 版本比对 | `compare` | 比对记录 | 基准版本、对比版本、差异数量 |
| 审批流程 | `approval` | 审批节点 | 审批人、审批意见、审批时间 |
| 签章管理 | `stamp` | 签章记录 | 签章类型、用章时间、用章人员 |
| 签约方信息 | `party_info` | 签约方 | 主体名称、统一代码、法定代表人 |
| 归档记录 | `archive` | 归档 | 归档分类、保存位置、保管期限 |
| 到期提醒 | `expiry` | 提醒记录 | 关联合同、到期性质、提醒日期 |
| 条款冲突 | `conflict` | 冲突记录 | 冲突条款、冲突根源、协商方案 |
| 补充协议 | `amendment` | 补充协议 | 原始合同、补充内容、签署日期 |
| 争议案件 | `dispute` | 案件 | 案由、涉案合同、标的金额 |
| 风险统计 | `statistics` | 统计报告 | 统计周期、合同总数、风险合同数 |
| 外聘意见 | `external_opinion` | 意见书 | 律所名称、出具日期、法律意见 |
| 案例库 | `knowledge` | 案例 | 案例名称、案由分类、裁判结果 |

## 证据协议迁移（定位版命中引用）

条款扫描的旧版摘录只有一串字符串，同一句解除条款在合同中重复出现时无法区分来源，
旧报告与新版报告的行号还可能来自不同文本版本。系统在原有 18 个模块之外新增了
**证据协议层**（`backend/app/evidence/`），实现「旧协议摘录+回执恢复」与
「新协议定位引用」双轨衔接：

- 新协议 `evidence-citation/v2` 的命中引用携带 `合同编码 + 文本版本 + 字符区间 +
  行列 + 出现序号`（如 `CITE-0001v2-L27-O1`），可凭引用回查**同一版**合同原文的
  具体位置；完全重复的原句会得到不同引用，可分开送审。
- 旧协议 `excerpt-string/v1` 的建议**原样保留原摘录字符串与采纳接收回执**；
  回执 `RCPT-ADOPT-20260920-0007` 是恢复幂等键，重复迁移只跳过已恢复记录，
  不会把旧采纳请求当成新请求重复受理。
- 旧摘录解析分三种结论：`verified`（完整语料唯一命中）、`pending_evidence`
  （界面标注「待补证」：重复命中 / 缺段 / 版本原文缺失，只给真实候选与理由，
  **不伪造位置**）、`not_found`。
- 迁移文件或回查数据缺失时，回执与旧建议办理证据照常恢复；修复后重复迁移会重算
  解析，但已人工补证锁定的位置（`locked_citation_id`）受保护，不被覆盖。
- 修正建议采纳时，审批节点携带证据包：新版为定位引用（审批时实时回查），旧单为
  旧摘录 + 回执 + 待核理由；审批人通过 `POST /api/approval/{id}/evidence-decision`
  作出 `accept / supplement / reject` 决定并留痕，受理后自动生成签章。

### 场景夹具与一键验收

`backend/legacy_fixture/` 是旧环境导出包：合同 `CONT-0001` 有 `v1`（旧报告行号
来源，关键解除句出现两次，且 `seg-09` 段初始缺失，修复件在 `repair/`）与完整的
`v2`（同句位于第 27、31 行，行号相对 v1 漂移）。

```bash
cd backend
.venv/bin/python scripts/evidence_scenario.py     # 39 项端到端检查（独立库，输出 runtime/evidence_scenario_report.json）
.venv/bin/python -m app.evidence.cli scenario     # 同上（CLI 包装）
.venv/bin/python -m pytest tests/test_evidence_migration.py -q
```

启动服务后也可走真实 HTTP 流程（先迁移再冒烟）：

```bash
cd backend
./run.sh                                          # 默认 http://127.0.0.1:8000
curl -s -X POST http://127.0.0.1:8000/api/migration/run \
  -H 'Content-Type: application/json' -d '{}'
.venv/bin/python scripts/http_evidence_smoke.py --base-url http://127.0.0.1:8000
```

主要接口：

| 方法与路径 | 作用 |
| --- | --- |
| `POST /api/migration/run` | 迁移存量包（body 可带 `legacy_dir`、`repair_dir`） |
| `POST /api/migration/restore` | 按旧采纳回执恢复单笔建议（幂等） |
| `GET /api/migration/receipts/{receipt_id}` | 读取旧采纳回执与完整性校验结果 |
| `GET /api/migration/runs` | 迁移运行历史 |
| `GET /api/evidence/versions` / `/{version_id}` / `/{version_id}/source` | 原文版本清单、元数据、按行/区间/摘录回查 |
| `POST /api/evidence/locate` | 检索摘录在指定版本的全部出现位置 |
| `POST /api/evidence/scan-version` | 对已入库版本原文跑规则扫描，每条命中附定位引用（重复命中分开） |
| `POST /api/evidence/citations` / `GET /api/evidence/citations/{id}` / `.../verify` | 生成、读取、实时核验定位引用 |
| `POST /api/evidence/resolutions/{id}/confirm-position` | 补证选定候选位置并锁定（防重复迁移覆盖） |
| `POST /api/evidence/replacements` | 用定位引用登记证据型修正建议 |
| `POST /api/approval/{id}/evidence-decision` | 审批人凭证据包受理/退回补证/驳回 |

前端新增「证据迁移」导航页（`frontend/src/views/EvidenceView.vue`，路由 `/evidence`），
可在界面上执行迁移、定位重复原句、读取回执、锁定候选位置并提交审批决定。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
