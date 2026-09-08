import { useEffect, useRef } from 'react'
import { useEffectsEnabled } from '../utils/effects'

/**
 * 跟随鼠标的氛围光晕：一层大面积柔光 + 一枚高亮核心。
 * 仅精确指针设备启用；指针静止后自动停掉 rAF，避免持续占用。
 */
export default function AmbientCursor() {
  const glowRef = useRef<HTMLDivElement | null>(null)
  const coreRef = useRef<HTMLDivElement | null>(null)
  const effects = useEffectsEnabled()

  useEffect(() => {
    if (!effects) return
    const glow = glowRef.current
    const core = coreRef.current
    if (!glow || !core) return

    let targetX = window.innerWidth * 0.5
    let targetY = window.innerHeight * 0.3
    let x = targetX
    let y = targetY
    let frame: number | null = null
    let settledFrames = 0

    const tick = () => {
      x += (targetX - x) * 0.11
      y += (targetY - y) * 0.11
      const dx = Math.abs(targetX - x)
      const dy = Math.abs(targetY - y)
      glow.style.transform = `translate3d(${x}px, ${y}px, 0)`
      core.style.transform = `translate3d(${targetX}px, ${targetY}px, 0)`
      if (dx < 0.4 && dy < 0.4) {
        settledFrames += 1
        if (settledFrames > 6) { frame = null; return }
      } else {
        settledFrames = 0
      }
      frame = requestAnimationFrame(tick)
    }

    const onMove = (e: PointerEvent) => {
      if (e.pointerType && e.pointerType !== 'mouse') return
      targetX = e.clientX
      targetY = e.clientY
      if (glow.style.opacity !== '1') {
        glow.style.opacity = '1'
        core.style.opacity = '1'
      }
      if (frame === null) {
        settledFrames = 0
        frame = requestAnimationFrame(tick)
      }
    }
    const onLeave = () => {
      glow.style.opacity = '0'
      core.style.opacity = '0'
    }
    const onEnter = () => {
      // 只有已经收到过指针位置才点亮，避免首帧光晕卡在左上角
      if (glow.style.transform) {
        glow.style.opacity = '1'
        core.style.opacity = '1'
      }
    }

    window.addEventListener('pointermove', onMove, { passive: true })
    document.addEventListener('pointerleave', onLeave)
    document.addEventListener('pointerenter', onEnter)
    return () => {
      window.removeEventListener('pointermove', onMove)
      document.removeEventListener('pointerleave', onLeave)
      document.removeEventListener('pointerenter', onEnter)
      if (frame !== null) cancelAnimationFrame(frame)
    }
  }, [effects])

  return (
    <div className="ambient-cursor" aria-hidden="true">
      <div className="ambient-cursor-glow" ref={glowRef} />
      <div className="ambient-cursor-core" ref={coreRef} />
    </div>
  )
}
