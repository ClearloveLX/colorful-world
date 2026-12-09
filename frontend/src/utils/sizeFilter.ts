/**
 * 文件大小范围筛选（KB / MB / GB）的纯数值逻辑。
 *
 * 约定与 `durationFilter.ts` 完全一致：**输入框里存的是用户原始文本，单位只决定
 * 它被解释成多大**，发给后端时统一换算成字节（`min_size_bytes` / `max_size_bytes`），
 * 与数据库 `files.file_size` 列同一口径。
 *
 * 为什么也存原始文本：大小允许小数（1.5 GB），受控 `<input>` 在每次按键后
 * 会把 "1." 解析成 1 再回写，用户就打不出小数点了。
 *
 * 进制必须是 1024（KB=KiB），因为卡片上显示的大小走的是
 * `formatFileSize()`（同样除以 1024）—— 两边进制不一致时，
 * 用户填「最小 1 MB」却看到 0.95M 的卡片，会以为是筛选坏了。
 */

export type SizeUnit = 'kb' | 'mb' | 'gb'

export const SIZE_UNIT_BYTES: Record<SizeUnit, number> = {
  kb: 1024,
  mb: 1024 ** 2,
  gb: 1024 ** 3,
}

export const SIZE_UNIT_LABELS: Record<SizeUnit, string> = {
  kb: 'KB',
  mb: 'MB',
  gb: 'GB',
}

/** 只接受非负整数或小数（不允许负号 / 科学计数法 / 空白夹杂） */
const SIZE_INPUT_RE = /^\d+(\.\d+)?$/

/**
 * 用户输入 → 字节。
 * 空、非法、负数一律返回 `undefined`（= 该端不限制），所以打字中间态
 * （如 "1."）不会触发一次错误的筛选。
 */
export function parseSizeBytes(raw: string | number | null | undefined, unit: SizeUnit): number | undefined {
  const text = String(raw ?? '').trim()
  if (!text || !SIZE_INPUT_RE.test(text)) return undefined
  const n = Number(text)
  if (!Number.isFinite(n) || n < 0) return undefined
  return Math.round(n * SIZE_UNIT_BYTES[unit])
}

/**
 * 定点小数字符串（去掉尾随 0），**绝不产生 "9.5e-7" 这种科学计数法** ——
 * 输入框的校验正则不接受 `e`，一旦写回科学计数法，这一端会静默变成"不限制"。
 */
function fixedDecimal(value: number, decimals: number): string {
  const text = value.toFixed(decimals)
  if (!text.includes('.')) return text
  return text.replace(/0+$/, '').replace(/\.$/, '')
}

/**
 * 切换 KB/MB/GB 时保持"有效大小"不变：2048 KB → 2 MB，100 KB → 0.1 MB。
 * 空值/非法值原样返回；保留最多 2 位小数以限制来回切换的舍入漂移。
 *
 * ⚠ 大小与时长不同：单位跨度是 1024 倍，`toFixed(2)` 会把「500 KB」在切到 GB 时
 * 直接抹成 "0"，而 0 字节是**一个真实的筛选条件**（上限 0 = 只留空文件），
 * 用户什么都没点、筛选结果却变了。所以向上换大单位被舍入到 0 时，逐位加精度
 * 直到能表示出来（500 KB → 0.0005 GB），保证"有效大小"始终不归零。
 */
export function convertSizeValue(raw: string, from: SizeUnit, to: SizeUnit): string {
  if (from === to) return raw
  const text = String(raw ?? '').trim()
  if (!text || !SIZE_INPUT_RE.test(text)) return raw
  const n = Number(text)
  if (!Number.isFinite(n)) return raw
  const converted = n * (SIZE_UNIT_BYTES[from] / SIZE_UNIT_BYTES[to])
  let result = fixedDecimal(converted, 2)
  if (n > 0 && Number(result) === 0) {
    for (let decimals = 3; decimals <= 12; decimals++) {
      result = fixedDecimal(converted, decimals)
      if (Number(result) !== 0) break
    }
  }
  return result
}

/** 该端是否构成一个有效筛选（用于「重置 N」计数与空状态判断） */
export function isSizeInputActive(raw: string | null | undefined, unit: SizeUnit): boolean {
  return parseSizeBytes(raw, unit) !== undefined
}
