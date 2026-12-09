import { clamp, clamp01 } from './motion'

/**
 * 锁屏纯计算工具：集中放置可单测的数值逻辑，组件只负责把它写进 CSS 变量。
 */

/**
 * 居中文本输入框里插入符的水平位置比例（0–1）。
 *
 * 居中对齐时文本整体宽度为 `length * advance`，左边界在 `(width - textW) / 2`，
 * 插入符位于文本右端 → `0.5 + length * advance / (2 * width)`。
 * 用于把「敲键涟漪」精确落在最后一个字符附近；钳制在 6%–94%，
 * 防止长密码时涟漪跑出输入框。
 */
export function caretRatio(length: number, advance: number, width: number): number {
  if (!Number.isFinite(length) || length <= 0) return 0.5
  const w = Number.isFinite(width) && width > 0 ? width : 1
  const a = Number.isFinite(advance) && advance > 0 ? advance : 1
  return clamp(0.5 + (length * a) / (2 * w), 0.06, 0.94)
}

/**
 * 输入能量 0–1：随已输入字符数增长，驱动锁屏光环 / 标题辉光的强度。
 * `full` 为达到满能量所需的字符数（默认 12）。
 */
export function lockEnergy(length: number, full = 12): number {
  if (!Number.isFinite(length) || length <= 0) return 0
  const f = Number.isFinite(full) && full > 0 ? full : 12
  return clamp01(length / f)
}

/**
 * 能量节点：长度 `total` 的 0/1 数组，已输入的字符点亮对应节点。
 *
 * 组件把它 map 成一行小灯，让「输了几个字符」在不显示明文的前提下可视化；
 * 满格时整行会额外辉光（由 CSS 的 .is-full 负责）。
 */
export function energyDots(length: number, total = 12): number[] {
  const t = Number.isFinite(total) && total > 0 ? Math.floor(total) : 12
  const n = Number.isFinite(length) && length > 0 ? Math.floor(length) : 0
  return Array.from({ length: t }, (_, i) => (i < n ? 1 : 0))
}

/**
 * 指针视差：把归一化指针坐标（0–1，页面左上为原点）换算成背景层位移。
 *
 * 背景层朝指针的**反方向**漂移（指针在右下 → 层向左上移），
 * `maxX/maxY` 是指针贴边时的最大位移（px），四周留一点余量避免露边。
 */
export function parallaxOffset(
  nx: number,
  ny: number,
  maxX = 30,
  maxY = 22,
): { x: number; y: number } {
  const fx = Number.isFinite(nx) ? clamp(nx, 0, 1) - 0.5 : 0
  const fy = Number.isFinite(ny) ? clamp(ny, 0, 1) - 0.5 : 0
  const mx = Number.isFinite(maxX) ? maxX : 30
  const my = Number.isFinite(maxY) ? maxY : 22
  return {
    x: Number((-fx * 2 * mx).toFixed(2)),
    y: Number((-fy * 2 * my).toFixed(2)),
  }
}

/** 解码动画用的乱码字形表（刻意不含空格，空格位置保持不变）。 */
const SCRAMBLE_GLYPHS = '01<>/\\|=+*#%@&$?ABCDEFGHIJKLMNOPQRSTUVWXYZ'

/** 确定性伪随机：同一 (i, seed, tick) 永远得到同一字形，便于测试与逐帧刷新。 */
function glyphAt(i: number, seed: number, tick: number): string {
  const v = Math.sin((i + 1) * 12.9898 + (seed + 1) * 78.233 + tick * 37.719) * 43758.5453
  const frac = v - Math.floor(v)
  return SCRAMBLE_GLYPHS[Math.floor(frac * SCRAMBLE_GLYPHS.length)] || SCRAMBLE_GLYPHS[0]
}

/**
 * 解码式文字动画：`progress` 从 0 到 1 时逐字揭示 `target`，
 * 未揭示的部分用乱码字形抖动（`tick` 递增即换一批字形）。
 *
 * 用于解锁成功的 "ACCESS GRANTED" —— 比直接淡入更有「系统验证通过」的质感。
 */
export function scrambleText(target: string, progress: number, seed = 0, tick = 0): string {
  const text = String(target ?? '')
  if (text.length === 0) return ''
  const p = clamp01(Number.isFinite(progress) ? progress : 0)
  const revealed = p >= 1 ? text.length : Math.floor(p * text.length)
  let out = ''
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]
    if (ch === ' ') {
      out += ' '
    } else if (i < revealed) {
      out += ch
    } else {
      out += glyphAt(i, seed, tick)
    }
  }
  return out
}
