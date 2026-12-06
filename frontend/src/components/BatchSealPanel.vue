<template>
  <section class="seal-panel" data-testid="batch-seal-panel">
    <header class="panel-head">
      <div>
        <h3>批量签章封确认工作台</h3>
        <p class="panel-hint">
          勾选已确认成员提交封确认，系统按提交时点的确认状态冻结「生效成员集合 + 用章数量」并出具原回执；
          中断或重投凭幂等键/原回执辨认归属，不会产生第二张生效交付单。
        </p>
      </div>
      <div class="panel-tools">
        <label class="batch-pick">
          <span>当前批次 B1…</span>
          <select v-model="batchNo" data-testid="seal-batch-select" @change="loadAll">
            <option value="" disabled>请选择批次</option>
            <option v-for="b in batches" :key="String(b.id)" :value="String(b['批次编号'])">
              {{ b['批次编号'] }}（{{ b['任务数量'] }} 任务）
            </option>
          </select>
        </label>
        <button class="btn ghost" type="button" data-testid="seal-refresh" @click="loadAll">刷新</button>
      </div>
    </header>

    <p v-if="panelError" class="panel-error" role="alert">{{ panelError }}</p>
    <p v-if="panelMessage" class="panel-message" role="status">{{ panelMessage }}</p>

    <template v-if="batchNo">
      <!-- 接续资格说明 -->
      <article class="continuity-card" data-testid="seal-continuation">
        <h4>接续资格与首单归属</h4>
        <p class="continuity-text">{{ continuation?.说明 || '读取接续说明中…' }}</p>
        <div class="chip-row">
          <span class="chip chip-ok">可接续：{{ eligibleNames || '无' }}</span>
          <span class="chip chip-warn">待确认：{{ pendingNames || '无' }}</span>
          <span class="chip">首单含 R2：{{ continuation?.R2是否在首单 === null || continuation?.R2是否在首单 === undefined ? '—' : String(continuation.R2是否在首单) }}</span>
        </div>
      </article>

      <div class="panel-grid">
        <!-- 成员与勾选 -->
        <article class="panel-card">
          <div class="card-head">
            <h4>批次成员（勾选后提交封确认）</h4>
            <div class="card-actions">
              <button class="link" type="button" @click="selectAll">全选</button>
              <button class="link" type="button" @click="clearSelection">清空</button>
            </div>
          </div>
          <div class="table-scroll mini">
            <table class="data-table">
              <thead>
                <tr>
                  <th>选</th><th>成员编号</th><th>确认状态</th><th>用章数量</th><th>来源</th><th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="m in members" :key="String(m.id)" :data-testid="`seal-member-row-${m['成员编号']}`">
                  <td>
                    <input type="checkbox" :checked="selected.has(String(m['成员编号']))"
                           :data-testid="`seal-select-${m['成员编号']}`"
                           @change="toggleMember(String(m['成员编号']), ($event.target as HTMLInputElement).checked)" />
                  </td>
                  <td>{{ m['成员编号'] }}</td>
                  <td>
                    <span class="status-badge" :class="m['status'] === '已确认' ? 'ok' : 'warn'">
                      {{ m['status'] || m['确认状态'] }}
                    </span>
                    <span v-if="m['补录标记']" class="tag-supplement">补报</span>
                  </td>
                  <td>{{ m['用章数量'] ?? 1 }}</td>
                  <td>{{ m['来源'] || '登记' }}</td>
                  <td>
                    <button class="link" type="button"
                            :data-testid="`seal-confirm-member-${m['成员编号']}`"
                            :disabled="m['status'] === '已确认'"
                            @click="confirmMember(String(m['成员编号']))">
                      {{ m['status'] === '已确认' ? '已确认' : '成员确认' }}
                    </button>
                  </td>
                </tr>
                <tr v-if="!members.length"><td colspan="6" class="empty-state">该批次还没有成员，可在下方补录 R1、R2。</td></tr>
              </tbody>
            </table>
          </div>

          <form class="add-member-form" @submit.prevent="addMember">
            <input v-model="newMemberNo" data-testid="seal-add-no" placeholder="成员编号，如 R2" />
            <input v-model.number="newMemberCount" data-testid="seal-add-count" type="number" min="1" placeholder="用章数量" />
            <label class="supplement-check">
              <input v-model="newMemberSupplement" type="checkbox" data-testid="seal-add-supplement" /> 补报/补录
            </label>
            <button class="btn" type="submit" data-testid="seal-add-submit" :disabled="busy">登记成员</button>
          </form>
        </article>

        <!-- 提交封确认 -->
        <article class="panel-card">
          <div class="card-head"><h4>提交封确认</h4></div>
          <label class="field-line">
            <span>幂等键 / 提交令牌（中断重试请保持不变）</span>
            <input v-model="idemKey" data-testid="seal-idem-key" />
          </label>
          <div class="card-actions wrap">
            <button class="btn primary" type="button" data-testid="seal-submit" :disabled="busy || !selected.size" @click="submitConfirm(false)">
              {{ busy ? '提交中…' : `提交封确认（已选 ${selected.size} 人）` }}
            </button>
            <button class="btn" type="button" data-testid="seal-retry" :disabled="busy" @click="submitConfirm(true)">
              重投原封确认（同令牌）
            </button>
            <button class="btn ghost" type="button" @click="regenerateKey">换新令牌</button>
          </div>
          <div v-if="lastOrder" class="receipt-card" data-testid="seal-last-receipt">
            <div class="receipt-title">
              <strong>回执归属</strong>
              <span v-if="lastReplayed" class="badge-replay">重投命中 · {{ lastMatchedBy }}</span>
              <span v-else class="badge-new">新生效交付单</span>
            </div>
            <dl class="receipt-grid">
              <dt>交付单编号</dt><dd data-testid="seal-receipt-delivery">{{ lastOrder['交付单编号'] }}</dd>
              <dt>原回执编号</dt><dd data-testid="seal-receipt-no">{{ lastOrder['回执编号'] }}</dd>
              <dt>生效成员集合</dt><dd>{{ (lastOrder['生效成员集合'] || []).join('、') || '空' }}</dd>
              <dt>封确认数量 / 用章合计</dt><dd>{{ lastOrder['成员数量'] }} 人 / {{ lastOrder['用章数量合计'] }} 枚</dd>
              <dt>提交勾选</dt><dd>{{ (lastOrder['提交成员'] || []).join('、') }}</dd>
            </dl>
          </div>
        </article>
      </div>

      <!-- 交付单留档列表 -->
      <article class="panel-card">
        <div class="card-head"><h4>封确认交付单与回执留档（{{ orders.length }}）</h4></div>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th>交付单编号</th><th>回执编号</th><th>轮次</th><th>生效成员集合</th><th>数量</th>
                <th>用章合计</th><th>受理状态</th><th>回包状态</th><th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="o in orders" :key="String(o.id)" :data-testid="`seal-order-row-${o['交付单编号']}`">
                <td>{{ o['交付单编号'] }}</td>
                <td>{{ o['回执编号'] }}</td>
                <td>第 {{ o['轮次'] }} 轮</td>
                <td>
                  <span v-for="name in (o['生效成员集合'] || [])" :key="name" class="chip chip-ok">{{ name }}</span>
                  <span v-if="!o['生效成员集合']?.length" class="chip chip-warn">无（均未确认）</span>
                </td>
                <td>{{ o['成员数量'] }}</td>
                <td>{{ o['用章数量合计'] }}</td>
                <td>{{ o['受理状态'] }}</td>
                <td>
                  <span class="status-badge" :class="o['回包状态'] === '超时' ? 'warn' : 'ok'">{{ o['回包状态'] }}</span>
                </td>
                <td class="row-actions">
                  <button class="link" type="button" :data-testid="`seal-timeout-${o['交付单编号']}`" @click="markTimeout(o['交付单编号'])">登记超时</button>
                  <button class="link" type="button" :data-testid="`seal-evidence-${o['交付单编号']}`" @click="toggleEvidence(o['交付单编号'])">回查旧存证</button>
                </td>
              </tr>
              <tr v-if="!orders.length"><td colspan="9" class="empty-state">尚未提交封确认。</td></tr>
            </tbody>
          </table>
        </div>
        <div v-if="evidence" class="evidence-box" data-testid="seal-evidence-box">
          <h5>旧存证回查 · {{ evidenceOrderNo }}</h5>
          <p class="evidence-check">
            旧生效成员集合：{{ (evidence.核对?.['旧生效成员集合'] || []).join('、') }}；
            数量 {{ evidence.核对?.['旧生效成员数量'] }}；用章合计 {{ evidence.核对?.['旧用章数量合计'] }}；
            快照自洽：{{ evidence.核对?.['快照自洽'] ? '是' : '否' }}；存证 {{ evidence.核对?.['存证条数'] }} 条。
          </p>
          <table class="data-table mini">
            <thead><tr><th>存证编号</th><th>成员</th><th>用章</th><th>状态</th><th>交易哈希</th></tr></thead>
            <tbody>
              <tr v-for="n in evidence.notarize || []" :key="String(n.id)">
                <td>{{ n['存证编号'] }}</td><td>{{ n['成员编号'] }}</td><td>{{ n['用章数量'] }}</td>
                <td>{{ n.status }}</td><td class="hash-cell">{{ n['交易哈希'] || '待上链' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </article>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { listEntries, sealFlowApi } from '@/api/backend-service'

type FlowRow = Record<string, any>

const batches = ref<FlowRow[]>([])
const batchNo = ref('')
const members = ref<FlowRow[]>([])
const orders = ref<FlowRow[]>([])
const continuation = ref<FlowRow | null>(null)
const selected = ref<Set<string>>(new Set())

const idemKey = ref('')
const newMemberNo = ref('')
const newMemberCount = ref<number>(1)
const newMemberSupplement = ref(false)

const busy = ref(false)
const panelError = ref('')
const panelMessage = ref('')
const lastOrder = ref<FlowRow | null>(null)
const lastReplayed = ref(false)
const lastMatchedBy = ref('')
const evidence = ref<FlowRow | null>(null)
const evidenceOrderNo = ref('')

const eligibleNames = computed(() =>
  ((continuation.value?.['当前接续资格']?.['可接续成员'] || []) as FlowRow[]).map((m) => String(m['成员编号'])).join('、'),
)
const pendingNames = computed(() =>
  ((continuation.value?.['当前接续资格']?.['待确认成员'] || []) as FlowRow[]).map((m) => String(m['成员编号'])).join('、'),
)

function newKey() {
  return `UI-${batchNo.value || 'BATCH'}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`
}

function flash(message: string, isError = false) {
  if (isError) {
    panelError.value = message
    panelMessage.value = ''
  } else {
    panelMessage.value = message
    panelError.value = ''
  }
}

async function loadBatches() {
  try {
    const page = await listEntries('batch')
    batches.value = page.items as FlowRow[]
    if (!batchNo.value && batches.value.length) {
      const preferred = batches.value.find((b) => String(b['批次编号']) === 'B1')
      batchNo.value = String((preferred || batches.value[0])['批次编号'])
      idemKey.value = newKey()
    }
  } catch (error) {
    flash(error instanceof Error ? error.message : '批次读取失败', true)
  }
}

async function loadAll() {
  if (!batchNo.value) return
  busy.value = true
  panelError.value = ''
  try {
    const [memberPage, orderPage, cont] = await Promise.all([
      sealFlowApi.listMembers(batchNo.value),
      sealFlowApi.listOrders(batchNo.value),
      sealFlowApi.continuation(batchNo.value),
    ])
    members.value = (memberPage.items || []) as FlowRow[]
    orders.value = (orderPage.items || []) as FlowRow[]
    continuation.value = cont
    // 清理已不存在的勾选。
    const valid = new Set(members.value.map((m) => String(m['成员编号'])))
    selected.value = new Set([...selected.value].filter((name) => valid.has(name)))
  } catch (error) {
    flash(error instanceof Error ? error.message : '工作台数据读取失败', true)
  } finally {
    busy.value = false
  }
}

function toggleMember(name: string, checked: boolean) {
  const next = new Set(selected.value)
  if (checked) next.add(name)
  else next.delete(name)
  selected.value = next
}

function selectAll() {
  selected.value = new Set(members.value.map((m) => String(m['成员编号'])))
}

function clearSelection() {
  selected.value = new Set()
}

function regenerateKey() {
  idemKey.value = newKey()
}

async function addMember() {
  if (!newMemberNo.value.trim()) {
    flash('请填写成员编号（如 R2）', true)
    return
  }
  busy.value = true
  try {
    const result = await sealFlowApi.addMember(batchNo.value, {
      成员编号: newMemberNo.value.trim(),
      用章数量: Number(newMemberCount.value) || 1,
      补录: newMemberSupplement.value,
      来源: newMemberSupplement.value ? '补报' : '登记',
    })
    flash(result.message || '成员已登记')
    newMemberNo.value = ''
    newMemberCount.value = 1
    newMemberSupplement.value = false
    await loadAll()
    await loadBatches()
  } catch (error) {
    flash(error instanceof Error ? error.message : '成员登记失败', true)
  } finally {
    busy.value = false
  }
}

async function confirmMember(name: string) {
  busy.value = true
  try {
    const result = await sealFlowApi.confirmMember(batchNo.value, name)
    flash(result.message || `成员 ${name} 已确认`)
    await loadAll()
  } catch (error) {
    flash(error instanceof Error ? error.message : '成员确认失败', true)
  } finally {
    busy.value = false
  }
}

async function submitConfirm(isRetry: boolean) {
  if (!selected.value.size) {
    flash('请先勾选要纳入封确认的成员', true)
    return
  }
  if (!idemKey.value.trim()) idemKey.value = newKey()
  busy.value = true
  panelError.value = ''
  try {
    const result = await sealFlowApi.submitConfirm(batchNo.value, {
      members: [...selected.value],
      idempotency_key: idemKey.value.trim(),
      // 重试按钮与主提交使用同一令牌；后端按幂等键/指纹返回原回执。
      retry: isRetry,
    })
    lastOrder.value = result.order
    lastReplayed.value = Boolean(result.replayed)
    lastMatchedBy.value = String(result.matched_by || '')
    flash(result.message || '封确认已提交')
    await loadAll()
    await loadBatches()
  } catch (error) {
    flash(error instanceof Error ? error.message : '封确认提交失败', true)
  } finally {
    busy.value = false
  }
}

async function markTimeout(orderNo: string) {
  busy.value = true
  try {
    const result = await sealFlowApi.timeoutOrder(orderNo, '操作员在相交演练中登记封确认回包超时')
    flash(result.message || '已登记超时')
    await loadAll()
  } catch (error) {
    flash(error instanceof Error ? error.message : '超时登记失败', true)
  } finally {
    busy.value = false
  }
}

async function toggleEvidence(orderNo: string) {
  if (evidenceOrderNo.value === orderNo && evidence.value) {
    evidence.value = null
    evidenceOrderNo.value = ''
    return
  }
  try {
    evidence.value = await sealFlowApi.evidence(orderNo)
    evidenceOrderNo.value = orderNo
  } catch (error) {
    flash(error instanceof Error ? error.message : '旧存证回查失败', true)
  }
}

onMounted(async () => {
  await loadBatches()
  await loadAll()
})
</script>

<style scoped>
.seal-panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  margin: 12px 0 16px;
}
.panel-head { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; flex-wrap: wrap; }
.panel-head h3 { margin: 0 0 4px; font-size: 16px; }
.panel-hint { margin: 0; color: var(--muted); font-size: 12px; max-width: 720px; line-height: 1.6; }
.panel-tools { display: flex; gap: 8px; align-items: flex-end; }
.batch-pick span { display: block; font-size: 12px; color: var(--muted); margin-bottom: 4px; }
.batch-pick select { border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; font-size: 13px; min-width: 180px; }
.panel-error { color: #b42318; font-size: 13px; margin: 8px 0 0; }
.panel-message { color: #157347; font-size: 13px; margin: 8px 0 0; }
.continuity-card { background: #f0f6ff; border: 1px solid #c7dbff; border-radius: 8px; padding: 10px 12px; margin: 12px 0; }
.continuity-card h4 { margin: 0 0 6px; font-size: 13px; }
.continuity-text { margin: 0 0 8px; font-size: 13px; line-height: 1.7; }
.chip-row { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { display: inline-block; background: #eef2f7; border: 1px solid var(--border); border-radius: 999px; padding: 2px 10px; font-size: 12px; }
.chip-ok { background: #e7f6ec; border-color: #b7e4c7; color: #157347; }
.chip-warn { background: #fff4e5; border-color: #ffd8a8; color: #b35c00; }
.tag-supplement { margin-left: 6px; background: #fff0f6; color: #c2255c; border-radius: 4px; padding: 0 6px; font-size: 11px; }
.status-badge { display: inline-block; border-radius: 4px; padding: 1px 8px; font-size: 12px; }
.status-badge.ok { background: #e7f6ec; color: #157347; }
.status-badge.warn { background: #fff4e5; color: #b35c00; }
.panel-grid { display: grid; grid-template-columns: 1.2fr 1fr; gap: 12px; }
@media (max-width: 1100px) { .panel-grid { grid-template-columns: 1fr; } }
.panel-card { border: 1px solid var(--border); border-radius: 8px; padding: 12px; margin-bottom: 12px; }
.card-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.card-head h4 { margin: 0; font-size: 14px; }
.card-actions { display: flex; gap: 10px; align-items: center; }
.card-actions.wrap { flex-wrap: wrap; margin-top: 8px; }
.table-scroll { overflow-x: auto; }
.table-scroll.mini { max-height: 260px; overflow-y: auto; }
.add-member-form { display: flex; gap: 8px; align-items: center; margin-top: 10px; flex-wrap: wrap; }
.add-member-form input[type='text'], .add-member-form input:not([type]) { border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; font-size: 13px; width: 130px; }
.add-member-form input[type='number'] { border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; font-size: 13px; width: 90px; }
.supplement-check { display: flex; align-items: center; gap: 4px; font-size: 13px; color: var(--muted); }
.field-line { display: block; font-size: 12px; color: var(--muted); }
.field-line input { width: 100%; margin-top: 4px; border: 1px solid var(--border); border-radius: 6px; padding: 7px 9px; font-size: 13px; }
.receipt-card { margin-top: 12px; border: 1px dashed #9db8e8; border-radius: 8px; padding: 10px 12px; background: #f8fbff; }
.receipt-title { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.badge-new, .badge-replay { font-size: 11px; border-radius: 999px; padding: 2px 10px; }
.badge-new { background: #e7f6ec; color: #157347; }
.badge-replay { background: #fff4e5; color: #b35c00; }
.receipt-grid { display: grid; grid-template-columns: 130px 1fr; gap: 4px 10px; margin: 0; font-size: 13px; }
.receipt-grid dt { color: var(--muted); }
.receipt-grid dd { margin: 0; word-break: break-all; }
.evidence-box { margin-top: 10px; border-top: 1px solid var(--border); padding-top: 10px; }
.evidence-box h5 { margin: 0 0 6px; font-size: 13px; }
.evidence-check { font-size: 12px; line-height: 1.7; color: #334155; }
.hash-cell { font-family: monospace; font-size: 11px; word-break: break-all; }
</style>
