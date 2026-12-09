import { useEffect, useState } from 'react'

/**
 * 搜索防抖：键盘停下 `delay` 毫秒后才把值提交给「真正发请求」的那一层。
 *
 * 为什么必须防抖：本库 20 万条记录，一次文件名 LIKE 查询实测约 2.6–3s 的纯全表扫描
 * （没有可用索引，见 `_build_file_filter_clauses`）。逐字触发等于每敲一个字母就
 * 让服务端打满一个核，而且上一发请求返回后往往已经过期被丢弃 —— 越打字越卡。
 *
 * 返回 `[committed, pending]`：
 * - `committed` 只让 MediaGrid 依赖，输入期间**不变化**，所以不会发请求；
 * - `pending` 提供给 UI 提示「还在输入」，避免用户以为搜索失灵。
 */
export const SEARCH_DEBOUNCE_MS = 650

/** 搜索词归一化：首尾空白不算有效输入 */
export function normalizeSearchTerm(raw: string): string {
  return String(raw ?? '').trim()
}

/**
 * 清空立即生效，不等待防抖：
 * 用户点 × 或把字删光时，意图已经明确（回到全量列表），再等 650ms 只会显得迟钝。
 */
export function debounceDelayFor(raw: string): number {
  return normalizeSearchTerm(raw) === '' ? 0 : SEARCH_DEBOUNCE_MS
}

export function useDebouncedValue<T>(value: T, delay: number): [T, boolean] {
  const [committed, setCommitted] = useState<T>(value)
  const pending = committed !== value

  useEffect(() => {
    if (committed === value) return
    const t = window.setTimeout(() => setCommitted(value), delay)
    return () => window.clearTimeout(t)
    // committed 更新后本效果会重跑，并命中上面 committed === value 的短路分支
  }, [value, delay, committed])

  return [committed, pending]
}

/** 搜索专用包装：归一化 + 清空立即生效 + 返回「正在输入」标记 */
export function useDebouncedSearch(raw: string): [string, boolean] {
  const trimmed = normalizeSearchTerm(raw)
  return useDebouncedValue(trimmed, debounceDelayFor(trimmed))
}
