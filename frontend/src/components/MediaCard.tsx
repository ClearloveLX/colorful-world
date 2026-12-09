import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { MediaItem } from '../types'
import { likeMedia, dislikeMedia } from '../api'
import { coverUrl, formatDurationZh, formatFileSize, isAudioMedia, isVideoFile, mediaKindOf } from '../utils/format'
import {
  rafThrottle, tiltFromPointer, coverPhase, previewWorthStarting, cardGeometrySignature,
  coverStatus, setCoverStatus,
} from '../utils/motion'
import { useEffectsEnabled } from '../utils/effects'
import { closestInteractiveTarget } from '../utils/interactiveTarget'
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
  /**
   * 这次按下是否起手于卡片内的控件（点赞/倒赞/定位/勾选/标签…）。
   * 指针在按下过程中飘出控件时，浏览器会把 click 派发到 mousedown / mouseup 两个目标的
   * **共同祖先**——按钮自己的 onClick 收不到，封面却收到了"点击" → 多选模式下误勾选、普通模式下误开灯箱。
   * 记下起手位置，就能把这种被重定向的点击按"手势已取消"处理。
   * 每次卡片内的按下都会重新赋值，因此不会残留到下一次点击。
   */
  const pressFromControlRef = useRef<boolean>(false)
  /**
   * 卡片内所有按下的统一登记口（capture 阶段，早于任何控件自己的处理）。
   *
   * 为什么必须在这里做两件事：
   * 1) `.card:active` 会把整卡缩到 0.986（`.card:active .card-tilt`）。卡片越高，按钮被抬走越多
   *    ——874px 高的卡片上点赞按钮会移动 13px，比按钮半高(13.5px)还大。于是"按下→松手"这
   *    100ms 里按钮从指针下溜走，mouseup 落到 .card-content，click 被派发到没有处理函数的祖先上：
   *    **点赞/倒赞看起来点了没反应**（实测：按住 200ms 的干净点击一个请求都不发）。
   *    按下控件时给卡片打上 `control-press`，CSS 里据此跳过这条收缩。
   * 2) `setPointerCapture` 把指针绑到被按下的控件上：之后无论指针飘到哪，mouseup/click 都回到
   *    这个控件，点击不会再"丢"给祖先。
   */
  const onCardPointerDownCapture = (e: React.PointerEvent) => {
    const control = closestInteractiveTarget(e.target)
    pressFromControlRef.current = control !== null
    cardRef.current?.classList.toggle('control-press', control !== null)
    if (control instanceof HTMLElement) {
      try { control.setPointerCapture(e.pointerId) } catch {}
    }
  }
  const [ripple, setRipple] = useState<{x:number;y:number;key:number}|null>(null)
  const [inView, setInView] = useState(false)
  /**
   * 封面地址：任何一张卡片换图都必须从库内封面重新开始。
   * （virtual list 里 DOM 可能被复用，state 初始化只跑一次，所以这里要显式对齐）
   */
  const [imgSrc, setImgSrc] = useState<string>(() => cover || item.file_path || '')
  const [triedFallback, setTriedFallback] = useState<boolean>(false)
  const [imgFailed, setImgFailed] = useState<boolean>(false)
  const useFallback = imgFailed && !triedFallback && !!cover && cover !== item.file_path
  /** 已经加载完成 / 本次会话早已加载过 → 直接呈现，不再淡入 */
  const cached = imgFailed ? false : coverStatus(imgSrc) === 'ok'
  const [landed, setLanded] = useState<boolean>(cached)
  const phase = coverPhase(inView, landed, cached, imgFailed && !useFallback)
  /**
   * 占位模糊层必须**留在 DOM 里淡出**，直到淡出结束才允许卸载。
   * 直接跟着 phase 卸载会砍掉 transition：占位层瞬间消失、图片还在 opacity:0，
   * 中间那一帧露出深色底 —— 就是"突然闪一下"。所以用 landedOnce 闩住，
   * 等 transitionend（或兜底定时器）再摘。
   */
  const [landedOnce, setLandedOnce] = useState<boolean>(cached)
  const [placeholderDone, setPlaceholderDone] = useState<boolean>(cached)
  const showPlaceholder = phase !== 'pending' && !placeholderDone
  const [sizeOverride, setSizeOverride] = useState<number | null>(null)
  const placeholderRef = useRef<HTMLDivElement | null>(null)
  /** 模糊层淡出结束（或兜底 700ms 到点）后再真正卸载 */
  useEffect(() => {
    if (!landedOnce || placeholderDone) return
    const node = placeholderRef.current
    const finish = () => setPlaceholderDone(true)
    const onEnd = (e: TransitionEvent) => { if (e.propertyName === 'opacity') finish() }
    node?.addEventListener('transitionend', onEnd)
    const fallback = window.setTimeout(finish, 700)
    return () => {
      node?.removeEventListener('transitionend', onEnd)
      window.clearTimeout(fallback)
    }
  }, [landedOnce, placeholderDone])
  const clickTimerRef = useRef<number | null>(null)
  const [heat, setHeat] = useState<number>(Number(item.heat_value ?? 0))
  const mutationInFlightRef = useRef<boolean>(false)
  /**
   * 待提交的净点击量（+1 点赞 / -1 倒赞），逐个提交。
   * 旧实现用 `busy`(=请求在飞) + 420ms 节流把点击**静默丢掉**：实测连点两次(间隔 120ms)只发 1 个请求、
   * 点 3 次也只加 1 —— 用户看到的就是"点了没反应"。现在每次点击都入队、必然落库。
   */
  const heatQueueRef = useRef<number>(0)
  const heatFlushingRef = useRef<boolean>(false)
  const [flyKey, setFlyKey] = useState<number | null>(null)
  const [flyDownKey, setFlyDownKey] = useState<number | null>(null)
  /** 热度展示值 —— 首帧由 React 渲染，之后由动画循环直接写 DOM 文本 */
  const dispHeatRef = useRef<number>(Number(item.heat_value ?? 0))
  const heatAnimRef = useRef<number | null>(null)
  const heatCountRef = useRef<HTMLSpanElement | null>(null)
  const heatCountTextRef = useRef<string>('')
  /** 命令式回调 ref：元素重新挂载时不会被旧引用清空（配合 key 切换用） */
  const setHeatCountEl = useCallback((el: HTMLSpanElement | null) => { heatCountRef.current = el }, [])
  const [isBump, setIsBump] = useState(false)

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
  /** 最近一次指针位置（封面/卡片级都记录），用于判断"路过"还是"停留" */
  const lastPointerRef = useRef<{ x: number; y: number }>({ x: 0, y: 0 })

  /**
   * 封面在「未变换」坐标系下的矩形（用 offset* 推导，不受 transform 影响）。
   * 关键：外层 .card 永远不做 transform —— 命中区域恒定，既不会出现
   * 「指针→倾斜→矩形变化→倾斜」的正反馈抖动，也不会让按钮从光标下溜走；
   * 倾斜只作用在内层 .card-tilt 上，且只在封面区域内生效。
   */
  const coverZoneRef = useRef<{ left: number; top: number; width: number; height: number; sy: number } | null>(null)
  const geometrySigRef = useRef<string>('')
  const measureCoverZone = useCallback(() => {
    const card = cardRef.current
    const cover = coverRef.current
    if (!card || !cover) return null
    const r = card.getBoundingClientRect()
    const sig = cardGeometrySignature(r.width, r.height, cover.offsetHeight)
    geometrySigRef.current = sig
    return {
      left: r.left + cover.offsetLeft,
      top: r.top + cover.offsetTop,
      width: cover.offsetWidth,
      height: cover.offsetHeight,
      sy: window.scrollY,
    }
  }, [])
  const getCoverZone = useCallback(() => {
    const card = cardRef.current
    const cover = coverRef.current
    if (!card || !cover) return null
    const cached = coverZoneRef.current
    /**
     * 缓存命中条件：滚动位置未变 **且卡片几何未变**。
     * 几何指纹来自 offsetWidth/offsetHeight —— 纯读值，不触发布局；
     * 只有真正变化时（图片落地、列宽调整、resize）才走一次 getBoundingClientRect。
     */
    if (cached && cached.sy === window.scrollY
      && geometrySigRef.current === cardGeometrySignature(card.offsetWidth, card.offsetHeight, cover.offsetHeight)) {
      return cached
    }
    const next = measureCoverZone()
    coverZoneRef.current = next
    return next
  }, [measureCoverZone])
  // 封面高度会随图片加载/比例确定而变化 → 缓存作废重测
  useEffect(() => {
    coverZoneRef.current = null
    geometrySigRef.current = ''
  }, [phase])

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
    if (e.pointerType !== 'mouse') return
    lastPointerRef.current = { x: e.clientX, y: e.clientY }
    if (!motionOk || selectable) return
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

  /** ── 视频悬停预览：延迟起播、静音、全局互斥、指针停留才起播（只在封面上触发）── */
  const previewEnterRef = useRef<{ x: number; y: number } | null>(null)
  const schedulePreview = useCallback(() => {
    if (!motionOk || !isVideo || selectable || previewBrokenRef.current) return
    if (!item.file_path) return
    if (previewTimerRef.current) window.clearTimeout(previewTimerRef.current)
    previewTimerRef.current = window.setTimeout(() => {
      previewTimerRef.current = null
      // 延迟到点时若指针已经横向掠过，就放弃解码：横扫一行卡片不该起播一排视频
      const from = previewEnterRef.current
      if (from && !previewWorthStarting(from.x, from.y, lastPointerRef.current.x, lastPointerRef.current.y)) return
      setPreviewing(true)
    }, PREVIEW_DELAY)
  }, [motionOk, isVideo, selectable, item.file_path])
  const onCoverPointerEnter = useCallback((e: React.PointerEvent) => {
    if (e.pointerType !== 'mouse') return
    previewEnterRef.current = { x: e.clientX, y: e.clientY }
    lastPointerRef.current = { x: e.clientX, y: e.clientY }
    schedulePreview()
  }, [schedulePreview])
  const onCoverPointerLeave = useCallback(() => {
    previewEnterRef.current = null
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
    // 被重定向到封面的点击（按下起手于按钮/勾选框）不当作封面点击，直接吞掉
    if (pressFromControlRef.current) {
      pressFromControlRef.current = false
      e.preventDefault()
      e.stopPropagation()
      return
    }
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
    const next = cover || item.file_path || ''
    setImgSrc(prev => (prev === next ? prev : next))
    setTriedFallback(false)
    setImgFailed(false)
    const known = coverStatus(next) === 'ok'
    setLanded(known)
    setLandedOnce(known)
    setPlaceholderDone(known)
  }, [item.id, cover, item.file_path])
  useEffect(() => {
    setSizeOverride(null)
    // 预览视频会自行加载元数据，但封面兜底地址（原文件）也可能很大 → 不再额外打 Range/HEAD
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
      const next = Number(item.heat_value ?? 0)
      dispHeatRef.current = next
      heatCountTextRef.current = ''
      setHeat(next)
    }
  }, [item.id, item.heat_value])
  /**
   * 串行提交热度队列：一次只发一个请求，保证响应顺序 = 点击顺序，
   * 最后一个响应就是服务端真值（并发发送时响应可能乱序，显示值会跳）。
   * 失败不再补发剩余队列，但保留乐观值（与旧行为一致，不回滚）。
   */
  const submitHeatQueue = useCallback(async () => {
    if (heatFlushingRef.current) return
    heatFlushingRef.current = true
    mutationInFlightRef.current = true
    try {
      while (heatQueueRef.current !== 0) {
        const dir = heatQueueRef.current > 0 ? 1 : -1
        heatQueueRef.current -= dir
        const res = dir > 0 ? await likeMedia(item.id) : await dislikeMedia(item.id)
        if (typeof res?.heat_value === 'number') setHeat(res.heat_value)
      }
    } catch {
      heatQueueRef.current = 0
    } finally {
      heatFlushingRef.current = false
      mutationInFlightRef.current = false
    }
  }, [item.id])
  const onLike = (e: React.MouseEvent) => {
    e.stopPropagation()
    setHeat(h => (Number.isFinite(h) ? h + 1 : 1))
    setFlyKey(k => (k ?? 0) + 1) // 自增而非 Date.now()：连点落在同一毫秒也要重放一次飞心动画
    heatQueueRef.current += 1
    void submitHeatQueue()
  }
  const onDislike = (e: React.MouseEvent) => {
    e.stopPropagation()
    setHeat(h => (Number.isFinite(h) ? h - 1 : -1))
    setFlyDownKey(k => (k ?? 0) + 1)
    heatQueueRef.current -= 1
    void submitHeatQueue()
  }
  const fmtHeat = (n?: number | null): string => {
    const v = Number(n || 0)
    if (!isFinite(v)) return '0'
    if (v >= 1_000_000) return `${(v/1_000_000).toFixed(2)}M`
    if (v >= 10_000) return `${(v/1000).toFixed(1)}k`
    return String(v)
  }
  /**
   * 热度数字的滚动：**直接写 DOM 文本**，不再每帧 setState。
   * 旧实现 280ms 里以 60fps 触发 17 次整卡重渲染 —— 每次都要重算整棵子树、
   * 重新 diff 全部标签/按钮，正是"鼠标在卡片间切换时特别卡"的一大来源。
   * 中奖值用 ref 做插值起点，动画进行到一半再次点赞也不会跳变。
   */
  useEffect(() => {
    const from = dispHeatRef.current
    const to = heat
    const d = 300
    if (heatAnimRef.current !== null) {
      try { cancelAnimationFrame(heatAnimRef.current) } catch {}
      heatAnimRef.current = null
    }
    const write = (v: number) => {
      dispHeatRef.current = v
      const node = heatCountRef.current
      const text = fmtHeat(v)
      if (node && heatCountTextRef.current !== text) {
        heatCountTextRef.current = text
        node.textContent = text
      }
    }
    setIsBump(true)
    if (from === to) { write(to); return }
    const start = performance.now()
    const step = (ts: number) => {
      const p = Math.min((ts - start) / d, 1)
      const val = Math.round(from + (to - from) * (p * (2 - p)))
      write(val)
      heatAnimRef.current = p < 1 ? requestAnimationFrame(step) : null
    }
    heatAnimRef.current = requestAnimationFrame(step)
    return () => {
      if (heatAnimRef.current !== null) {
        try { cancelAnimationFrame(heatAnimRef.current) } catch {}
        heatAnimRef.current = null
      }
    }
  }, [heat])
  // 泡泡动画结束后再摘掉 class（同一个元素，不重挂载）
  useEffect(() => {
    if (!isBump) return
    const t = window.setTimeout(() => setIsBump(false), 440)
    return () => window.clearTimeout(t)
  }, [isBump])
  return (
    <div
      className={`card${selected ? ' card-selected' : ''}${highlighted ? ' highlight-pulse' : ''}`}
      ref={cardRef}
      data-media-id={item.id}
      onPointerDownCapture={onCardPointerDownCapture}
      onPointerMove={onCardPointerMove}
      onPointerEnter={onCardPointerEnter}
      onPointerLeave={onCardPointerLeave}
    >
      <div className="card-tilt">
      <div
        ref={coverRef}
        className={`card-cover${phase === 'landed' ? ' is-ready' : ''}${previewing ? ' previewing' : ''}`}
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
            // 按下即定位：按钮很小（约 64×26），指针稍一飘动，click 就会被派发到共同祖先 .card-cover，
            // 按钮的 onClick 根本收不到——定位没反应，却变成"点了封面"。所以动作放在 pointerdown 上。
            onPointerDown={(e) => { if (e.button === 0) onLocate(item.id) }}
            // 键盘（Enter/Space）激活时 detail 为 0，走 click；鼠标点击已在 pointerdown 处理过，不重复触发
            onClick={(e) => { e.stopPropagation(); if (e.detail === 0) onLocate(item.id) }}
            onDoubleClick={(e) => e.stopPropagation()}
            title="定位到最新排序"
          >
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="3"/><line x1="12" y1="2" x2="12" y2="6"/><line x1="12" y1="18" x2="12" y2="22"/><line x1="2" y1="12" x2="6" y2="12"/><line x1="18" y1="12" x2="22" y2="12"/></svg>
            <span>定位</span>
          </button>
        )}
        {showPlaceholder && (
          <div
            ref={placeholderRef}
            className="img-placeholder"
            style={{ ['--ph-img' as string]: `url("${imgSrc}")` }}
          />
        )}
        <img
          key={imgSrc}
          src={imgSrc}
          alt={item.title}
          loading={inView ? 'eager' : 'lazy'}
          decoding="async"
          className={phase === 'landed' ? (landed ? 'img-shown img-fade' : 'img-shown') : 'img-wait'}
          style={{ height: aspect ? '100%' as const : 'auto' }}
          onLoad={() => {
            setCoverStatus(imgSrc, 'ok')
            setImgFailed(false)
            setLanded(true)
            setLandedOnce(true)
          }}
          onError={() => {
            setCoverStatus(imgSrc, 'fail')
            if (useFallback) {
              setTriedFallback(true)
              setImgSrc(item.file_path || '')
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
              ref={setHeatCountEl}
              className={`heat-count${isBump ? ' bump' : ''}`}
              onAnimationEnd={() => setIsBump(false)}
            >
              {fmtHeat(dispHeatRef.current)}
            </span>
          </span>
          <button
            className="pill pill-dark clickable like-btn"
            onClick={onLike}
            title="好感度+1"
            aria-label="点赞"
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
            className="pill pill-dark clickable dislike-btn"
            onClick={onDislike}
            title="好感度-1"
            aria-label="点踩"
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
