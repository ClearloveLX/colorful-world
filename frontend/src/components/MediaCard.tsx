import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { MediaItem } from '../types'
import { likeMedia, dislikeMedia } from '../api'
import { coverUrl, formatDurationZh, formatFileSize, isAudioMedia, isVideoFile, mediaKindOf } from '../utils/format'
import { rafThrottle, tiltFromPointer } from '../utils/motion'
import { useEffectsEnabled } from '../utils/effects'
type Props = {
  item: MediaItem
  index: number
  onOpen: (index: number) => void
  onOpenSystem?: (path: string) => void
  onLocate?: (id: string) => void
  highlighted?: boolean
  onTagClick?: (id: string) => void
  onModelClick?: (id: string) => void
  selectable?: boolean
  selected?: boolean
  onSelectToggle?: (id: string) => void
}

/** 全局唯一：同时只允许一张卡片做悬停预览 */
let activePreview: HTMLVideoElement | null = null
const PREVIEW_DELAY = 420
const PREVIEW_MAX_MS = 12000

function MediaCard({ item, index, onOpen, onOpenSystem, onLocate, highlighted, onTagClick, onModelClick, selectable, selected, onSelectToggle }: Props) {
  const mediaKind = mediaKindOf(item.file_type, item.media_kind)
  const isVideo = mediaKind === 'video' || (mediaKind === 'unknown' && isVideoFile(item.file_type))
  const isAudio = isAudioMedia(item.file_type, item.media_kind)
  const hasPlayback = isVideo || isAudio
  /** 封面：优先库内缩略图；缺失时走 /api/thumb 按需生成（磁盘+浏览器双缓存），避免直接拉原图 */
  const cover = useMemo(() => coverUrl(item), [item])
  const cardRef = useRef<HTMLDivElement | null>(null)
  const [ripple, setRipple] = useState<{x:number;y:number;key:number}|null>(null)
  const [imgLoaded, setImgLoaded] = useState(false)
  const [inView, setInView] = useState(false)
  const [imgSrc, setImgSrc] = useState<string>(cover)
  const [triedFallback, setTriedFallback] = useState<boolean>(false)
  const [imgFailed, setImgFailed] = useState<boolean>(false)
  const [sizeOverride, setSizeOverride] = useState<number | null>(null)
  const clickTimerRef = useRef<number | null>(null)
  const [heat, setHeat] = useState<number>(Number(item.heat_value ?? 0))
  const [liking, setLiking] = useState<boolean>(false)
  const [disliking, setDisliking] = useState<boolean>(false)
  const mutationInFlightRef = useRef<boolean>(false)
  const lastClickRef = useRef<number>(0)
  const lastClickDownRef = useRef<number>(0)
  const [flyKey, setFlyKey] = useState<number | null>(null)
  const [flyDownKey, setFlyDownKey] = useState<number | null>(null)
  const [dispHeat, setDispHeat] = useState<number>(Number(item.heat_value ?? 0))
  const heatAnimRef = useRef<number | null>(null)
  const [heatBumpKey, setHeatBumpKey] = useState<number | null>(null)
  const busy = liking || disliking

  /** ── 3D 倾斜 / 光斑（仅鼠标设备；只在封面上生效，信息区保持静止）── */
  /** 特效总开关（命令栏可切换）+ pointerType 二次过滤触屏 */
  const effects = useEffectsEnabled()
  const motionOk = effects
  const coverRef = useRef<HTMLDivElement | null>(null)
  const previewTimerRef = useRef<number | null>(null)
  const previewStopRef = useRef<number | null>(null)
  const previewVideoRef = useRef<HTMLVideoElement | null>(null)
  const previewBrokenRef = useRef<boolean>(false)
  const [previewing, setPreviewing] = useState(false)

  /**
   * 封面在「未变换」坐标系下的矩形（用 offset* 推导，不受 transform 影响）。
   * 关键：外层 .card 永远不做 transform —— 命中区域恒定，既不会出现
   * 「指针→倾斜→矩形变化→倾斜」的正反馈抖动，也不会让按钮从光标下溜走；
   * 倾斜只作用在内层 .card-tilt 上，且只在封面区域内生效。
   */
  const coverZoneRef = useRef<{ left: number; top: number; width: number; height: number; sy: number } | null>(null)
  const measureCoverZone = useCallback(() => {
    const card = cardRef.current
    const cover = coverRef.current
    if (!card || !cover) return null
    const r = card.getBoundingClientRect()
    return {
      left: r.left + cover.offsetLeft,
      top: r.top + cover.offsetTop,
      width: cover.offsetWidth,
      height: cover.offsetHeight,
      sy: window.scrollY,
    }
  }, [])
  const getCoverZone = useCallback(() => {
    const cached = coverZoneRef.current
    if (cached && cached.sy === window.scrollY) return cached
    const next = measureCoverZone()
    coverZoneRef.current = next
    return next
  }, [measureCoverZone])
  // 封面高度会随图片加载/比例确定而变化，缓存作废重测
  useEffect(() => { coverZoneRef.current = null }, [imgLoaded])

  const tiltWrite = useMemo(() => rafThrottle((
    x: number,
    y: number,
    zone: { left: number; top: number; width: number; height: number },
  ) => {
    const el = cardRef.current
    if (!el) return
    const t = tiltFromPointer(x, y, zone)
    el.style.setProperty('--tilt-rx', `${t.rx}deg`)
    el.style.setProperty('--tilt-ry', `${t.ry}deg`)
    el.style.setProperty('--glare-x', `${t.mx}%`)
    el.style.setProperty('--glare-y', `${t.my}%`)
  }), [])
  const resetTilt = useCallback(() => {
    tiltWrite.cancel()
    const el = cardRef.current
    if (!el) return
    el.classList.remove('tilting')
    el.style.setProperty('--tilt-rx', '0deg')
    el.style.setProperty('--tilt-ry', '0deg')
    el.style.setProperty('--glare-x', '50%')
    el.style.setProperty('--glare-y', '50%')
  }, [tiltWrite])
  const entryTimerRef = useRef<number | null>(null)
  const entryPosRef = useRef<{ x: number; y: number }>({ x: 0, y: 0 })
  const cancelEntryTilt = useCallback(() => {
    if (entryTimerRef.current) { window.clearTimeout(entryTimerRef.current); entryTimerRef.current = null }
  }, [])
  const onCardPointerMove = useCallback((e: React.PointerEvent) => {
    if (!motionOk || selectable || e.pointerType !== 'mouse') return
    const el = cardRef.current
    const zone = getCoverZone()
    if (!el || !zone) return
    const inCover = e.clientX >= zone.left - 10 && e.clientX <= zone.left + zone.width + 10
      && e.clientY >= zone.top - 10 && e.clientY <= zone.top + zone.height + 28
    if (!inCover) {
      // 信息区（按钮 / 标签）：**冻结**当前角度与位移，而不是回正。
      // 特效保留（卡片仍是倾斜上浮的），但几何不再随指针变化 → 点击目标纹丝不动。
      tiltWrite.cancel()
      return
    }
    cancelEntryTilt()
    if (!el.classList.contains('tilting')) el.classList.add('tilting')
    tiltWrite(e.clientX, e.clientY, zone)
  }, [motionOk, selectable, getCoverZone, resetTilt, tiltWrite, cancelEntryTilt])
  /**
   * 直接从信息区（按钮/标签）进入卡片时，延迟 180ms 再给一个温和的入场角度并冻结：
   * - 快速进入即点击时还没倾斜 → 点击目标零位移；
   * - 停留浏览时才出现立体感，且只写一次、之后不再更新 → 按钮不会漂移。
   */
  const onCardPointerEnter = useCallback((e: React.PointerEvent) => {
    if (!motionOk || selectable || e.pointerType !== 'mouse') return
    entryPosRef.current = { x: e.clientX, y: e.clientY }
    cancelEntryTilt()
    entryTimerRef.current = window.setTimeout(() => {
      entryTimerRef.current = null
      const el = cardRef.current
      const zone = getCoverZone()
      if (!el || !zone || el.classList.contains('tilting')) return
      const { x, y } = entryPosRef.current
      const inCover = x >= zone.left - 10 && x <= zone.left + zone.width + 10
        && y >= zone.top - 10 && y <= zone.top + zone.height + 28
      if (inCover) return
      const card = el.getBoundingClientRect()
      const t = tiltFromPointer(x, y, card, 8)
      el.classList.add('tilting')
      el.style.setProperty('--tilt-rx', `${t.rx}deg`)
      el.style.setProperty('--tilt-ry', `${t.ry}deg`)
      el.style.setProperty('--glare-x', `${t.mx}%`)
      el.style.setProperty('--glare-y', `${t.my}%`)
    }, 180)
  }, [motionOk, selectable, getCoverZone, cancelEntryTilt, tiltWrite])

  const onCardPointerLeave = useCallback(() => {
    cancelEntryTilt()
    coverZoneRef.current = null
    resetTilt()
    if (previewTimerRef.current) { window.clearTimeout(previewTimerRef.current); previewTimerRef.current = null }
    setPreviewing(false)
  }, [resetTilt, cancelEntryTilt])
  useEffect(() => () => {
    tiltWrite.cancel()
    if (previewTimerRef.current) window.clearTimeout(previewTimerRef.current)
    if (previewStopRef.current) window.clearTimeout(previewStopRef.current)
    if (entryTimerRef.current) window.clearTimeout(entryTimerRef.current)
  }, [tiltWrite])

  /** ── 视频悬停预览：延迟起播、静音、全局互斥（只在封面上触发）── */
  const schedulePreview = useCallback(() => {
    if (!motionOk || !isVideo || selectable || previewBrokenRef.current) return
    if (!item.file_path) return
    if (previewTimerRef.current) window.clearTimeout(previewTimerRef.current)
    previewTimerRef.current = window.setTimeout(() => {
      previewTimerRef.current = null
      setPreviewing(true)
    }, PREVIEW_DELAY)
  }, [motionOk, isVideo, selectable, item.file_path])
  const onCoverPointerEnter = useCallback((e: React.PointerEvent) => {
    if (e.pointerType !== 'mouse') return
    schedulePreview()
  }, [schedulePreview])
  const onCoverPointerLeave = useCallback(() => {
    if (previewTimerRef.current) { window.clearTimeout(previewTimerRef.current); previewTimerRef.current = null }
    setPreviewing(false)
  }, [])

  useEffect(() => {
    if (!previewing) return
    const v = previewVideoRef.current
    if (!v) return
    if (activePreview && activePreview !== v) {
      try { activePreview.pause() } catch {}
    }
    activePreview = v
    v.play().catch(() => setPreviewing(false))
    if (previewStopRef.current) window.clearTimeout(previewStopRef.current)
    previewStopRef.current = window.setTimeout(() => setPreviewing(false), PREVIEW_MAX_MS)
    return () => {
      try { v.pause() } catch {}
      if (activePreview === v) activePreview = null
      if (previewStopRef.current) { window.clearTimeout(previewStopRef.current); previewStopRef.current = null }
    }
  }, [previewing])

  const aspect = useMemo(() => {
    const w = item.image_width || 0
    const h = item.image_height || 0
    if (w > 0 && h > 0) return `${w}/${h}`
    return undefined
  }, [item.image_width, item.image_height])
  const onClick = (e: React.MouseEvent) => {
    if (selectable) {
      e.preventDefault()
      e.stopPropagation()
      onSelectToggle && onSelectToggle(item.id)
      return
    }
    const zone = getCoverZone()
    if (!zone) { onOpen(index); return }
    const x = e.clientX - zone.left
    const y = e.clientY - zone.top
    const key = Date.now()
    setRipple({ x, y, key })
    setTimeout(() => setRipple(null), 600)
    if (clickTimerRef.current) { window.clearTimeout(clickTimerRef.current); clickTimerRef.current = null }
    clickTimerRef.current = window.setTimeout(() => {
      onOpen(index)
      clickTimerRef.current = null
    }, 260)
  }
  const onDoubleClick = (e: React.MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()
    if (clickTimerRef.current) { window.clearTimeout(clickTimerRef.current); clickTimerRef.current = null }
    onOpenSystem && onOpenSystem(item.file_path || '')
  }
  /** 标题（键盘可达）与封面共用的激活行为 */
  const activate = () => {
    if (selectable) {
      onSelectToggle && onSelectToggle(item.id)
      return
    }
    onOpen(index)
  }
  useEffect(() => {
    const el = cardRef.current
    if (!el) return
    const io = new IntersectionObserver((entries) => {
      entries.forEach(e => { if (e.isIntersecting) setInView(true) })
    }, { rootMargin: '80px' })
    io.observe(el)
    return () => {
      io.disconnect()
      if (clickTimerRef.current) {
        window.clearTimeout(clickTimerRef.current)
        clickTimerRef.current = null
      }
    }
  }, [])
  useEffect(() => {
    setSizeOverride(null)
    const bytes = item.file_size || 0
    if (bytes > 0) return
    const url = item.file_path
    if (!url) return
    try {
      ;(async () => {
        try {
          const r2 = await fetch(url, { method: 'GET', headers: { Range: 'bytes=0-0' } })
          const cr = r2.headers.get('content-range')
          if (cr) {
            const m = cr.match(/bytes\s+\d+-\d+\/(\d+)/i)
            if (m && m[1]) {
              const n = Number(m[1])
              if (isFinite(n) && n > 0) { setSizeOverride(n); return }
            }
          }
        } catch {}
        try {
          const r = await fetch(url, { method: 'HEAD' })
          const cl = r.headers.get('content-length')
          if (cl) {
            const n = Number(cl)
            if (isFinite(n) && n > 0) { setSizeOverride(n); return }
          }
        } catch {}
      })().catch(() => {})
    } catch {}
  }, [item.id, item.file_path, item.file_size])
  useEffect(() => {
    if (!mutationInFlightRef.current) {
      setHeat(Number(item.heat_value ?? 0))
    }
  }, [item.id, item.heat_value])
  const onLike = async (e: React.MouseEvent) => {
    e.stopPropagation()
    const now = Date.now()
    if (busy || (now - lastClickRef.current) < 420) return
    lastClickRef.current = now
    mutationInFlightRef.current = true
    setHeat(h => (Number.isFinite(h) ? h + 1 : 1))
    setFlyKey(now)
    setLiking(true)
    try {
      const res = await likeMedia(item.id)
      if (typeof res?.heat_value === 'number') setHeat(res.heat_value)
    } catch {
      // 保持乐观更新，不回滚
    } finally {
      setLiking(false)
      mutationInFlightRef.current = false
    }
  }
  const onDislike = async (e: React.MouseEvent) => {
    e.stopPropagation()
    const now = Date.now()
    if (busy || (now - lastClickDownRef.current) < 420) return
    lastClickDownRef.current = now
    mutationInFlightRef.current = true
    setHeat(h => (Number.isFinite(h) ? h - 1 : -1))
    setFlyDownKey(now)
    setDisliking(true)
    try {
      const res = await dislikeMedia(item.id)
      if (typeof res?.heat_value === 'number') setHeat(res.heat_value)
    } catch {
      // 保持乐观更新，不回滚
    } finally {
      setDisliking(false)
      mutationInFlightRef.current = false
    }
  }
  const fmtHeat = (n?: number | null): string => {
    const v = Number(n || 0)
    if (!isFinite(v)) return '0'
    if (v >= 1_000_000) return `${(v/1_000_000).toFixed(2)}M`
    if (v >= 10_000) return `${(v/1000).toFixed(1)}k`
    return String(v)
  }
  useEffect(() => {
    const from = dispHeat
    const to = heat
    const d = 280
    if (heatAnimRef.current) {
      try { cancelAnimationFrame(heatAnimRef.current) } catch {}
      heatAnimRef.current = null
    }
    const start = performance.now()
    const step = (ts: number) => {
      const p = Math.min((ts - start) / d, 1)
      const eased = p < 0 ? 0 : (p * (2 - p))
      const val = Math.round(from + (to - from) * eased)
      setDispHeat(val)
      if (p < 1) {
        heatAnimRef.current = requestAnimationFrame(step)
      } else {
        heatAnimRef.current = null
      }
    }
    setHeatBumpKey(Date.now())
    heatAnimRef.current = requestAnimationFrame(step)
    return () => {
      if (heatAnimRef.current) {
        try { cancelAnimationFrame(heatAnimRef.current) } catch {}
        heatAnimRef.current = null
      }
    }
  }, [heat])
  return (
    <div
      className={`card${selected ? ' card-selected' : ''}${highlighted ? ' highlight-pulse' : ''}`}
      ref={cardRef}
      data-media-id={item.id}
      onPointerMove={onCardPointerMove}
      onPointerEnter={onCardPointerEnter}
      onPointerLeave={onCardPointerLeave}
    >
      <div className="card-tilt">
      <div
        ref={coverRef}
        className={`card-cover${imgLoaded ? ' loaded' : ''}${previewing ? ' previewing' : ''}`}
        onClick={onClick}
        onDoubleClick={onDoubleClick}
        onPointerEnter={onCoverPointerEnter}
        onPointerLeave={onCoverPointerLeave}
        style={{ aspectRatio: aspect }}
      >
        {selectable && (
          <label className="card-select-toggle" onClick={(e) => { e.stopPropagation() }}>
            <input
              type="checkbox"
              checked={!!selected}
              onChange={() => onSelectToggle && onSelectToggle(item.id)}
              className="card-select-checkbox"
              aria-label={`选择 ${item.title}`}
            />
            <span className="muted">选择</span>
          </label>
        )}
        {onLocate && (
          <button
            className="card-locate-btn"
            onClick={(e) => { e.stopPropagation(); onLocate(item.id) }}
            title="定位到最新排序"
          >
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="3"/><line x1="12" y1="2" x2="12" y2="6"/><line x1="12" y1="18" x2="12" y2="22"/><line x1="2" y1="12" x2="6" y2="12"/><line x1="18" y1="12" x2="22" y2="12"/></svg>
            <span>定位</span>
          </button>
        )}
        {(!imgLoaded || imgFailed) && (
          <div className="img-placeholder" style={{ ['--ph-img' as string]: `url("${cover}")` }} />
        )}
        <img
          src={imgSrc}
          alt={item.title}
          loading={inView ? 'eager' : 'lazy'}
          decoding="async"
          className={imgLoaded && inView ? 'img-loaded img-fade' : 'img-loading'}
          style={{ height: aspect ? '100%' as const : 'auto' }}
          onLoad={() => { setImgFailed(false); setImgLoaded(true) }}
          onError={() => {
            if (!triedFallback && cover !== item.file_path) {
              setTriedFallback(true)
              setImgSrc(item.file_path)
            } else {
              setImgFailed(true)
            }
          }}
        />

        {previewing && (
          <video
            ref={previewVideoRef}
            className="card-preview-video"
            src={item.file_path}
            muted
            playsInline
            preload="metadata"
            onLoadedMetadata={e => {
              const v = e.currentTarget
              const d = v.duration
              if (isFinite(d) && d > 1) {
                try { v.currentTime = Math.min(d * 0.18, 12) } catch {}
              }
            }}
            onError={() => { previewBrokenRef.current = true; setPreviewing(false) }}
            onEnded={() => setPreviewing(false)}
          />
        )}

        {previewing && (
          <span className="card-preview-badge">
            <span className="dot" aria-hidden />
            预览中
          </span>
        )}

        {isAudio && !isVideo && (
          <span className="audio-eq" aria-hidden>
            <i /><i /><i /><i /><i />
          </span>
        )}

        {ripple && <span className="ripple" style={{ left: ripple.x, top: ripple.y, width: 120, height: 120 }} />}
        <span className="card-glare" aria-hidden />
        {isVideo && (
          <div className="video-corner">
            <span className="video-corner-icon">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                <path d="M9 6l10 6-10 6V6z" fill="currentColor" />
              </svg>
            </span>
          </div>
        )}
        {isAudio && !isVideo && (
          <div className="video-corner audio">
            <span className="video-corner-icon">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                <path d="M9 18V6l12-2v12" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                <circle cx="6" cy="18" r="3" fill="currentColor" />
                <circle cx="18" cy="16" r="3" fill="currentColor" />
              </svg>
            </span>
          </div>
        )}
        {hasPlayback && !previewing && (
          <div className="play-badge"><div className="dot">{isAudio && !isVideo ? '♫' : '▶'}</div></div>
        )}
        {hasPlayback && typeof item.duration_ms === 'number' && item.duration_ms > 0 && (
          <div className="duration">{formatDurationZh(item.duration_ms)}</div>
        )}
      </div>
      <div className="card-content">
        <div
          className="title"
          role="button"
          tabIndex={0}
          onClick={activate}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault()
              activate()
            }
          }}
          title="打开预览"
        >
          {item.title}
        </div>
        <div className="meta">
          {item.models.map(m => (
            <button
              key={m.id}
              className="card-tag model"
              onClick={(e) => { e.stopPropagation(); onModelClick && onModelClick(m.id) }}
              title={`按模特筛选：${m.name}`}
            >
              {m.name}
            </button>
          ))}
        </div>
        <div className="meta card-meta-row">
          {(() => {
            const size = formatFileSize(sizeOverride ?? item.file_size)
            const dur = hasPlayback ? formatDurationZh(item.duration_ms) : null
            const text = hasPlayback ? [size, dur].filter(Boolean).join(' · ') : size
            return text ? (<span className="card-tag">{text}</span>) : null
          })()}
        </div>
        <div className="meta card-actions-row">
          <span className="card-tag heat-pill" title={`好感度：${heat}`}>
            <span className="heat-icon" aria-hidden>
              <svg width="14" height="14" viewBox="0 0 24 24" fill="#ef4444" xmlns="http://www.w3.org/2000/svg">
                <path d="M12 21s-6.716-4.09-9.192-6.566C1.332 13.956 1 12.872 1 11.727 1 9.1 3.1 7 5.727 7c1.516 0 2.897.643 3.846 1.669L12 11.136l2.427-2.467C15.376 7.643 16.757 7 18.273 7 20.9 7 23 9.1 23 11.727c0 1.145-.332 2.229-1.808 2.707C18.716 16.91 12 21 12 21z"/>
              </svg>
            </span>
            <span
              className={`heat-count${heatBumpKey ? ' bump' : ''}`}
              key={heatBumpKey || undefined}
              onAnimationEnd={() => setHeatBumpKey(null)}
            >
              {fmtHeat(dispHeat)}
            </span>
          </span>
          <button
            className={`pill pill-dark clickable like-btn${liking ? ' disabled' : ''}`}
            onClick={onLike}
            title="好感度+1"
            aria-label="点赞"
            disabled={busy}
          >
            <span style={{ display:'inline-flex', alignItems:'center', justifyContent:'center', width:18, height:18 }}>👍</span>
          </button>
          {flyKey && (
            <span className="fly-group" onAnimationEnd={() => setFlyKey(null)}>
              <span key={`fp0-${flyKey}`} className="like-particle p0" />
              <span key={`fp1-${flyKey}`} className="like-particle p1" />
              <span key={`fp2-${flyKey}`} className="like-particle p2" />
              <span key={`fp3-${flyKey}`} className="like-particle p3" />
              <span key={`fp4-${flyKey}`} className="like-particle p4" />
              <span key={`fp5-${flyKey}`} className="like-particle p5" />
              <span key={`fp6-${flyKey}`} className="like-particle p6" />
            </span>
          )}
          <button
            className={`pill pill-dark clickable dislike-btn${disliking ? ' disabled' : ''}`}
            onClick={onDislike}
            title="好感度-1"
            aria-label="点踩"
            disabled={busy}
          >
            <span style={{ display:'inline-flex', alignItems:'center', justifyContent:'center', width:18, height:18 }}>👎</span>
          </button>
          {flyDownKey && (
            <span key={`d-${flyDownKey}`} className="dislike-fly" onAnimationEnd={() => setFlyDownKey(null)}>-1</span>
          )}
        </div>
        {item.tags.length > 0 && (
          <div className="meta card-meta-row">
            {item.tags.map(t => (
              <button
                key={t.id}
                className="card-tag"
                onClick={(e) => { e.stopPropagation(); onTagClick && onTagClick(t.id) }}
                title={`按标签筛选：${t.name}`}
              >
                {t.name}
              </button>
            ))}
          </div>
        )}
      </div>
      </div>
    </div>
  )
}

export default memo(MediaCard)
