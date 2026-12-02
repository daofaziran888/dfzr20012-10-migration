<template>
  <section class="page evidence-page" data-testid="evidence-view">
    <header class="page-head">
      <div>
        <h2>证据协议迁移与定位核验</h2>
        <p class="page-desc">
          旧协议摘录只有一串字符串，重复原句无法区分来源；新协议提供「合同版本 + 字符位置 + 出现序号」的定位引用。
          这里可执行存量迁移、用旧采纳回执恢复已受理未办完的建议、回查同一版原文，并把定位引用或待补证理由交给审批。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="ev-run-migration" type="button" :disabled="busy" @click="runMigration(false)">
          {{ busy ? '处理中…' : '执行存量迁移' }}
        </button>
        <button class="btn" data-testid="ev-run-repair" type="button" :disabled="busy" @click="runMigration(true)">
          修复段后重复迁移
        </button>
      </div>
    </header>

    <p v-if="message" class="ev-banner" :class="messageOk ? 'ok' : 'err'" data-testid="ev-message">{{ message }}</p>

    <!-- 迁移报告 -->
    <article v-if="lastReport" class="ev-card" data-testid="ev-report">
      <h3>最近迁移运行 <span class="ev-mono">{{ lastReport.run_id }}</span></h3>
      <div class="ev-grid-3">
        <div class="ev-kv"><span>版本入库</span><strong>{{ lastReport.texts?.versions_imported ?? 0 }}</strong></div>
        <div class="ev-kv"><span>回执恢复/跳过</span><strong>{{ lastReport.receipts?.restored ?? 0 }} / {{ lastReport.receipts?.skipped_existing ?? 0 }}</strong></div>
        <div class="ev-kv"><span>建议恢复/跳过</span><strong>{{ lastReport.replacements?.restored ?? 0 }} / {{ lastReport.replacements?.skipped_existing ?? 0 }}</strong></div>
      </div>
      <ul v-if="lastReport.issues?.length" class="ev-issues">
        <li v-for="(issue, i) in lastReport.issues" :key="i">⚠ {{ issue }}</li>
      </ul>
      <p v-else class="ev-muted">迁移包文件完整，无缺失段。</p>
      <table class="data-table ev-table">
        <thead><tr><th>对象</th><th>解析状态</th><th>待核理由</th><th>候选数</th><th>锁定引用</th></tr></thead>
        <tbody>
          <tr v-for="r in lastReport.resolutions ?? []" :key="r.resolution_id">
            <td class="ev-mono">{{ r.target }}</td>
            <td><span :class="['ev-tag', statusClass(r.status)]">{{ r.status_label || r.status }}</span></td>
            <td>{{ (r.reasons || []).join('、') || '—' }}</td>
            <td>{{ r.candidate_count }}</td>
            <td class="ev-mono">{{ r.locked_citation_id || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </article>

    <!-- 原文版本与定位 -->
    <article class="ev-card">
      <h3>合同原文版本与定位回查</h3>
      <div class="filter-bar ev-form">
        <label class="filter-item">
          <span>原文版本</span>
          <select v-model="selectedVersion" data-testid="ev-version-select">
            <option value="" disabled>请选择版本</option>
            <option v-for="v in versions" :key="v.version_id" :value="v.version_id">
              {{ v.version_id }}｜{{ v.label }}（{{ v.complete ? '完整' : '缺段' }}）
            </option>
          </select>
        </label>
        <label class="filter-item ev-quote-field">
          <span>待定位摘录（默认追踪解除条款原句）</span>
          <input v-model="quote" data-testid="ev-quote" />
        </label>
        <button class="btn primary" data-testid="ev-locate" type="button" :disabled="!selectedVersion || locating" @click="locate">
          {{ locating ? '定位中…' : '检索具体位置' }}
        </button>
        <button class="btn ghost" type="button" @click="loadVersions">刷新版本</button>
      </div>

      <p v-if="selectedVersionMeta" class="ev-muted">
        共 {{ selectedVersionMeta.line_count }} 行 / {{ selectedVersionMeta.char_count }} 字符；
        内容指纹 <span class="ev-mono">{{ selectedVersionMeta.content_sha256.slice(0, 16) }}…</span>
        <span v-if="!selectedVersionMeta.complete" class="ev-warn">；缺失段：{{ selectedVersionMeta.missing_segments.map((m: any) => m.segment_id).join('、') }}</span>
      </p>

      <div v-if="locateResult" data-testid="ev-locate-result">
        <p>命中 <strong>{{ locateResult.occurrence_count }}</strong> 处：重复原句已按出现序号分开。</p>
        <div class="table-scroll">
          <table class="data-table">
            <thead><tr><th>出现</th><th>行</th><th>列</th><th>字符区间</th><th>所在段</th><th>临时候选</th><th>引用</th></tr></thead>
            <tbody>
              <tr v-for="o in locateResult.occurrences" :key="`${o.start}-${o.index}`" :data-testid="`ev-occ-${o.index}`">
                <td>第 {{ o.index }} / {{ o.occurrence_count }} 处</td>
                <td>{{ o.line }}</td>
                <td>{{ o.column }}</td>
                <td class="ev-mono">[{{ o.start }}, {{ o.end }})</td>
                <td>{{ o.segment_title }}</td>
                <td>{{ o.provisional ? '是（语料不全）' : '否' }}</td>
                <td>
                  <button class="link" type="button" :data-testid="`ev-cite-${o.index}`" @click="createCitation(o.index)">
                    生成/核验引用
                  </button>
                  <span v-if="citationIds[o.index]" class="ev-mono ev-cite-id">{{ citationIds[o.index] }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="citationDetail" class="ev-source" data-testid="ev-citation-detail">
          <p>
            引用 <span class="ev-mono">{{ citationDetail.citation_id }}</span>
            实时核验：
            <strong :class="citationDetail.live_verification?.still_matches ? 'ev-ok' : 'ev-err'">
              {{ citationDetail.live_verification?.still_matches ? '仍命中同一坐标' : '已失配' }}
            </strong>
            （{{ citationDetail.text_version }} 第 {{ citationDetail.locator.line }} 行）
          </p>
          <pre class="ev-source-text">{{ citationDetail.live_verification?.source_line_text }}</pre>
        </div>
      </div>
    </article>

    <!-- 旧回执恢复的旧单 -->
    <article class="ev-card" data-testid="ev-old-order">
      <h3>旧协议回执恢复单（已受理未办完）</h3>
      <div class="filter-bar ev-form">
        <label class="filter-item">
          <span>采纳回执号</span>
          <input v-model="receiptId" data-testid="ev-receipt-id" />
        </label>
        <button class="btn primary" type="button" data-testid="ev-load-receipt" @click="loadReceiptAndOrder">读取回执与旧审批入口</button>
      </div>

      <div v-if="receipt" class="ev-receipt" data-testid="ev-receipt-card">
        <div class="ev-grid-3">
          <div class="ev-kv"><span>协议</span><strong>{{ receipt.protocol }}</strong></div>
          <div class="ev-kv"><span>接收时间</span><strong>{{ receipt.received_at }}</strong></div>
          <div class="ev-kv"><span>采纳人 / 状态</span><strong>{{ receipt.adopter }} / {{ receipt.status }}</strong></div>
          <div class="ev-kv"><span>回执哈希</span><strong :class="receipt.receipt_hash_verified ? 'ev-ok' : 'ev-err'">{{ receipt.receipt_hash_verified ? '校验通过' : '校验失败' }}</strong></div>
          <div class="ev-kv"><span>摘录哈希</span><strong :class="receipt.excerpt_sha256_verified ? 'ev-ok' : 'ev-err'">{{ receipt.excerpt_sha256_verified ? '校验通过' : '校验失败' }}</strong></div>
          <div class="ev-kv"><span>恢复的建议/审批</span><strong>#{{ receipt.restored_replacement_id }} / #{{ receipt.restored_approval_id }}</strong></div>
        </div>
      </div>

      <div v-if="oldApproval" class="ev-approval">
        <p>
          旧审批节点 <strong class="ev-mono">{{ oldApproval.登记编号 }}（#{{ oldApproval.id }}）</strong>
          当前状态：<span :class="['ev-tag', statusClass(oldApproval.status)]">{{ oldApproval.status }}</span>
          流转：<span class="ev-tag">{{ oldApproval.流转状态 }}</span>
        </p>
        <template v-if="oldSummary">
          <div v-if="oldSummary.evidence_type === 'locatable_citation'" class="ev-evidence-ok">
            证据类型：定位版命中引用；依据：{{ oldSummary.basis }}；
            引用 <span class="ev-mono">{{ oldSummary.citation?.citation_id }}</span>
            （{{ oldSummary.citation?.text_version }} 第 {{ oldSummary.citation?.locator?.line }} 行）
          </div>
          <div v-else class="ev-evidence-pending" data-testid="ev-old-pending">
            证据类型：旧摘录 + 回执（{{ oldSummary.status_label }}）。待核理由：
            <ul>
              <li v-for="(r, i) in oldSummary.pending_reasons" :key="i">{{ r.message }}</li>
            </ul>
            <div v-if="oldCandidates.length" class="table-scroll">
              <table class="data-table">
                <thead><tr><th>候选引用</th><th>版本</th><th>行</th><th>出现</th><th>操作</th></tr></thead>
                <tbody>
                  <tr v-for="c in oldCandidates" :key="c.citation_id">
                    <td class="ev-mono">{{ c.citation_id }}</td>
                    <td>{{ c.text_version }}</td>
                    <td>{{ c.locator.line }}</td>
                    <td>{{ c.locator.occurrence_index }}/{{ c.locator.occurrence_count }}</td>
                    <td><button class="link" type="button" :data-testid="`ev-lock-${c.citation_id}`" @click="lockCandidate(c.citation_id)">补证锁定此位置</button></td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </template>

        <label class="ev-opinion">
          <span>审批意见（提交给审批留痕）</span>
          <textarea v-model="decisionOpinion" rows="2" data-testid="ev-decision-opinion"
            placeholder="例如：原摘录两处重复且缺段，退回补证；补证锁定后依据回执与定位受理。"></textarea>
        </label>
        <div class="row-actions">
          <button class="btn primary" type="button" data-testid="ev-decide-accept" @click="decideOld('accept')">依据证据受理</button>
          <button class="btn" type="button" data-testid="ev-decide-supplement" @click="decideOld('supplement')">退回补证</button>
          <button class="btn ghost" type="button" data-testid="ev-decide-reject" @click="decideOld('reject')">驳回</button>
          <button class="btn ghost" type="button" @click="loadReceiptAndOrder">刷新旧单</button>
        </div>
        <ul v-if="oldApproval._evidence_decisions?.length" class="ev-decisions">
          <li v-for="(d, i) in oldApproval._evidence_decisions" :key="i">
            {{ d.at }} — {{ d.decision_label }}（{{ d.approver }}）：{{ d.opinion }}
          </li>
        </ul>
      </div>
    </article>

    <!-- 审批证据队列 -->
    <article class="ev-card">
      <h3>审批证据队列（全部审批节点）</h3>
      <div class="table-scroll">
        <table class="data-table" data-testid="ev-approval-queue">
          <thead><tr><th>ID</th><th>审批单号</th><th>关联建议</th><th>状态/流转</th><th>证据</th><th>核验</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="a in approvals" :key="a.id" :data-testid="`ev-approval-row-${a.id}`">
              <td>{{ a.id }}</td>
              <td class="ev-mono">{{ a.登记编号 }}</td>
              <td class="ev-mono">{{ a._replacement_code || '—' }}</td>
              <td>{{ a.status }} / {{ a.流转状态 }}</td>
              <td>{{ evidenceKind(a) }}</td>
              <td>{{ verificationText(a) }}</td>
              <td class="row-actions">
                <button class="link" type="button" :data-testid="`ev-queue-accept-${a.id}`" @click="decideQueue(a.id, 'accept')">受理</button>
                <button class="link" type="button" @click="decideQueue(a.id, 'supplement')">补证</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </article>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { request } from '@/api/client'

const DEFAULT_SENTENCE = '甲方有权根据自身业务需要随时单方解除本合同，无需说明理由，且不承担任何违约责任。'
const DEFAULT_RECEIPT = 'RCPT-ADOPT-20260920-0007'
const OLD_APPROVAL_ID = 7001
const OLD_RESOLUTION = 'RES-LEGACY-REPL-OLD-0007'

interface AnyRecord {
  [key: string]: any
}

const busy = ref(false)
const message = ref('')
const messageOk = ref(true)
const lastReport = ref<AnyRecord | null>(null)

const versions = ref<AnyRecord[]>([])
const selectedVersion = ref('CONT-0001-v2')
const quote = ref(DEFAULT_SENTENCE)
const locating = ref(false)
const locateResult = ref<AnyRecord | null>(null)
const citationIds = ref<Record<number, string>>({})
const citationDetail = ref<AnyRecord | null>(null)

const receiptId = ref(DEFAULT_RECEIPT)
const receipt = ref<AnyRecord | null>(null)
const oldApproval = ref<AnyRecord | null>(null)
const decisionOpinion = ref('')
const approvals = ref<AnyRecord[]>([])

const selectedVersionMeta = computed(() => versions.value.find((v) => v.version_id === selectedVersion.value) || null)
const oldSummary = computed<AnyRecord | null>(() => oldApproval.value?._evidence_packet?.evidence_summary || null)
const oldCandidates = computed<AnyRecord[]>(() => oldSummary.value?.candidates || [])

async function apiJson<T = AnyRecord>(path: string, init?: RequestInit): Promise<{ ok: boolean; status: number; data: T }> {
  const response = await request(path, init)
  let data: any = null
  try {
    data = await response.json()
  } catch {
    data = {}
  }
  return { ok: response.ok, status: response.status, data: data as T }
}

function flash(text: string, ok = true) {
  message.value = text
  messageOk.value = ok
}

async function loadVersions() {
  const r = await apiJson<{ items: AnyRecord[] }>('/api/evidence/versions')
  if (r.ok) versions.value = r.data.items || []
}

async function loadApprovals() {
  const r = await apiJson<{ items: AnyRecord[] }>('/api/approval?size=200')
  if (r.ok) approvals.value = r.data.items || []
}

async function runMigration(withRepair: boolean) {
  busy.value = true
  message.value = ''
  try {
    const body: AnyRecord = {}
    if (withRepair) body.repair_dir = 'legacy_fixture/repair'
    const r = await apiJson('/api/migration/run', {
      method: 'POST',
      body: JSON.stringify(body),
    })
    if (!r.ok) {
      flash(`迁移失败：${r.data?.detail || r.status}`, false)
      return
    }
    lastReport.value = r.data.report
    flash(withRepair ? '修复段后重复迁移完成（已核位置不会被覆盖）' : '存量迁移完成：旧回执已恢复，缺段已登记为待补证')
    await Promise.all([loadVersions(), loadApprovals(), loadReceiptAndOrder()])
  } finally {
    busy.value = false
  }
}

async function locate() {
  locating.value = true
  citationDetail.value = null
  citationIds.value = {}
  try {
    const r = await apiJson('/api/evidence/locate', {
      method: 'POST',
      body: JSON.stringify({ version_id: selectedVersion.value, quote: quote.value }),
    })
    if (!r.ok) {
      flash(`定位失败：${r.data?.detail || r.status}`, false)
      return
    }
    locateResult.value = r.data
  } finally {
    locating.value = false
  }
}

async function createCitation(index: number) {
  const r = await apiJson('/api/evidence/citations', {
    method: 'POST',
    body: JSON.stringify({ version_id: selectedVersion.value, quote: quote.value, occurrence_index: index }),
  })
  if (!r.ok) {
    flash(`引用创建失败：${r.data?.detail || r.status}`, false)
    return
  }
  const citation = r.data.citation
  citationIds.value[index] = citation.citation_id
  const detail = await apiJson(`/api/evidence/citations/${citation.citation_id}`)
  if (detail.ok) citationDetail.value = detail.data
  flash(`已生成定位引用 ${citation.citation_id}（第 ${citation.locator.line} 行）`)
}

async function loadReceiptAndOrder() {
  const rid = receiptId.value.trim()
  if (!rid) return
  const r1 = await apiJson(`/api/migration/receipts/${encodeURIComponent(rid)}`)
  receipt.value = r1.ok ? r1.data : null
  const r2 = await apiJson(`/api/approval/${OLD_APPROVAL_ID}`)
  oldApproval.value = r2.ok ? r2.data : null
  if (r2.ok) decisionOpinion.value = decisionOpinion.value || '已核对回执与证据包，请审批人依据证据决定。'
  await loadApprovals()
}

async function lockCandidate(citationId: string) {
  const r = await apiJson(`/api/evidence/resolutions/${OLD_RESOLUTION}/confirm-position`, {
    method: 'POST',
    body: JSON.stringify({ citation_id: citationId, confirmed_by: '张法务', note: '前端补证锁定' }),
  })
  if (!r.ok) {
    flash(`锁定失败：${r.data?.detail || r.status}`, false)
    return
  }
  flash(`位置已补证锁定：${citationId}；重复迁移不会覆盖该位置`)
  await loadReceiptAndOrder()
  await loadApprovals()
}

async function decideOld(decision: 'accept' | 'supplement' | 'reject') {
  const r = await apiJson(`/api/approval/${OLD_APPROVAL_ID}/evidence-decision`, {
    method: 'POST',
    body: JSON.stringify({ decision, opinion: decisionOpinion.value, approver: '张法务' }),
  })
  if (!r.ok) {
    flash(`审批决定失败：${r.data?.detail || r.status}`, false)
    return
  }
  oldApproval.value = r.data.entry
  flash(`旧单审批决定已记录：${r.data.message}`)
  await loadApprovals()
}

async function decideQueue(id: number, decision: 'accept' | 'supplement') {
  const r = await apiJson(`/api/approval/${id}/evidence-decision`, {
    method: 'POST',
    body: JSON.stringify({
      decision,
      opinion: decisionOpinion.value || (decision === 'accept' ? '证据核验通过，同意受理。' : '证据不足，退回补证。'),
      approver: '张法务',
    }),
  })
  if (!r.ok) {
    flash(`审批 #${id} 决定失败：${r.data?.detail || r.status}`, false)
    return
  }
  flash(`审批 #${id}：${r.data.message}`)
  await loadApprovals()
  if (id === OLD_APPROVAL_ID) await loadReceiptAndOrder()
}

function statusClass(status: string): string {
  if (status === '已确认' || status === 'verified') return 'ev-tag-ok'
  if (status === '待补证' || status === 'pending_evidence' || status === '草稿') return 'ev-tag-warn'
  if (status === '已撤回' || status === 'not_found') return 'ev-tag-err'
  return 'ev-tag-muted'
}

function evidenceKind(a: AnyRecord): string {
  const summary = a._evidence_packet?.evidence_summary
  if (!summary) return a._legacy_entry ? '旧回执（无包）' : '无'
  if (summary.evidence_type === 'locatable_citation') return '定位引用'
  if (summary.evidence_type === 'legacy_excerpt_pending') return '旧摘录待补证'
  return summary.evidence_type || '—'
}

function verificationText(a: AnyRecord): string {
  const check = a._evidence_decisions?.at(-1)?.evidence_check
  if (check?.evidence_type === 'locatable_citation') {
    return check.citation_verified ? '坐标核验一致' : '核验失配'
  }
  if (check?.pending_reason_codes?.length) return check.pending_reason_codes.join('、')
  return a._evidence_packet ? '已随单' : '—'
}

onMounted(async () => {
  await loadVersions()
  await loadApprovals()
  await loadReceiptAndOrder()
})
</script>

<style scoped>
.evidence-page { display: flex; flex-direction: column; gap: 14px; }
.ev-card { background: #fff; border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; }
.ev-card h3 { margin: 0 0 12px; font-size: 16px; }
.ev-banner { padding: 10px 14px; border-radius: 8px; font-size: 13px; margin: 0; }
.ev-banner.ok { background: #e8f5ec; color: #166534; border: 1px solid #b7dfc1; }
.ev-banner.err { background: #fdeceb; color: #b42318; border: 1px solid #f3c2bd; }
.ev-grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-bottom: 10px; }
.ev-kv { background: #f7f9f7; border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; display: flex; flex-direction: column; gap: 2px; font-size: 12px; color: var(--muted); }
.ev-kv strong { font-size: 14px; color: #1f2937; }
.ev-mono { font-family: 'IBM Plex Mono', ui-monospace, monospace; font-size: 12px; }
.ev-muted { color: var(--muted); font-size: 13px; }
.ev-warn { color: #b45309; }
.ev-ok { color: #15803d; }
.ev-err { color: #b42318; }
.ev-issues { margin: 6px 0 10px; padding-left: 18px; color: #b45309; font-size: 13px; }
.ev-table { margin-top: 8px; }
.ev-form { align-items: flex-end; }
.ev-quote-field { flex: 1; min-width: 280px; }
.ev-quote-field input { width: 100%; }
.ev-tag { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; background: #eef2f0; color: #344e40; }
.ev-tag-ok { background: #e8f5ec; color: #166534; }
.ev-tag-warn { background: #fdf3e3; color: #92400e; }
.ev-tag-err { background: #fdeceb; color: #b42318; }
.ev-tag-muted { background: #eef2f0; color: #475569; }
.ev-cite-id { margin-left: 8px; color: var(--brand); }
.ev-source { margin-top: 12px; border-top: 1px dashed var(--border); padding-top: 10px; font-size: 13px; }
.ev-source-text { background: #1e293b; color: #e2e8f0; border-radius: 8px; padding: 10px 12px; font-size: 13px; line-height: 1.7; white-space: pre-wrap; margin: 6px 0 0; }
.ev-receipt { margin-bottom: 12px; }
.ev-approval { border-top: 1px dashed var(--border); padding-top: 12px; font-size: 13px; }
.ev-evidence-ok { background: #e8f5ec; border: 1px solid #b7dfc1; border-radius: 8px; padding: 10px 12px; margin: 8px 0; }
.ev-evidence-pending { background: #fdf3e3; border: 1px solid #f0d9b5; border-radius: 8px; padding: 10px 12px; margin: 8px 0; }
.ev-evidence-pending ul { margin: 6px 0; padding-left: 18px; }
.ev-opinion { display: block; margin: 10px 0; }
.ev-opinion span { display: block; font-size: 12px; color: var(--muted); margin-bottom: 4px; }
.ev-opinion textarea { width: 100%; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px; font: inherit; resize: vertical; }
.ev-decisions { margin: 10px 0 0; padding-left: 18px; color: #344e40; font-size: 12px; }
.page-actions { display: flex; gap: 8px; flex-wrap: wrap; }
</style>
