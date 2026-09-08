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
