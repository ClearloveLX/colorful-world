import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useMagnetic } from '../hooks/useMagnetic'

type Props = {
  open: boolean
  onClose: () => void
  onPrev?: () => void
  onNext?: () => void
  canPrev?: boolean
  canNext?: boolean
  children: React.ReactNode
  footer?: React.ReactNode
  leftAside?: React.ReactNode
  rightAside?: React.ReactNode
  flipKey?: string | number | null
  /** 当前媒体的封面地址，用作灯箱的模糊背景 */
  ambientSrc?: string
  /** 底部胶片条 */
  filmstrip?: React.ReactNode
  /** 序号显示：当前 / 总数 */
  position?: { index: number; total: number } | null
}

export default function Lightbox({ open, onClose, onPrev, onNext, canPrev = true, canNext = true, children, footer, leftAside, rightAside, flipKey, ambientSrc, filmstrip, position }: Props) {
  const [closing, setClosing] = useState(false)
  const [flipDir, setFlipDir] = useState<'in' | 'out' | null>(null)
  const [ambientLayers, setAmbientLayers] = useState<Array<{ src: string; key: number }>>([])
  const [hintsVisible, setHintsVisible] = useState(true)
  const prevFlipKey = useRef(flipKey)
  const closeBtnRef = useRef<HTMLButtonElement | null>(null)
  const lastFocusedRef = useRef<HTMLElement | null>(null)
  const closeTimerRef = useRef<number | null>(null)
  const flipTimerRef = useRef<number | null>(null)
  const hintsTimerRef = useRef<number | null>(null)
  const magnetClose = useMagnetic<HTMLButtonElement>(0.16, 54)
  const magnetPrev = useMagnetic<HTMLButtonElement>(0.16, 54)
  const magnetNext = useMagnetic<HTMLButtonElement>(0.16, 54)

  // 重新打开时清除上一次的关闭动画状态，避免以 closing 类渲染成不可见
  useEffect(() => {
    if (open) setClosing(false)
  }, [open])

  useEffect(() => {
    if (flipKey !== undefined && flipKey !== null && prevFlipKey.current !== undefined && prevFlipKey.current !== null && flipKey !== prevFlipKey.current) {
      setFlipDir('out')
      if (flipTimerRef.current) window.clearTimeout(flipTimerRef.current)
      flipTimerRef.current = window.setTimeout(() => {
        flipTimerRef.current = null
        setFlipDir('in')
      }, 250)
    }
    prevFlipKey.current = flipKey
  }, [flipKey])

  // 背景模糊层交叉淡入：只保留「上一张 + 当前」两层
  useEffect(() => {
    if (!open || !ambientSrc) return
    setAmbientLayers(prev => {
      if (prev.length && prev[prev.length - 1].src === ambientSrc) return prev
      return [...prev.slice(-1), { src: ambientSrc, key: Date.now() }]
    })
  }, [ambientSrc, open])
  useEffect(() => {
    if (!open) setAmbientLayers([])
  }, [open])

  useEffect(() => () => {
    if (closeTimerRef.current) window.clearTimeout(closeTimerRef.current)
    if (flipTimerRef.current) window.clearTimeout(flipTimerRef.current)
    if (hintsTimerRef.current) window.clearTimeout(hintsTimerRef.current)
  }, [])

  const handleClose = useCallback(() => {
    setClosing(true)
    if (closeTimerRef.current) window.clearTimeout(closeTimerRef.current)
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null
      setClosing(false)
      onClose()
    }, 310)
  }, [onClose])

  const hintsVisibleRef = useRef(true)
  const hintsTickRef = useRef(0)
  const pokeHints = useCallback(() => {
    // 鼠标每帧都在动：限制刷新频率，且只在「隐藏→显示」时触发一次渲染
    const now = performance.now()
    if (now - hintsTickRef.current < 400) return
    hintsTickRef.current = now
    if (!hintsVisibleRef.current) {
      hintsVisibleRef.current = true
      setHintsVisible(true)
    }
    if (hintsTimerRef.current) window.clearTimeout(hintsTimerRef.current)
    hintsTimerRef.current = window.setTimeout(() => {
      hintsVisibleRef.current = false
      setHintsVisible(false)
    }, 3200)
  }, [])
  useEffect(() => {
    if (!open) return
    pokeHints()
    return () => {
      if (hintsTimerRef.current) window.clearTimeout(hintsTimerRef.current)
    }
  }, [open, pokeHints])

  // 打开时把焦点移入弹窗，关闭时归还给触发元素
  useEffect(() => {
    if (!open) return
    lastFocusedRef.current = document.activeElement as HTMLElement | null
    const raf = requestAnimationFrame(() => closeBtnRef.current?.focus())
    return () => {
      cancelAnimationFrame(raf)
      lastFocusedRef.current?.focus?.()
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = prev
    }
  }, [open])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') handleClose()
      else if (e.key === 'ArrowLeft' && onPrev) onPrev()
      else if (e.key === 'ArrowRight' && onNext) onNext()
    }
    if (open) document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open, onClose, onPrev, onNext])

  if (!open) return null
  return createPortal(
    <div
      className={`lightbox-backdrop${closing ? ' closing' : ''}`}
      onClick={handleClose}
      onMouseMove={pokeHints}
      role="dialog"
      aria-modal="true"
      aria-label="媒体预览"
    >
      <div className="lightbox-ambient" aria-hidden>
        {ambientLayers.map((layer, i) => (
          <div
            key={layer.key}
            className={`lightbox-ambient-layer${i === ambientLayers.length - 1 ? ' is-active' : ''}`}
            style={{ backgroundImage: `url("${layer.src}")` }}
          />
        ))}
        <div className="lightbox-ambient-veil" />
      </div>

      {position && position.total > 1 && (
        <div className="lightbox-counter" aria-hidden>
          <span className="lightbox-counter-current">{position.index + 1}</span>
          <span className="lightbox-counter-sep">/</span>
          <span className="lightbox-counter-total">{position.total}</span>
        </div>
      )}

      <button
        ref={el => { closeBtnRef.current = el; magnetClose.current = el }}
        className={`lightbox-close`}
        onClick={e => { e.stopPropagation(); handleClose() }}
        aria-label="关闭预览"
        title="关闭 (Esc)"
      >
        ×
      </button>
      <button
        ref={el => { magnetPrev.current = el }}
        className={`lightbox-nav prev${canPrev ? '' : ' disabled'}`}
        onClick={e => { e.stopPropagation(); if (canPrev && onPrev) onPrev() }}
        aria-label="上一项"
        aria-disabled={!canPrev}
      >◀</button>
      <div className="lightbox-body anim-in" onClick={e => { if (e.target === e.currentTarget) handleClose(); e.stopPropagation() }}>
        {leftAside}
        <div className={`lightbox-media${flipDir === 'in' ? ' flip-in' : ''}${flipDir === 'out' ? ' flip-out' : ''}`}>{children}</div>
        {rightAside}
        {footer}
      </div>
      {filmstrip}
      <div className={`lightbox-hints${hintsVisible ? ' show' : ''}`} aria-hidden>
        <span><kbd>←</kbd><kbd>→</kbd> 切换</span>
        <span><kbd>滚轮</kbd> 缩放</span>
        <span><kbd>双击</kbd> 放大</span>
        <span><kbd>Esc</kbd> 关闭</span>
      </div>
      <button
        ref={el => { magnetNext.current = el }}
        className={`lightbox-nav next${canNext ? '' : ' disabled'}`}
        onClick={e => { e.stopPropagation(); if (canNext && onNext) onNext() }}
        aria-label="下一项"
        aria-disabled={!canNext}
      >▶</button>
    </div>,
    document.body
  )
}
