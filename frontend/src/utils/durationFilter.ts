/**
 * 时长范围筛选（秒 / 分）的纯数值逻辑。
 *
 * 约定：**输入框里存的是用户原始文本，单位只决定它被解释成多长**，
 * 发给后端时统一换算成毫秒（`min_duration_ms` / `max_duration_ms`），
 * 与数据库 `files.duration_ms` 列同一口径。
 *
 * 为什么不把输入框存成数字：时长允许小数（1.5 分），而受控的
 * `<input>` 在每次按键后把 "1." 解析成 1 再回写，用户就打不出小数点了。
 * 存原始文本可以让输入过程零干扰，非法文本只是"该端不限制"。
 */

export type DurationUnit = 'sec' | 'min'

export const DURATION_UNIT_MS: Record<DurationUnit, number> = {
  sec: 1000,
  min: 60_000,
}

export const DURATION_UNIT_LABELS: Record<DurationUnit, string> = {
  sec: '秒',
  min: '分',
}

/** 只接受非负整数或小数（不允许负号 / 科学计数法 / 空白夹杂） */
const DURATION_INPUT_RE = /^\d+(\.\d+)?$/

/**
 * 用户输入 → 毫秒。
 * 空、非法、负数一律返回 `undefined`（= 该端不限制），所以打字中间态
 * （如 "1."）不会触发一次错误的筛选。
 */
export function parseDurationMs(raw: string | number | null | undefined, unit: DurationUnit): number | undefined {
  const text = String(raw ?? '').trim()
  if (!text || !DURATION_INPUT_RE.test(text)) return undefined
  const n = Number(text)
  if (!Number.isFinite(n) || n < 0) return undefined
  return Math.round(n * DURATION_UNIT_MS[unit])
}

/**
 * 切换秒/分时保持"有效时长"不变：120 秒 → 2 分，100 秒 → 1.67 分。
 * 空值/非法值原样返回；保留最多 2 位小数以限制来回切换的舍入漂移。
 */
export function convertDurationValue(raw: string, from: DurationUnit, to: DurationUnit): string {
  if (from === to) return raw
  const text = String(raw ?? '').trim()
  if (!text || !DURATION_INPUT_RE.test(text)) return raw
  const n = Number(text)
  if (!Number.isFinite(n)) return raw
  const converted = n * (DURATION_UNIT_MS[from] / DURATION_UNIT_MS[to])
  return String(Number(converted.toFixed(2)))
}

/** 该端是否构成一个有效筛选（用于「重置 N」计数与空状态判断） */
export function isDurationInputActive(raw: string | null | undefined, unit: DurationUnit): boolean {
  return parseDurationMs(raw, unit) !== undefined
}
