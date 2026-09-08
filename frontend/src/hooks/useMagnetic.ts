import { useEffect, useRef } from 'react'
import { useEffectsEnabled } from '../utils/effects'

/**
 * 磁吸指针：把元素朝指针方向轻微牵引，离开后弹回。
 *
 * 两个稳定性要点：
 * 1. 命中矩形用「当前矩形 - 已应用的磁吸位移」还原成基准矩形，避免
 *    「位移→矩形变化→位移」的正反馈抖动；
 * 2. 每帧最多读取一次 getBoundingClientRect（在 rAF 内计算），不做逐事件布局读取。
 */
export function useMagnetic<T extends HTMLElement>(strength = 0.28, radius = 96) {
  const ref = useRef<T | null>(null)
  const effects = useEffectsEnabled()

  useEffect(() => {
    const el = ref.current
    if (!el || !effects) return
    let frame: number | null = null
    let tx = 0
    let ty = 0
    let cx = 0
    let cy = 0
    let pointerX = 0
    let pointerY = 0
    let hasPointer = false

    const apply = () => {
      frame = null
      if (hasPointer) {
        const r = el.getBoundingClientRect()
        // 还原基准矩形（getBoundingClientRect 含已应用的 translate）
        const baseLeft = r.left - cx
        const baseTop = r.top - cy
        const dx = pointerX - (baseLeft + r.width / 2)
        const dy = pointerY - (baseTop + r.height / 2)
        const dist = Math.hypot(dx, dy)
        const reach = radius + Math.max(r.width, r.height) / 2
        if (dist > reach) {
          tx = 0
          ty = 0
        } else {
          const falloff = 1 - dist / reach
          tx = dx * strength * falloff
          ty = dy * strength * falloff
        }
      }
      cx += (tx - cx) * 0.22
      cy += (ty - cy) * 0.22
      el.style.setProperty('--mag-x', `${cx.toFixed(2)}px`)
      el.style.setProperty('--mag-y', `${cy.toFixed(2)}px`)
      if (Math.abs(tx - cx) > 0.2 || Math.abs(ty - cy) > 0.2) {
        frame = requestAnimationFrame(apply)
      }
    }
    const kick = () => { if (frame === null) frame = requestAnimationFrame(apply) }

    const onMove = (e: PointerEvent) => {
      if (e.pointerType && e.pointerType !== 'mouse') {
        hasPointer = false
        tx = 0
        ty = 0
        kick()
        return
      }
      pointerX = e.clientX
      pointerY = e.clientY
      hasPointer = true
      kick()
    }
    const onLeave = () => {
      hasPointer = false
      tx = 0
      ty = 0
      kick()
    }

    window.addEventListener('pointermove', onMove, { passive: true })
    el.addEventListener('pointerleave', onLeave)
    return () => {
      window.removeEventListener('pointermove', onMove)
      el.removeEventListener('pointerleave', onLeave)
      if (frame !== null) cancelAnimationFrame(frame)
    }
  }, [strength, radius, effects])

  return ref
}

export default useMagnetic
