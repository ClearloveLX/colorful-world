import { useCallback, useEffect, useRef, useState } from 'react'
import { clamp } from '../utils/motion'

type Props = {
  src: string
  alt: string
  /** 切换媒体时变化的值，用于重置缩放 */
  resetKey?: string | number
}

const MIN_SCALE = 0.6
const MAX_SCALE = 4
const DOUBLE_CLICK_SCALE = 2.4

/** 灯箱图片：滚轮以指针为锚点缩放、拖拽平移、双击切换、+/-/0 快捷键。 */
export default function ZoomableImage({ src, alt, resetKey }: Props) {
  const wrapRef = useRef<HTMLDivElement | null>(null)
  const imgRef = useRef<HTMLImageElement | null>(null)
  /** 目标值（指针驱动）与动画值（rAF 追赶） */
  const target = useRef({ scale: 1, tx: 0, ty: 0 })
  const current = useRef({ scale: 1, tx: 0, ty: 0 })
  const frame = useRef<number | null>(null)
  const dragging = useRef<{ x: number; y: number; tx: number; ty: number } | null>(null)
  const draggedRef = useRef(false)
  const hudTimer = useRef<number | null>(null)
  const [hud, setHud] = useState<string | null>(null)
  const [zoomed, setZoomed] = useState(false)

  const paint = useCallback(() => {
    const img = imgRef.current
    if (!img) return
    const { scale, tx, ty } = current.current
    img.style.transform = `translate3d(${tx.toFixed(2)}px, ${ty.toFixed(2)}px, 0) scale(${scale.toFixed(4)})`
  }, [])

  const kick = useCallback(() => {
    if (frame.current !== null) return
    const step = () => {
      const t = target.current
      const c = current.current
      c.scale += (t.scale - c.scale) * 0.28
      c.tx += (t.tx - c.tx) * 0.28
      c.ty += (t.ty - c.ty) * 0.28
      const settled = Math.abs(t.scale - c.scale) < 0.0008
        && Math.abs(t.tx - c.tx) < 0.12
        && Math.abs(t.ty - c.ty) < 0.12
      if (settled) {
        c.scale = t.scale
        c.tx = t.tx
        c.ty = t.ty
      }
      paint()
      if (settled) {
        frame.current = null
      } else {
        frame.current = requestAnimationFrame(step)
      }
    }
    frame.current = requestAnimationFrame(step)
  }, [paint])

  const showHud = useCallback((scale: number) => {
    setHud(`${Math.round(scale * 100)}%`)
    if (hudTimer.current) window.clearTimeout(hudTimer.current)
    hudTimer.current = window.setTimeout(() => setHud(null), 900)
  }, [])

  const clampPan = useCallback(() => {
    const img = imgRef.current
    const wrap = wrapRef.current
    const t = target.current
    if (!img || !wrap) return
    const baseW = img.offsetWidth || 1
    const baseH = img.offsetHeight || 1
    const maxX = Math.max(0, (baseW * t.scale - wrap.clientWidth) / 2)
    const maxY = Math.max(0, (baseH * t.scale - wrap.clientHeight) / 2)
    t.tx = clamp(t.tx, -maxX, maxX)
    t.ty = clamp(t.ty, -maxY, maxY)
  }, [])

  const setScale = useCallback((nextScale: number, originX?: number, originY?: number) => {
    const t = target.current
    const scale = clamp(nextScale, MIN_SCALE, MAX_SCALE)
    if (originX !== undefined && originY !== undefined) {
      const ix = (originX - t.tx) / t.scale
      const iy = (originY - t.ty) / t.scale
      t.tx = originX - ix * scale
      t.ty = originY - iy * scale
    } else {
      t.tx = (t.tx * scale) / (t.scale || 1)
      t.ty = (t.ty * scale) / (t.scale || 1)
    }
    t.scale = scale
    if (scale <= 1.001) {
      t.scale = 1
      t.tx = 0
      t.ty = 0
    }
    clampPan()
    setZoomed(t.scale > 1.001)
    showHud(t.scale)
    kick()
  }, [clampPan, kick, showHud])

  const reset = useCallback(() => {
    target.current = { scale: 1, tx: 0, ty: 0 }
    setZoomed(false)
    showHud(1)
    kick()
  }, [kick, showHud])

  // 切换媒体 / 重新打开时复位
  useEffect(() => {
    target.current = { scale: 1, tx: 0, ty: 0 }
    current.current = { scale: 1, tx: 0, ty: 0 }
    setZoomed(false)
    setHud(null)
    paint()
  }, [resetKey, src, paint])

  useEffect(() => () => {
    if (frame.current !== null) cancelAnimationFrame(frame.current)
    if (hudTimer.current) window.clearTimeout(hudTimer.current)
  }, [])

  useEffect(() => {
    const wrap = wrapRef.current
    if (!wrap) return
    const onWheel = (e: WheelEvent) => {
      e.preventDefault()
      const r = wrap.getBoundingClientRect()
      const ox = e.clientX - r.left - r.width / 2
      const oy = e.clientY - r.top - r.height / 2
      const factor = Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0016))
      setScale(target.current.scale * factor, ox, oy)
    }
    wrap.addEventListener('wheel', onWheel, { passive: false })
    return () => wrap.removeEventListener('wheel', onWheel)
  }, [setScale])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null
      const tag = t?.tagName?.toLowerCase() || ''
      if (tag === 'input' || tag === 'textarea' || t?.isContentEditable) return
      if (e.key === '+' || e.key === '=') { e.preventDefault(); setScale(target.current.scale * 1.35) }
      else if (e.key === '-' || e.key === '_') { e.preventDefault(); setScale(target.current.scale / 1.35) }
      else if (e.key === '0') { e.preventDefault(); reset() }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [setScale, reset])

  const onPointerDown = (e: React.PointerEvent) => {
    if (e.button !== 0) return
    draggedRef.current = false
    dragging.current = { x: e.clientX, y: e.clientY, tx: target.current.tx, ty: target.current.ty }
    ;(e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId)
  }
  const onPointerMove = (e: React.PointerEvent) => {
    const d = dragging.current
    if (!d) return
    const dx = e.clientX - d.x
    const dy = e.clientY - d.y
    if (!draggedRef.current && Math.hypot(dx, dy) > 4) draggedRef.current = true
    if (!draggedRef.current) return
    target.current.tx = d.tx + dx
    target.current.ty = d.ty + dy
    clampPan()
    kick()
  }
  const endDrag = (e: React.PointerEvent) => {
    dragging.current = null
    try { (e.currentTarget as HTMLElement).releasePointerCapture?.(e.pointerId) } catch {}
  }
  const onClick = (e: React.MouseEvent) => {
    if (draggedRef.current) {
      e.preventDefault()
      e.stopPropagation()
      draggedRef.current = false
    }
  }
  const onDoubleClick = (e: React.MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()
    if (target.current.scale > 1.001) {
      reset()
    } else {
      const r = (e.currentTarget as HTMLElement).getBoundingClientRect()
      setScale(DOUBLE_CLICK_SCALE, e.clientX - r.left - r.width / 2, e.clientY - r.top - r.height / 2)
    }
  }

  return (
    <div
      ref={wrapRef}
      className={`zoomable${zoomed ? ' is-zoomed' : ''}`}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      onClick={onClick}
      onDoubleClick={onDoubleClick}
    >
      <img
        ref={imgRef}
        src={src}
        alt={alt}
        className="lightbox-img zoomable-img"
        draggable={false}
        decoding="async"
      />
      {hud && <span className="zoom-hud" aria-hidden>{hud}</span>}
    </div>
  )
}
