import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ---------------------------------------------------------------------------
// 批量签章封确认流程（成员 / 交付单回执 / 存证受理与待办）
// 后端统一返回 { ok, message, ... } 信封；这里保留宽松类型，面板按需取值。
// ---------------------------------------------------------------------------

export type FlowResult = Record<string, any>

async function postFlow(path: string, body: Record<string, unknown> = {}): Promise<FlowResult> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  let payload: any = null
  try {
    payload = await response.json()
  } catch {
    throw new Error(`接口返回 ${response.status}，响应无法解析`)
  }
  if (response.status === 504) {
    // 演练「封确认回包中断」：服务端通常已留档，调用方可凭同一幂等键重试。
    throw new Error(payload?.detail || '封确认回包中断（服务端已留档，可重试辨认原回执）')
  }
  if (!response.ok) throw new Error(payload?.detail || `接口返回 ${response.status}，数据未更新`)
  return payload as FlowResult
}

async function getFlow(path: string): Promise<FlowResult> {
  const response = await request(path)
  if (!response.ok) throw new Error('流程数据读取失败')
  return (await response.json()) as FlowResult
}

export const sealFlowApi = {
  listMembers: (batchRef: string) => getFlow(`/api/batch/${encodeURIComponent(batchRef)}/members`),
  addMember: (batchRef: string, body: Record<string, unknown>) =>
    postFlow(`/api/batch/${encodeURIComponent(batchRef)}/members`, body),
  confirmMember: (batchRef: string, memberRef: string) =>
    postFlow(`/api/batch/${encodeURIComponent(batchRef)}/members/${encodeURIComponent(memberRef)}/confirm`),
  submitConfirm: (batchRef: string, body: Record<string, unknown>) =>
    postFlow(`/api/batch/${encodeURIComponent(batchRef)}/seal-confirm`, body),
  listOrders: (batchRef?: string) =>
    getFlow(batchRef
      ? `/api/batch/${encodeURIComponent(batchRef)}/seal-orders`
      : '/api/seal-orders'),
  continuation: (batchRef: string) =>
    getFlow(`/api/batch/${encodeURIComponent(batchRef)}/continuation`),
  getOrder: (orderRef: string) => getFlow(`/api/seal-orders/${encodeURIComponent(orderRef)}`),
  timeoutOrder: (orderRef: string, reason = '') =>
    postFlow(`/api/seal-orders/${encodeURIComponent(orderRef)}/timeout`, { reason }),
  evidence: (orderRef: string) =>
    getFlow(`/api/seal-orders/${encodeURIComponent(orderRef)}/evidence`),
  acceptDelivery: (body: Record<string, unknown>) => postFlow('/api/notarize/accept-delivery', body),
  listTodos: (params: Record<string, string> = {}) => {
    const query = new URLSearchParams(params).toString()
    return getFlow(`/api/notarize/todos${query ? `?${query}` : ''}`)
  },
  processTodo: (todoRef: string) =>
    postFlow(`/api/notarize/todos/${encodeURIComponent(todoRef)}/process`, {}),
  individualNotarize: (body: Record<string, unknown>) =>
    postFlow('/api/notarize/individual', body),
}

