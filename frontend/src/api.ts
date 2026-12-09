import type { MediaKind, Model, Tag, MediaItem } from './types'

const API_BASE = '/api'

const q = (params: Record<string, string | number | boolean | undefined>) => {
  const sp = new URLSearchParams()
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null) sp.append(k, String(v))
  })
  return sp.toString()
}

/** 带超时 + 外部 AbortSignal 联动的 fetch：任何调用方无需再重复实现取消逻辑 */
async function fetchWithTimeout<T>(url: string, init: RequestInit = {}, timeoutMs = 15000, signal?: AbortSignal): Promise<T> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  const onExternalAbort = () => controller.abort()
  try {
    if (signal) {
      if (signal.aborted) controller.abort()
      else signal.addEventListener('abort', onExternalAbort, { once: true })
    }
    const r = await fetch(url, { ...init, signal: controller.signal })
    if (!r.ok) throw new Error(String(r.status))
    return r.json()
  } finally {
    clearTimeout(timer)
    if (signal) signal.removeEventListener('abort', onExternalAbort)
  }
}

async function get<T>(url: string, init?: RequestInit, timeoutMs = 15000): Promise<T> {
  return fetchWithTimeout<T>(url, init, timeoutMs)
}

async function getWithFallback<T>(path: string): Promise<T> {
  const base = API_BASE
  const abs = path.startsWith('http') ? path : `${base}${path}`
  return await get<T>(abs)
}

async function getRetry<T>(path: string, attempts = 3, delayMs = 400): Promise<T> {
  let lastErr: any
  for (let i = 0; i < attempts; i++) {
    try {
      return await getWithFallback<T>(path)
    } catch (e) {
      lastErr = e
      await new Promise(r => setTimeout(r, delayMs))
    }
  }
  throw lastErr
}

export async function fetchModels(): Promise<Model[]> {
  try {
    return await getRetry<Model[]>('/models')
  } catch {
    return []
  }
}

export async function fetchTags(): Promise<Tag[]> {
  try {
    return await getRetry<Tag[]>('/tags')
  } catch {
    return []
  }
}

export async function recalcTagCounts(): Promise<{ ok: boolean }> {
  const r = await fetch(`${API_BASE}/tags/recalc`, { method: 'POST' })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}

export type MediaQuery = {
  model_ids?: string[]
  tag_ids?: string[]
  exclude_tag_ids?: string[]
  page?: number
  page_size?: number
  strict?: boolean
  min_heat?: number
  max_heat?: number
  /** 时长范围（毫秒，对应 files.duration_ms）；不传 = 该端不限 */
  min_duration_ms?: number
  max_duration_ms?: number
  /** 文件大小范围（字节，对应 files.file_size）；不传 = 该端不限 */
  min_size_bytes?: number
  max_size_bytes?: number
  order?: 'recent' | 'recent_asc' | 'random' | 'duration' | 'duration_asc' | 'heat' | 'heat_asc'
  seed?: number
  name?: string
  media_kind?: MediaKind | 'all'
  edit_mode?: boolean
  true_random?: boolean
  /** keyset 游标（"v1|v2|v3"，与 ORDER BY 列对应），提供时服务端忽略 page/offset */
  cursor?: string
}

export type TrueRandomCacheMeta = {
  enabled: boolean
  active: boolean
  cached_count: number
}

export type MediaResponse = {
  items: MediaItem[]
  hasMore: boolean
  true_random_cache?: TrueRandomCacheMeta
}

export type TrueRandomCacheSettings = {
  enabled: boolean
  cached_count: number
  source: string
}

export type PositionQuery = {
  order: 'recent' | 'recent_asc' | 'duration' | 'duration_asc' | 'heat' | 'heat_asc'
  model_ids?: string[]
  tag_ids?: string[]
  exclude_tag_ids?: string[]
  strict?: boolean
  min_heat?: number
  max_heat?: number
  min_duration_ms?: number
  max_duration_ms?: number
  min_size_bytes?: number
  max_size_bytes?: number
  name?: string
  media_kind?: MediaKind | 'all'
  page_size?: number
}

export type PositionResponse = {
  rank: number
  page: number
  page_size: number
}

export async function fetchFilePosition(fileId: string, params: PositionQuery): Promise<PositionResponse> {
  const s = q({
    model_ids: params.model_ids?.join(',') || undefined,
    tag_ids: params.tag_ids?.join(',') || undefined,
    exclude_tag_ids: params.exclude_tag_ids?.join(',') || undefined,
    strict: params.strict ?? true,
    min_heat: params.min_heat,
    max_heat: params.max_heat,
    min_duration_ms: params.min_duration_ms,
    max_duration_ms: params.max_duration_ms,
    min_size_bytes: params.min_size_bytes,
    max_size_bytes: params.max_size_bytes,
    order: params.order,
    name: (params.name ?? '').trim() || undefined,
    media_kind: params.media_kind && params.media_kind !== 'all' ? params.media_kind : undefined,
    page_size: params.page_size ?? 30,
  })
  const url = `/media/${encodeURIComponent(fileId)}/position?${s}`
  return await getRetry<PositionResponse>(url)
}

export async function fetchMedia(params: MediaQuery, signal?: AbortSignal): Promise<MediaResponse> {
  const s = q({
    model_ids: params.model_ids?.join(',') || undefined,
    tag_ids: params.tag_ids?.join(',') || undefined,
    exclude_tag_ids: params.exclude_tag_ids?.join(',') || undefined,
    page: params.page ?? 1,
    page_size: params.page_size ?? 30,
    strict: params.strict ?? true,
    min_heat: params.min_heat,
    max_heat: params.max_heat,
    min_duration_ms: params.min_duration_ms,
    max_duration_ms: params.max_duration_ms,
    min_size_bytes: params.min_size_bytes,
    max_size_bytes: params.max_size_bytes,
    order: params.order,
    seed: params.seed,
    name: (params.name ?? '').trim() || undefined,
    media_kind: params.media_kind && params.media_kind !== 'all' ? params.media_kind : undefined,
    edit_mode: params.edit_mode,
    true_random: params.true_random,
    cursor: params.cursor,
  })
  const base = API_BASE
  const url = `${base}/media?${s}`
  return await fetchWithTimeout<MediaResponse>(url, {}, 15000, signal)
}

export async function likeMedia(fileId: string): Promise<{ ok: boolean; heat_value: number }> {
  const base = API_BASE
  const path = `/media/${encodeURIComponent(fileId)}/like`
  const r = await fetch(`${base}${path}`, { method: 'POST' })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}

export async function dislikeMedia(fileId: string): Promise<{ ok: boolean; heat_value: number }> {
  const base = API_BASE
  const path = `/media/${encodeURIComponent(fileId)}/dislike`
  const r = await fetch(`${base}${path}`, { method: 'POST' })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}

export async function bulkUpdateHeat(fileIds: string[], delta: number): Promise<{ ok: boolean; updated: number; skipped: number; errors: number }> {
  const r = await fetch(`${API_BASE}/files/bulk/heat`, {
    method: 'POST',
    headers: { 'Content-Type':'application/json' },
    body: JSON.stringify({ file_ids: fileIds, delta })
  })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}

export async function bulkBlacklist(fileIds: string[]): Promise<{ ok: boolean; updated: number; skipped: number; errors: number }> {
  const r = await fetch(`${API_BASE}/files/bulk/blacklist`, {
    method: 'POST',
    headers: { 'Content-Type':'application/json' },
    body: JSON.stringify({ file_ids: fileIds })
  })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}

export async function bulkSetMediaKind(fileIds: string[], mediaKind: MediaKind): Promise<{ ok: boolean; updated: number; media_kind: MediaKind }> {
  const r = await fetch(`${API_BASE}/files/bulk/media-kind`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ file_ids: fileIds, media_kind: mediaKind }),
  })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}

// open_helper 固定监听本机 4397（由 run_open_helper.ps1 启动）
const OPEN_HELPER_URL = 'http://127.0.0.1:4397'

export async function openInSystem(filePath: string): Promise<boolean> {
  if (!filePath) return false
  try {
    const u = new URL(filePath, window.location.origin)
    // 精确匹配 /api/file 端点（前缀校验过宽会放过 /api/file_evil 等伪造路径）
    if (u.pathname !== '/api/file') return false
    const b64 = u.searchParams.get('path')
    if (!b64) return false
    const tryPost = async (endpoint: string): Promise<boolean> => {
      const ac = new AbortController()
      const timer = setTimeout(() => ac.abort(), 1200)
      try {
        const r = await fetch(endpoint, { method: 'POST', signal: ac.signal })
        return r.ok
      } catch {
        return false
      } finally {
        clearTimeout(timer)
      }
    }
    // 优先走 open_helper（用户桌面会话），失败回退到 FastAPI 自身的 /api/open
    if (await tryPost(`${OPEN_HELPER_URL}/open?path=${encodeURIComponent(b64)}`)) return true
    return await tryPost(`/api/open?path=${encodeURIComponent(b64)}`)
  } catch {
    return false
  }
}

export async function validatePassword(code: string): Promise<{ ok: boolean }> {
  const s = q({ code })
  return await getRetry<{ ok: boolean }>(`/password/validate?${s}`)
}

export async function fetchCurrentPassword(): Promise<{ code: string }> {
  return await getRetry<{ code: string }>(`/password/current`)
}

export async function bulkAddTags(fileIds: string[], tagIds: string[]): Promise<{ ok: boolean; updated: number; skipped: number; errors: number }> {
  const r = await fetch(`${API_BASE}/files/bulk/add_tags`, {
    method: 'POST',
    headers: { 'Content-Type':'application/json' },
    body: JSON.stringify({ file_ids: fileIds, tag_ids: tagIds })
  })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}

export async function bulkRemoveTags(fileIds: string[], tagIds: string[]): Promise<{ ok: boolean; updated: number; skipped: number; errors: number }> {
  const r = await fetch(`${API_BASE}/files/bulk/remove_tags`, {
    method: 'POST',
    headers: { 'Content-Type':'application/json' },
    body: JSON.stringify({ file_ids: fileIds, tag_ids: tagIds })
  })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}


export type BulkChangeModelResult = {
  ok: boolean
  updated: number
  skipped: number
  errors: number
  moved: number
  moved_files?: number
}

export async function bulkChangeModel(
  fileIds: string[],
  second: string,
  third?: string | { oldModelId?: string; moveFiles?: boolean },
  fourth?: boolean,
): Promise<BulkChangeModelResult> {
  // 兼容两种调用：bulkChangeModel(ids, newModelId, {oldModelId, moveFiles})
  // 或 bulkChangeModel(ids, oldModelId, newModelId, moveFiles)
  let newModelId: string
  let oldModelId: string | undefined
  let moveFiles = true
  if (typeof third === 'string') {
    oldModelId = second
    newModelId = third
    if (typeof fourth === 'boolean') moveFiles = fourth
  } else {
    newModelId = second
    oldModelId = third?.oldModelId
    moveFiles = third?.moveFiles ?? true
  }
  const r = await fetch(`${API_BASE}/files/bulk/models`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      file_ids: fileIds,
      new_model_id: newModelId,
      model_ids: [newModelId],
      old_model_id: oldModelId,
      move_files: moveFiles,
    }),
  })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}


export const bulkChangeModels = bulkChangeModel

export async function fetchTrueRandomCacheSettings(): Promise<TrueRandomCacheSettings> {
  return await getRetry<TrueRandomCacheSettings>('/settings/true-random-cache')
}

export async function updateTrueRandomCacheSettings(enabled: boolean): Promise<TrueRandomCacheSettings & { ok: boolean }> {
  const r = await fetch(`${API_BASE}/settings/true-random-cache`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}

export async function clearTrueRandomCache(): Promise<{ ok: boolean; deleted: number; cached_count: number }> {
  const r = await fetch(`${API_BASE}/true-random-cache/clear`, { method: 'POST' })
  if (!r.ok) throw new Error(String(r.status))
  return r.json()
}
