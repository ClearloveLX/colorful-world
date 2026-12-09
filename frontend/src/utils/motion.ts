/** 全局动效工具：纯函数集中在此，便于单测与复用。 */

/** 用户是否开启了「减弱动态效果」 */
export function prefersReducedMotion(): boolean {
  try {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches
  } catch {
    return false
  }
}

export function clamp(n: number, min: number, max: number): number {
  if (Number.isNaN(n)) return min
  return n < min ? min : n > max ? max : n
}

export function clamp01(n: number): number {
  return clamp(n, 0, 1)
}

export function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * t
}

/**
 * 页面滚动进度 0–1（用于回到顶部按钮的进度环）。
 * 文档不可滚动时返回 0，避免 NaN 或除零。
 */
export function scrollProgress(scrollTop: number, scrollHeight: number, innerHeight: number): number {
  const max = scrollHeight - innerHeight
  if (!Number.isFinite(max) || max <= 0) return 0
  return clamp01(scrollTop / max)
}

export type Tilt = { rx: number; ry: number; mx: number; my: number }

/**
 * 由指针位置推导卡片 3D 倾斜角度与光斑坐标。
 * 指针在中心 → 角度为 0；右上角 → 卡片向右上翘起。
 * mx / my 为卡片内百分比坐标（0–100），供 CSS 光斑使用。
 */
export function tiltFromPointer(
  pointerX: number,
  pointerY: number,
  rect: { left: number; top: number; width: number; height: number },
  maxDeg = 14,
): Tilt {
  const w = rect.width || 1
  const h = rect.height || 1
  const nx = clamp01((pointerX - rect.left) / w) - 0.5
  const ny = clamp01((pointerY - rect.top) / h) - 0.5
  return {
    ry: Number((nx * maxDeg * 2).toFixed(3)),
    rx: Number((-ny * maxDeg * 2).toFixed(3)),
    mx: Number(((nx + 0.5) * 100).toFixed(2)),
    my: Number(((ny + 0.5) * 100).toFixed(2)),
  }
}

export type CoverPhase = 'pending' | 'waiting' | 'landed' | 'failed'

/**
 * 会话级封面缓存：记住哪些地址已经成功解码过。
 * 卡片重新挂载时（翻页 / 列宽变化 / 排序切换）直接以最终状态呈现，
 * 不再把淡入动画重放一遍 —— 这是"图片加载时突然闪一下"的主因之一。
 */
export const coverCache = new Map<string, 'ok' | 'fail'>()

/** 单个地址的会话状态；undefined = 本次会话还没加载过 */
export function coverStatus(url: string | null | undefined): 'ok' | 'fail' | undefined {
  if (!url) return undefined
  return coverCache.get(url)
}

/** 记录一次加载结果（失败也记：避免反复重试同一个坏地址） */
export function setCoverStatus(url: string | null | undefined, status: 'ok' | 'fail'): void {
  if (!url) return
  if (status === 'fail' && coverCache.get(url) === 'ok') return
  coverCache.set(url, status)
}

/** 测试/切库用：清空会话缓存 */
export function resetCoverCache(): void {
  coverCache.clear()
}

/**
 * 图片最终呈现状态机（纯函数，便于单测）。
 * - pending：还没进入视口，什么都不要做（连占位图都不加载）
 * - landed ：可以立刻以最终 opacity 呈现 —— 本轮加载完成，或本次会话早已加载过
 * - failed ：连兜底地址都失败了
 * - waiting：等待解码，此时才需要模糊占位图垫在下面
 *
 * 关键点：`cached` 让「重新挂载」不再重播淡入动画。
 * 之前每次重新挂载（翻页、列宽变化、切换排序）都会把 imgFade 从 opacity:0 重放一遍，
 * 于是已缓存、本可瞬间显示的图片反而"闪一下"。
 */
export function coverPhase(inView: boolean, loaded: boolean, cached: boolean, failed: boolean): CoverPhase {
  if (failed) return 'failed'
  if (!inView) return 'pending'
  if (loaded || cached) return 'landed'
  return 'waiting'
}

/**
 * 是否值得启动视频悬停预览。
 * 指针在封面里"路过"时不该触发解码 —— 之前横扫一行卡片会连续起播 N 个视频，
 * 网络与解码被打满，正是"鼠标来回切换特别卡"的元凶之一。
 */
export function previewWorthStarting(startX: number, startY: number, x: number, y: number, maxTravel = 34): boolean {
  const dx = x - startX
  const dy = y - startY
  return Math.sqrt(dx * dx + dy * dy) <= maxTravel
}

/**
 * 单张卡片的几何指纹。只有这个值变化时才需要重测封面区域：
 * 之前每帧都可能调用 getBoundingClientRect()（强制同步布局），
 * 而同一帧里刚写入过 --tilt-* 自定义属性 → 每次指针移动都触发整卡重排。
 */
export function cardGeometrySignature(w: number, h: number, imageHeight: number): string {
  return `${Math.round(w)}x${Math.round(h)}x${Math.round(imageHeight)}`
}

/** Animate the existing wrapper, never remount its media or wait for an exit phase. */
export function animateMediaChange(
  element: Pick<HTMLElement, 'animate'> | null,
  enabled: boolean,
): Animation | undefined {
  if (!enabled || !element || typeof element.animate !== 'function') return
  try {
    return element.animate(
      [{ opacity: 0.76, transform: 'scale(0.992)' }, { opacity: 1, transform: 'scale(1)' }],
      { duration: 260, easing: 'cubic-bezier(0.16, 1, 0.3, 1)' },
    )
  } catch {
    // Animation support must never prevent viewing the media.
    return
  }
}

/** 节流到每帧一次（rAF）；返回的函数带 cancel。 */
export function rafThrottle<T extends (...args: never[]) => void>(fn: T): ((...args: Parameters<T>) => void) & { cancel: () => void } {
  let frame: number | null = null
  let lastArgs: Parameters<T> | null = null
  const run = () => {
    frame = null
    const args = lastArgs
    lastArgs = null
    if (args) fn(...args)
  }
  const wrapped = (...args: Parameters<T>) => {
    lastArgs = args
    if (frame === null) frame = requestAnimationFrame(run)
  }
  wrapped.cancel = () => {
    if (frame !== null) cancelAnimationFrame(frame)
    frame = null
    lastArgs = null
  }
  return wrapped
}
