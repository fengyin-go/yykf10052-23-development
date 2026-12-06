<template>
  <section class="nota-panel" data-testid="notarize-flow-panel">
    <header class="panel-head">
      <div>
        <h3>封确认交付 → 链上存证受理工作台</h3>
        <p class="panel-hint">
          凭封确认交付单受理真正封好的成员与用章数量；受理结果驱动存证待办，逐条办理上链。
          不在生效单中的剩余成员（如补录后确认的 R2）可在此单独办理，未确认成员会被拒绝。
        </p>
      </div>
      <button class="btn ghost" type="button" data-testid="nota-refresh" @click="reloadAll">刷新</button>
    </header>

    <p v-if="panelError" class="panel-error" role="alert">{{ panelError }}</p>
    <p v-if="panelMessage" class="panel-message" role="status">{{ panelMessage }}</p>

    <div class="panel-grid">
      <!-- 交付单受理 -->
      <article class="panel-card">
        <div class="card-head"><h4>① 受理封确认交付单</h4></div>
        <div class="accept-row">
          <select v-model="acceptRef" data-testid="nota-order-select">
            <option value="">选择已留档交付单…</option>
            <option v-for="o in orders" :key="String(o.id)" :value="String(o['交付单编号'])">
              {{ o['交付单编号'] }}｜{{ o['批次编号'] }}｜{{ (o['生效成员集合'] || []).join('/') || '空' }}｜{{ o['受理状态'] }}
            </option>
          </select>
          <input v-model="acceptRefManual" data-testid="nota-accept-ref" placeholder="或粘贴交付单/回执编号" />
          <button class="btn primary" type="button" data-testid="nota-accept" :disabled="busy" @click="acceptDelivery">
            存证受理
          </button>
        </div>
        <div v-if="acceptResult" class="result-box" data-testid="nota-accept-result">
          <p class="result-msg">{{ acceptResult.message }}</p>
          <div class="chip-row">
            <span v-for="t in acceptResult.todos || []" :key="String(t.id)" class="chip chip-ok">
              {{ t['成员编号'] }} × {{ t['用章数量'] }} 章 → {{ t['待办编号'] }}
            </span>
          </div>
        </div>

        <h4 class="sub-title">③ 剩余成员单独办理</h4>
        <div class="accept-row">
          <input v-model="soloBatch" data-testid="nota-solo-batch" placeholder="批次编号，如 B1" />
          <input v-model="soloMember" data-testid="nota-solo-member" placeholder="成员编号，如 R2" />
          <input v-model.number="soloCount" type="number" min="1" data-testid="nota-solo-count" placeholder="用章数量" />
          <button class="btn" type="button" data-testid="nota-solo-submit" :disabled="busy" @click="individual">单独存证</button>
        </div>

        <h4 class="sub-title">④ 旧存证回查</h4>
        <div class="accept-row">
          <input v-model="evidenceRef" data-testid="nota-evidence-ref" placeholder="交付单编号，如 DEL-B1-01" />
          <button class="btn" type="button" data-testid="nota-evidence-btn" :disabled="busy" @click="loadEvidence">回查</button>
        </div>
        <div v-if="evidence" class="evidence-box" data-testid="nota-evidence-box">
          <p class="evidence-check">
            旧生效成员集合：{{ (evidence.核对?.['旧生效成员集合'] || []).join('、') }}；
            数量 {{ evidence.核对?.['旧生效成员数量'] }}；用章合计 {{ evidence.核对?.['旧用章数量合计'] }}；
            快照自洽：{{ evidence.核对?.['快照自洽'] ? '是' : '否' }}；存证 {{ evidence.核对?.['存证条数'] }} 条。
          </p>
          <table class="data-table mini">
            <thead><tr><th>存证编号</th><th>交付单</th><th>成员</th><th>用章</th><th>状态</th><th>交易哈希</th></tr></thead>
            <tbody>
              <tr v-for="n in evidence.notarize || []" :key="String(n.id)">
                <td>{{ n['存证编号'] }}</td><td>{{ n['交付单编号'] || '单独办理' }}</td>
                <td>{{ n['成员编号'] }}</td><td>{{ n['用章数量'] }}</td><td>{{ n.status }}</td>
                <td class="hash-cell">{{ n['交易哈希'] || '待上链' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </article>

      <!-- 存证待办队列 -->
      <article class="panel-card">
        <div class="card-head">
          <h4>② 存证待办队列（{{ todos.length }}）</h4>
          <div class="card-actions">
            <button class="link" :class="{ active: todoFilter === '' }" type="button" @click="todoFilter = ''">全部</button>
            <button class="link" :class="{ active: todoFilter === '待存证' }" type="button" @click="todoFilter = '待存证'">待存证</button>
            <button class="link" :class="{ active: todoFilter === '已存证' }" type="button" @click="todoFilter = '已存证'">已存证</button>
          </div>
        </div>
        <div class="table-scroll mini">
          <table class="data-table">
            <thead>
              <tr><th>待办编号</th><th>交付单</th><th>批次</th><th>成员</th><th>用章</th><th>状态</th><th>交易哈希</th><th>操作</th></tr>
            </thead>
            <tbody>
              <tr v-for="t in filteredTodos" :key="String(t.id)" :data-testid="`nota-todo-row-${t['待办编号']}`">
                <td>{{ t['待办编号'] }}</td>
                <td>{{ t['交付单编号'] || '单独办理' }}</td>
                <td>{{ t['批次编号'] }}</td>
                <td>{{ t['成员编号'] }}</td>
                <td>{{ t['用章数量'] }}</td>
                <td>
                  <span class="status-badge" :class="t['状态'] === '已存证' ? 'ok' : 'warn'">{{ t['状态'] }}</span>
                </td>
                <td class="hash-cell">{{ t['交易哈希'] || '—' }}</td>
                <td>
                  <button class="link" type="button"
                          :data-testid="`nota-process-${t['待办编号']}`"
                          :disabled="t['状态'] === '已存证' || busy"
                          @click="processTodo(String(t['待办编号']))">办理存证</button>
                </td>
              </tr>
              <tr v-if="!filteredTodos.length"><td colspan="8" class="empty-state">暂无待办：先在左侧受理一张封确认交付单。</td></tr>
            </tbody>
          </table>
        </div>
      </article>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { sealFlowApi } from '@/api/backend-service'

type FlowRow = Record<string, any>

const orders = ref<FlowRow[]>([])
const todos = ref<FlowRow[]>([])
const todoFilter = ref('')

const acceptRef = ref('')
const acceptRefManual = ref('')
const acceptResult = ref<FlowRow | null>(null)

const soloBatch = ref('B1')
const soloMember = ref('')
const soloCount = ref<number>(1)

const evidenceRef = ref('')
const evidence = ref<FlowRow | null>(null)

const busy = ref(false)
const panelError = ref('')
const panelMessage = ref('')

const filteredTodos = computed(() =>
  todoFilter.value ? todos.value.filter((t) => String(t['状态']) === todoFilter.value) : todos.value,
)

function flash(message: string, isError = false) {
  if (isError) {
    panelError.value = message
    panelMessage.value = ''
  } else {
    panelMessage.value = message
    panelError.value = ''
  }
}

async function reloadAll() {
  busy.value = true
  try {
    const [orderPage, todoPage] = await Promise.all([
      sealFlowApi.listOrders(),
      sealFlowApi.listTodos(),
    ])
    orders.value = (orderPage.items || []) as FlowRow[]
    todos.value = (todoPage.items || []) as FlowRow[]
  } catch (error) {
    flash(error instanceof Error ? error.message : '存证工作台读取失败', true)
  } finally {
    busy.value = false
  }
}

async function acceptDelivery() {
  const ref = acceptRefManual.value.trim() || acceptRef.value
  if (!ref) {
    flash('请选择或填写要受理的封确认交付单/回执编号', true)
    return
  }
  busy.value = true
  panelError.value = ''
  try {
    const result = await sealFlowApi.acceptDelivery({ delivery_no: ref })
    acceptResult.value = result
    flash(result.message || '受理完成')
    acceptRefManual.value = ''
    await reloadAll()
  } catch (error) {
    flash(error instanceof Error ? error.message : '存证受理失败', true)
  } finally {
    busy.value = false
  }
}

async function processTodo(todoNo: string) {
  busy.value = true
  try {
    const result = await sealFlowApi.processTodo(todoNo)
    flash(result.message || '待办已办理')
    await reloadAll()
  } catch (error) {
    flash(error instanceof Error ? error.message : '待办办理失败', true)
  } finally {
    busy.value = false
  }
}

async function individual() {
  if (!soloBatch.value.trim() || !soloMember.value.trim()) {
    flash('请填写批次编号与成员编号', true)
    return
  }
  busy.value = true
  try {
    const result = await sealFlowApi.individualNotarize({
      批次编号: soloBatch.value.trim(),
      成员编号: soloMember.value.trim(),
      用章数量: Number(soloCount.value) || 1,
    })
    flash(result.message || '单独存证完成')
    soloMember.value = ''
    await reloadAll()
  } catch (error) {
    flash(error instanceof Error ? error.message : '单独办理失败', true)
  } finally {
    busy.value = false
  }
}

async function loadEvidence() {
  if (!evidenceRef.value.trim()) {
    flash('请填写交付单编号', true)
    return
  }
  try {
    evidence.value = await sealFlowApi.evidence(evidenceRef.value.trim())
  } catch (error) {
    flash(error instanceof Error ? error.message : '旧存证回查失败', true)
  }
}

onMounted(reloadAll)
</script>

<style scoped>
.nota-panel { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; margin: 12px 0 16px; }
.panel-head { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; flex-wrap: wrap; }
.panel-head h3 { margin: 0 0 4px; font-size: 16px; }
.panel-hint { margin: 0; color: var(--muted); font-size: 12px; max-width: 760px; line-height: 1.6; }
.panel-error { color: #b42318; font-size: 13px; margin: 8px 0 0; }
.panel-message { color: #157347; font-size: 13px; margin: 8px 0 0; }
.panel-grid { display: grid; grid-template-columns: 1.1fr 1fr; gap: 12px; margin-top: 12px; }
@media (max-width: 1100px) { .panel-grid { grid-template-columns: 1fr; } }
.panel-card { border: 1px solid var(--border); border-radius: 8px; padding: 12px; }
.card-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.card-head h4 { margin: 0; font-size: 14px; }
.card-actions { display: flex; gap: 10px; }
.card-actions .link.active { font-weight: 700; text-decoration: underline; }
.sub-title { font-size: 13px; margin: 16px 0 8px; }
.accept-row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.accept-row select, .accept-row input { border: 1px solid var(--border); border-radius: 6px; padding: 7px 9px; font-size: 13px; }
.accept-row select { flex: 1; min-width: 220px; }
.accept-row input { width: 170px; }
.result-box { margin-top: 10px; border: 1px solid #b7e4c7; background: #f3fbf5; border-radius: 8px; padding: 8px 10px; }
.result-msg { margin: 0 0 6px; font-size: 12px; line-height: 1.6; }
.chip-row { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { display: inline-block; background: #eef2f7; border: 1px solid var(--border); border-radius: 999px; padding: 2px 10px; font-size: 12px; }
.chip-ok { background: #e7f6ec; border-color: #b7e4c7; color: #157347; }
.table-scroll { overflow-x: auto; }
.table-scroll.mini { max-height: 320px; overflow-y: auto; }
.status-badge { display: inline-block; border-radius: 4px; padding: 1px 8px; font-size: 12px; }
.status-badge.ok { background: #e7f6ec; color: #157347; }
.status-badge.warn { background: #fff4e5; color: #b35c00; }
.hash-cell { font-family: monospace; font-size: 11px; word-break: break-all; max-width: 180px; }
.evidence-box { margin-top: 12px; border-top: 1px solid var(--border); padding-top: 10px; }
.evidence-check { font-size: 12px; line-height: 1.7; color: #334155; }
.data-table.mini { font-size: 12px; }
</style>
