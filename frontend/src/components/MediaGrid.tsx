import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { fetchMedia, fetchFilePosition, bulkAddTags, bulkRemoveTags, bulkUpdateHeat, bulkBlacklist, bulkSetMediaKind, bulkChangeModel, fetchTags, openInSystem } from '../api'
import type { MediaItem, MediaKind, Model } from '../types'
import MediaCard from './MediaCard'
import Lightbox from './Lightbox'
import LightboxFilmstrip from './LightboxFilmstrip'
import ZoomableImage from './ZoomableImage'
import VideoPlayer from './VideoPlayer'
import AudioPlayer from './AudioPlayer'
import TagPicker from './TagPicker'
import TypePicker from './TypePicker'
import ModelPicker from './ModelPicker'
import BulkBar from './BulkBar'
import { scrollWindowToTop } from '../utils/scrollToTop'
import { isInteractiveTarget } from '../utils/interactiveTarget'
import { MEDIA_KIND_LABELS, coverUrl, formatDurationZh, formatFileSize, isVideoFile, mediaKindOf, stripMediaExtension } from '../utils/format'

type Props = {
  modelIds: string[]
  tagIds: string[]
  excludeTagIds: string[]
  strict: boolean
  minHeat?: number
  maxHeat?: number
  /** 时长范围（毫秒，对应 files.duration_ms）；不传 = 该端不限 */
  minDurationMs?: number
  maxDurationMs?: number
  /** 文件大小范围（字节，对应 files.file_size）；不传 = 该端不限 */
  minSizeBytes?: number
  maxSizeBytes?: number
  order: 'random' | 'duration' | 'duration_asc' | 'recent' | 'recent_asc' | 'heat' | 'heat_asc'
  randomMode: 'random' | 'true_random'
  trueRandomCacheEnabled: boolean
  seed: number
  /** 已防抖的搜索词（防抖在 App 的 useDebouncedSearch 里做，保证"打字期间零请求"） */
  searchTerm?: string
  mediaKind: MediaKind | 'all'
  cardWidthTarget?: number
  locateRequest?: { fileId: string } | null
  onLocateRequest?: (fileId: string) => void
  onLocateRequestClear?: () => void
  onTagClick?: (id: string) => void
  onModelClick?: (id: string) => void
  /** 把已加载数量 / 是否还有更多上报给顶部命令栏 */
  onStatsChange?: (stats: { loaded: number; hasMore: boolean; loading: boolean }) => void
}

const MASONRY_GAP = 18
const CARD_META_BLOCK = 88

/** 估算单张卡片在瀑布流中的占位高度（列布局与裁剪补偿共用同一套算法） */
const getEstimatedCardHeight = (item: MediaItem, colWidth: number): number => {
  const iw = Number(item.image_width || item.video_width || 0)
  const ih = Number(item.image_height || item.video_height || 0)
  const ratio = iw > 0 && ih > 0 ? ih / iw : 3 / 4
  return colWidth * ratio + CARD_META_BLOCK + MASONRY_GAP
}

export default function MediaGrid({ modelIds, tagIds, excludeTagIds, strict, minHeat, maxHeat, minDurationMs, maxDurationMs, minSizeBytes, maxSizeBytes, order, randomMode, trueRandomCacheEnabled, seed, searchTerm = '', mediaKind, cardWidthTarget = 300, locateRequest, onLocateRequest, onLocateRequestClear, onTagClick, onModelClick, onStatsChange }: Props) {
  const PAGE_SIZE = 60
  const [items, setItems] = useState<MediaItem[]>([])
  const [page, setPage] = useState(1)
  const [hasMore, setHasMore] = useState(true)
  const [loading, setLoading] = useState(false)
  const loadingRef = useRef(loading)
  loadingRef.current = loading
  const hasMoreRef = useRef(hasMore)
  hasMoreRef.current = hasMore
  const [vMeta, setVMeta] = useState<{ w: number; h: number; d: number | null } | null>(null)
  const [vSize, setVSize] = useState<number | null>(null)
  const sentinel = useRef<HTMLDivElement | null>(null)
  const fetchedKeysRef = useRef<Set<string>>(new Set())
  /** keyset 游标：当前列表最后一项的排序键，向前翻页时传给后端（避免 OFFSET 跳页漏数据） */
  const cursorRef = useRef<string | null>(null)
  const [reloadHint, setReloadHint] = useState(false)
  const initialLoadedRef = useRef<boolean>(false)
  /** 骨架屏状态：flow=占位（无数据时占满瀑布流）→ overlay=数据到达后叠在卡片上淡出 → hidden=已淡出 */
  const [skeletonMode, setSkeletonMode] = useState<'flow' | 'overlay' | 'hidden'>('flow')
  const skeletonTimerRef = useRef<number | null>(null)
  /** 顶部品牌蓝进度线：active=加载中（流动扫描）→ done=完成收满后淡出 */
  const [loadBar, setLoadBar] = useState<'idle' | 'active' | 'done'>('idle')
  const loadBarTimerRef = useRef<number | null>(null)
  const prevLoadingRef = useRef(false)
  useEffect(() => {
    if (loading && !prevLoadingRef.current) {
      if (loadBarTimerRef.current) {
        window.clearTimeout(loadBarTimerRef.current)
        loadBarTimerRef.current = null
      }
      setLoadBar('active')
    } else if (!loading && prevLoadingRef.current) {
      setLoadBar('done')
      if (loadBarTimerRef.current) window.clearTimeout(loadBarTimerRef.current)
      loadBarTimerRef.current = window.setTimeout(() => {
        setLoadBar('idle')
        loadBarTimerRef.current = null
      }, 650)
    }
    prevLoadingRef.current = loading
  }, [loading])
  const hideSkeleton = useCallback(() => {
    if (skeletonTimerRef.current) {
      window.clearTimeout(skeletonTimerRef.current)
      skeletonTimerRef.current = null
    }
    setSkeletonMode('hidden')
  }, [])
  const fadeSkeletonOut = useCallback(() => {
    if (skeletonTimerRef.current) {
      window.clearTimeout(skeletonTimerRef.current)
    }
    // 仅在骨架屏仍可见时切换到 overlay 淡出；已隐藏（如普通翻页追加）则不打扰
    setSkeletonMode(prev => (prev === 'hidden' ? prev : 'overlay'))
    skeletonTimerRef.current = window.setTimeout(() => {
      setSkeletonMode('hidden')
      skeletonTimerRef.current = null
    }, 700)
  }, [])
  const [selectedIndex, setSelectedIndex] = useState<number | null>(null)
  const gridRef = useRef<HTMLDivElement | null>(null)
  const [colCount, setColCount] = useState<number>(4)
  const [colWidth, setColWidth] = useState<number>(cardWidthTarget)
  const filterKeyRef = useRef<string>('')
  const prefetchedRef = useRef<Set<string>>(new Set())
  /** 窗口裁剪：最多保留的卡片数（10 页 × 60），超出从头部丢弃，防止长翻页内存/卡顿失控 */
  const MAX_ITEMS = 600
  /** item id → 所在页码，裁剪时用于推算最早页 */
  const pageOfRef = useRef<Map<string, number>>(new Map())
  /** 每列已被裁剪掉的累计高度：裁剪后继续用它作为列布局的虚拟基线，避免剩余卡片换列 */
  const colBaseHeightsRef = useRef<number[]>([])
  /** 裁剪后的滚动补偿任务：以视口内保留卡片为锚点，把页面位置还原到裁剪前 */
  const pendingTrimScrollRef = useRef<{ anchorId: string | null; anchorTop: number; fallbackBeforeHeight: number } | null>(null)
  const trimScrollRafRef = useRef<number | null>(null)
  const [selectMode, setSelectMode] = useState<boolean>(false)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [pickerOpen, setPickerOpen] = useState<{ type:'add'|'remove'|null }>({ type: null })
  const [typePickerOpen, setTypePickerOpen] = useState(false)
  const [modelPickerOpen, setModelPickerOpen] = useState(false)
  const [tagMeta, setTagMeta] = useState<Map<string, { name: string; category_name?: string | null }>>(new Map())
  const [refreshKey, setRefreshKey] = useState(0)
  const [heatBusy, setHeatBusy] = useState<boolean>(false)
  const dragStartRef = useRef<{ x: number; y: number } | null>(null)
  const dragSelectingRef = useRef<boolean>(false)
  const blockClickRef = useRef<boolean>(false)
  const blockTimerRef = useRef<number | null>(null)
  const dragRafRef = useRef<number | null>(null)
  const scrollRafRef = useRef<number | null>(null)
  const pendingRectRef = useRef<{ left: number; top: number; width: number; height: number } | null>(null)
  const origUserSelectRef = useRef<string>('')
  const retryTimerRef = useRef<number | null>(null)
  const retryCountsRef = useRef<Map<string, number>>(new Map())
  const abortControllerRef = useRef<AbortController | null>(null)
  const [dragSelecting, setDragSelecting] = useState<boolean>(false)
  const [selectRect, setSelectRect] = useState<{ left: number; top: number; width: number; height: number } | null>(null)
  const [requestRetryTick, setRequestRetryTick] = useState(0)
  const [highlightId, setHighlightId] = useState<string | null>(null)
  const [toastMsg, setToastMsg] = useState<string>('')
  const [toastVisible, setToastVisible] = useState<boolean>(false)
  const toastTimerRef = useRef<number | null>(null)
  const showToast = useCallback((msg: string) => {
    setToastMsg(msg)
    setToastVisible(true)
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current)
    toastTimerRef.current = window.setTimeout(() => setToastVisible(false), 3000)
  }, [])
  const locateProcessingRef = useRef<boolean>(false)
  const locateFileIdRef = useRef<string | null>(null)
  const earliestPageRef = useRef<number>(1)
  const [showPrevPageBtn, setShowPrevPageBtn] = useState(false)
  const manualLoadMore = selectMode && order === 'random' && randomMode === 'true_random' && trueRandomCacheEnabled
  const handleOpen = useCallback((idx: number) => setSelectedIndex(idx), [])
  /** 顶部命令栏统计：已加载数量 / 是否还有更多 */
  useEffect(() => {
    onStatsChange?.({ loaded: items.length, hasMore, loading })
  }, [items.length, hasMore, loading, onStatsChange])
  const handleOpenSystem = useCallback((path: string) => { void openInSystem(path) }, [])
  const handleLocate = useCallback((id: string) => { onLocateRequest?.(id) }, [onLocateRequest])
  const handleSelectToggle = useCallback((id: string) => {
    setSelectedIds(prev => {
      const s = new Set(prev)
      if (s.has(id)) s.delete(id); else s.add(id)
      return s
    })
  }, [])
  useEffect(() => {
    ;(async () => {
      try {
        const rows = await fetchTags()
        const m = new Map<string, { name: string; category_name?: string | null }>()
        rows.forEach(t => m.set(t.id, { name: t.name, category_name: t.category_name ?? null }))
        setTagMeta(m)
      } catch {}
    })()
  }, [])
  useEffect(() => {
    const applyFromUrl = () => {
      try {
        const params = new URLSearchParams(window.location.search)
        const m = (params.get('mode') || '').toLowerCase()
        setSelectMode(m === 'edit')
      } catch {}
    }
    applyFromUrl()
    const onPop = () => applyFromUrl()
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])
  useEffect(() => {
    return () => {
      if (blockTimerRef.current) {
        window.clearTimeout(blockTimerRef.current)
        blockTimerRef.current = null
      }
      if (retryTimerRef.current) {
        window.clearTimeout(retryTimerRef.current)
        retryTimerRef.current = null
      }
      if (toastTimerRef.current) {
        window.clearTimeout(toastTimerRef.current)
        toastTimerRef.current = null
      }
      if (skeletonTimerRef.current) {
        window.clearTimeout(skeletonTimerRef.current)
        skeletonTimerRef.current = null
      }
      if (loadBarTimerRef.current) {
        window.clearTimeout(loadBarTimerRef.current)
        loadBarTimerRef.current = null
      }
      if (trimScrollRafRef.current !== null) {
        window.cancelAnimationFrame(trimScrollRafRef.current)
        trimScrollRafRef.current = null
      }
      pendingTrimScrollRef.current = null
    }
  }, [])
  useEffect(() => {
    if (selectMode) return
    dragStartRef.current = null
    dragSelectingRef.current = false
    blockClickRef.current = false
    setDragSelecting(false)
    setSelectRect(null)
  }, [selectMode])
  const resetToFirstPage = (shouldScrollToTop = false) => {
    if (shouldScrollToTop) {
      scrollWindowToTop()
    }
    setItems([])
    setPage(1)
    setHasMore(true)
    setLoading(false)
    hasMoreRef.current = true
    loadingRef.current = false
    fetchedKeysRef.current.clear()
    retryCountsRef.current.clear()
    cursorRef.current = null
    earliestPageRef.current = 1
    pageOfRef.current.clear()
    colBaseHeightsRef.current = []
    pendingTrimScrollRef.current = null
    setShowPrevPageBtn(false)
    if (retryTimerRef.current) {
      window.clearTimeout(retryTimerRef.current)
      retryTimerRef.current = null
    }
    if (trimScrollRafRef.current !== null) {
      window.cancelAnimationFrame(trimScrollRafRef.current)
      trimScrollRafRef.current = null
    }
    if (skeletonTimerRef.current) {
      window.clearTimeout(skeletonTimerRef.current)
      skeletonTimerRef.current = null
    }
    setSkeletonMode('flow')
    initialLoadedRef.current = false
  }
  const triggerRefresh = () => {
    resetToFirstPage(true)
    setSelectedIds(new Set())
    setRefreshKey(k => k + 1)
  }
  const loadPreviousPage = async () => {
    const prevPage = earliestPageRef.current - 1
    if (prevPage < 1 || loadingRef.current) return
    const sName = searchTerm.trim().toLowerCase()
    const filterSig = `${modelIds.join(',')}|${tagIds.join(',')}|${excludeTagIds.join(',')}|${strict}|${minHeat ?? ''}|${maxHeat ?? ''}|${minDurationMs ?? ''}|${maxDurationMs ?? ''}|${minSizeBytes ?? ''}|${maxSizeBytes ?? ''}|${order}|${randomMode}|${trueRandomCacheEnabled}|${seed}|${mediaKind}|${sName}|${refreshKey}`
    setLoading(true)
    loadingRef.current = true
    try {
      const res = await fetchMedia({
        model_ids: modelIds,
        tag_ids: tagIds,
        exclude_tag_ids: excludeTagIds,
        page: prevPage,
        page_size: PAGE_SIZE,
        strict,
        min_heat: minHeat,
        max_heat: maxHeat,
        min_duration_ms: minDurationMs,
        max_duration_ms: maxDurationMs,
        min_size_bytes: minSizeBytes,
        max_size_bytes: maxSizeBytes,
        order,
        seed: order === 'random' ? seed : undefined,
        name: searchTerm,
        media_kind: mediaKind,
        edit_mode: selectMode,
        true_random: order === 'random' && randomMode === 'true_random',
      })
      fetchedKeysRef.current.add(`${prevPage}|${filterSig}`)
      res.items.forEach(it => pageOfRef.current.set(it.id, prevPage))
      // 向前补页后，之前为裁剪保留的虚拟列基线不再适用，重置后按当前完整列表重新排布
      colBaseHeightsRef.current = []
      pendingTrimScrollRef.current = null
      if (trimScrollRafRef.current !== null) {
        window.cancelAnimationFrame(trimScrollRafRef.current)
        trimScrollRafRef.current = null
      }
      setItems(prev => {
        const seen = new Set(prev.map(i => i.id))
        const newItems = res.items.filter(it => !seen.has(it.id))
        return [...newItems, ...prev]
      })
      earliestPageRef.current = prevPage
      if (prevPage <= 1) setShowPrevPageBtn(false)
    } catch {
      // 静默失败
    } finally {
      setLoading(false)
      loadingRef.current = false
    }
  }
  const applyBulkHeat = async (delta: number) => {
    const ids = Array.from(selectedIds)
    if (ids.length === 0 || heatBusy) return
    setHeatBusy(true)
    try {
      await bulkUpdateHeat(ids, delta)
      const step = delta >= 0 ? 1 : -1
      setItems(prev => prev.map(it => (
        selectedIds.has(it.id)
          ? { ...it, heat_value: Number(it.heat_value ?? 0) + step }
          : it
      )))
    } catch {
      // 失败时保持原状
    } finally {
      setHeatBusy(false)
    }
  }
  const applyBulkMediaKind = async (kind: MediaKind) => {
    const ids = Array.from(selectedIds)
    if (ids.length === 0) return
    try {
      const r = await bulkSetMediaKind(ids, kind)
      setItems(prev => prev.map(it => selectedIds.has(it.id) ? { ...it, media_kind: kind } : it))
      setTypePickerOpen(false)
      showToast(`已将 ${r.updated} 个文件设置为${MEDIA_KIND_LABELS[kind]}`)
    } catch {
      showToast('批量设置类型失败')
    }
  }

  const applyBulkBlacklist = async () => {
    const ids = [...selectedIds]
    if (ids.length === 0) return
    if (!window.confirm(`将 ${ids.length} 个文件移入黑名单并删除记录？此操作不可撤销。`)) return
    try {
      const r = await bulkBlacklist(ids)
      setSelectedIds(new Set())
      const msg = `已加入黑名单 ${r.updated} 个` + (r.skipped > 0 ? `，跳过 ${r.skipped} 个` : '') + (r.errors > 0 ? `，失败 ${r.errors} 个` : '')
      showToast(msg)
      triggerRefresh()
    } catch {
      showToast('批量删除失败，请稍后重试')
    }
  }
  const applyBulkModel = async (model: Model) => {
    const ids = Array.from(selectedIds)
    if (ids.length === 0 || !model?.id) {
      setModelPickerOpen(false)
      return
    }
    // 如果当前正按单个模特筛选，自动作为“旧模特”传给后端，避免误改其他模特的文件
    const oldModelId = modelIds.length === 1 ? modelIds[0] : undefined
    try {
      const r = await bulkChangeModel(ids, model.id, { oldModelId, moveFiles: true })
      const msg = `已将 ${r.updated} 个文件更改为${model.name}`
        + (r.moved > 0 ? `，移动 ${r.moved} 个文件` : '')
        + (r.skipped > 0 ? `，跳过 ${r.skipped} 个` : '')
        + (r.errors > 0 ? `，失败 ${r.errors} 个` : '')
      showToast(msg)
      // 通知侧边栏刷新模特计数
      window.dispatchEvent(new Event('cw:models-changed'))
      // 不跳转到新模特的筛选（onModelClick 会替换 modelIds）：
      // 保持当前搜索条件不变，只按现有条件重新查询一次数据。
      // 文件已物理移动到新模特文件夹，刷新列表即可加载新路径并清理旧结果。
      triggerRefresh()
    } catch {
      showToast('批量更改模特失败')
    } finally {
      setModelPickerOpen(false)
    }
  }

  useEffect(() => {
    if (!selectMode) return
    resetToFirstPage()
  }, [selectMode])
  // 筛选条件或排序方式变化时，清空编辑模式下已选中的卡片
  useEffect(() => {
    setSelectedIds(new Set())
  }, [modelIds, tagIds, excludeTagIds, strict, minHeat, maxHeat, minDurationMs, maxDurationMs, minSizeBytes, maxSizeBytes, order, randomMode, trueRandomCacheEnabled, seed, searchTerm, mediaKind])
  useEffect(() => {
    if (!selectMode) return
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      const tag = target?.tagName?.toLowerCase() || ''
      const editable = tag === 'input' || tag === 'textarea' || target?.isContentEditable
      if (editable) return
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') {
        e.preventDefault()
        setSelectedIds(new Set(items.map(i => i.id)))
        return
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        setSelectedIds(new Set())
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [selectMode, items])

  useEffect(() => { setVMeta(null) }, [selectedIndex])
  useEffect(() => {
    setVSize(null)
    if (selectedIndex === null) return
    const it = items[selectedIndex]
    if (!it) return
    const bytes = it.file_size || 0
    if (bytes > 0) { setVSize(bytes); return }
    const url = it.file_path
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
              if (isFinite(n) && n > 0) { setVSize(n); return }
            }
          }
        } catch {}
        try {
          const r = await fetch(url, { method: 'HEAD' })
          const cl = r.headers.get('content-length')
          if (cl) {
            const n = Number(cl)
            if (isFinite(n) && n > 0) { setVSize(n); return }
          }
        } catch {}
      })().catch(() => {})
    } catch {}
  }, [selectedIndex, items])

  const onMasonryMouseDown = (e: React.MouseEvent) => {
    if (!selectMode || e.button !== 0) return
    // 控件（定位 / 点赞 / 标签 / 勾选框…）上的按下永远不进入框选：
    // 否则点这些按钮时指针抖动几像素就会被当成拖拽，误框住一片卡片，还会把这次点击吞掉。
    if (isInteractiveTarget(e.target)) return
    e.preventDefault()
    const DRAG_THRESHOLD = 8
    const MIN_RECT = 8
    origUserSelectRef.current = document.body.style.userSelect
    document.body.style.userSelect = 'none'
    const start = { x: e.clientX, y: e.clientY }
    dragStartRef.current = start
    dragSelectingRef.current = false
    setDragSelecting(false)
    setSelectRect(null)
    let lastClientY = e.clientY
    const stopAutoScroll = () => {
      if (scrollRafRef.current) {
        cancelAnimationFrame(scrollRafRef.current)
        scrollRafRef.current = null
      }
    }
    const startAutoScroll = () => {
      const EDGE = 80
      const SPEED = 8
      const loop = () => {
        const h = window.innerHeight
        if (lastClientY < EDGE) {
          window.scrollBy(0, -SPEED * (EDGE - lastClientY) / EDGE)
        } else if (lastClientY > h - EDGE) {
          window.scrollBy(0, SPEED * (lastClientY - (h - EDGE)) / EDGE)
        } else {
          scrollRafRef.current = null
          return
        }
        scrollRafRef.current = requestAnimationFrame(loop)
      }
      stopAutoScroll()
      scrollRafRef.current = requestAnimationFrame(loop)
    }
    const onMove = (ev: MouseEvent) => {
      const s = dragStartRef.current
      if (!s) return
      lastClientY = ev.clientY
      const dx = ev.clientX - s.x
      const dy = ev.clientY - s.y
      if (!dragSelectingRef.current && Math.hypot(dx, dy) > DRAG_THRESHOLD) {
        dragSelectingRef.current = true
        setDragSelecting(true)
      }
      if (!dragSelectingRef.current) return
      const left = Math.min(s.x, ev.clientX)
      const top = Math.min(s.y, ev.clientY)
      const width = Math.abs(dx)
      const height = Math.abs(dy)
      pendingRectRef.current = { left, top, width, height }
      if (!dragRafRef.current) {
        dragRafRef.current = requestAnimationFrame(() => {
          dragRafRef.current = null
          if (pendingRectRef.current) {
            setSelectRect(pendingRectRef.current)
          }
          const h = window.innerHeight
          if (lastClientY < 80 || lastClientY > h - 80) startAutoScroll()
          else stopAutoScroll()
        })
      }
    }
    const onUp = (ev: MouseEvent) => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
      if (dragRafRef.current) { cancelAnimationFrame(dragRafRef.current); dragRafRef.current = null }
      stopAutoScroll()
      document.body.style.userSelect = origUserSelectRef.current
      const s = dragStartRef.current
      if (s && dragSelectingRef.current) {
        const left = Math.min(s.x, ev.clientX)
        const right = Math.max(s.x, ev.clientX)
        const top = Math.min(s.y, ev.clientY)
        const bottom = Math.max(s.y, ev.clientY)
        const rectW = right - left
        const rectH = bottom - top
        if (rectW >= MIN_RECT && rectH >= MIN_RECT) {
          const grid = gridRef.current
          if (grid) {
            const nodes = grid.querySelectorAll<HTMLElement>('[data-media-id]')
            const picked: string[] = []
            nodes.forEach(el => {
              const r = el.getBoundingClientRect()
              const hit = !(r.right < left || r.left > right || r.bottom < top || r.top > bottom)
              if (hit) {
                const id = el.dataset.mediaId
                if (id) picked.push(id)
              }
            })
            if (picked.length > 0) {
              setSelectedIds(prev => {
                const next = new Set(prev)
                picked.forEach(id => next.add(id))
                return next
              })
            }
          }
          if (blockTimerRef.current) {
            window.clearTimeout(blockTimerRef.current)
          }
          blockClickRef.current = true
          blockTimerRef.current = window.setTimeout(() => { blockClickRef.current = false }, 80)
        }
      }
      dragStartRef.current = null
      dragSelectingRef.current = false
      setDragSelecting(false)
      setSelectRect(null)
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  useEffect(() => {
    const el = gridRef.current
    if (!el) return
    const GAP = 18
    const MIN_COL = Math.min(cardWidthTarget, 260)
    const TARGET_COL = cardWidthTarget
    const host = el.parentElement ?? el
    const ro = new ResizeObserver(([entry]) => {
      const w = Math.max(0, Math.floor(entry.contentRect.width))
      if (!w) return
      const ideal = Math.max(1, Math.floor((w + GAP) / (TARGET_COL + GAP)))
      const cols = Math.max(1, ideal)
      const cw = Math.floor((w - GAP * (cols - 1)) / cols)
      const bounded = Math.max(MIN_COL, cw)
      // 列数/列宽变化后，裁剪累积的虚拟列基线不再对应原布局，重新开始排布
      colBaseHeightsRef.current = Array(cols).fill(0)
      setColCount(cols)
      setColWidth(bounded)
    })
    ro.observe(host)
    return () => ro.disconnect()
  }, [cardWidthTarget])

  const columns = useMemo(() => {
    const cc = Math.max(1, colCount)
    const cols: Array<Array<{ item: MediaItem; idx: number }>> = Array.from({ length: cc }, () => [])
    const baseHeights = colBaseHeightsRef.current
    const heights = Array.from({ length: cc }, (_, c) => (baseHeights[c] || 0) as number)
    const w = colWidth || 300
    for (let i = 0; i < items.length; i++) {
      const it = items[i]
      let minCol = 0
      for (let c = 1; c < cc; c++) { if (heights[c] < heights[minCol]) minCol = c }
      cols[minCol].push({ item: it, idx: i })
      heights[minCol] += getEstimatedCardHeight(it, w)
    }
    return cols
  }, [items, colCount, colWidth])

  /** 骨架屏列布局（与真实卡片共用列宽，保证占位→实物切换时视觉连贯） */
  const skeletonCols = useMemo(() => {
    const ratios = [0.67, 1.0, 1.33, 0.75, 1.5, 0.56, 1.2, 0.8, 2.0, 1.0, 0.7, 1.25, 0.55, 1.1, 1.6, 0.85, 1.4, 0.62, 1.8, 0.9, 1.15, 0.72, 1.55, 0.95]
    const skeletons = Array.from({ length: 24 }, (_, i) => ({ id: `sk-${i}`, i, h: Math.round(280 * ratios[i]) }))
    const cc = Math.max(1, colCount)
    const skCols: Array<Array<{ id: string; i: number; h: number }>> = Array.from({ length: cc }, () => [])
    const skHeights = Array.from({ length: cc }, () => 0)
    const gap = 18
    const base = 53
    for (const sk of skeletons) {
      let minCol = 0
      for (let c = 1; c < cc; c++) { if (skHeights[c] < skHeights[minCol]) minCol = c }
      skCols[minCol].push(sk)
      skHeights[minCol] += sk.h + base + gap
    }
    return skCols
  }, [colCount])

  useEffect(() => {
    if (locateRequest) {
      // 定位进行中 — 由 locate effect 管理页码跳转，此处只更新 filterKey
      const sName = searchTerm.trim().toLowerCase()
      filterKeyRef.current = `${modelIds.join(',')}|${tagIds.join(',')}|${excludeTagIds.join(',')}|${strict}|${minHeat ?? ''}|${maxHeat ?? ''}|${minDurationMs ?? ''}|${maxDurationMs ?? ''}|${minSizeBytes ?? ''}|${maxSizeBytes ?? ''}|${order}|${randomMode}|${trueRandomCacheEnabled}|${seed}|${mediaKind}|${sName}|${refreshKey}`
      return
    }
    resetToFirstPage(true)
    setReloadHint(true)
    const sName = searchTerm.trim().toLowerCase()
    filterKeyRef.current = `${modelIds.join(',')}|${tagIds.join(',')}|${excludeTagIds.join(',')}|${strict}|${minHeat ?? ''}|${maxHeat ?? ''}|${minDurationMs ?? ''}|${maxDurationMs ?? ''}|${minSizeBytes ?? ''}|${maxSizeBytes ?? ''}|${order}|${randomMode}|${trueRandomCacheEnabled}|${seed}|${mediaKind}|${sName}|${refreshKey}`
    const t = setTimeout(() => setReloadHint(false), 1200)
    return () => clearTimeout(t)
  }, [modelIds.join(','), tagIds.join(','), excludeTagIds.join(','), strict, minHeat, maxHeat, minDurationMs, maxDurationMs, minSizeBytes, maxSizeBytes, order, randomMode, trueRandomCacheEnabled, searchTerm, mediaKind, seed, refreshKey])

  // 定位请求 effect — 加载目标页，前后页按需加载
  useEffect(() => {
    if (!locateRequest) return
    const fileId = locateRequest.fileId
    if (locateFileIdRef.current === fileId && locateProcessingRef.current) return // 已在处理中
    locateFileIdRef.current = fileId
    locateProcessingRef.current = true
    const sName = searchTerm.trim().toLowerCase()
    const filterSig = `${modelIds.join(',')}|${tagIds.join(',')}|${excludeTagIds.join(',')}|${strict}|${minHeat ?? ''}|${maxHeat ?? ''}|${minDurationMs ?? ''}|${maxDurationMs ?? ''}|${minSizeBytes ?? ''}|${maxSizeBytes ?? ''}|${order}|${randomMode}|${trueRandomCacheEnabled}|${seed}|${mediaKind}|${sName}|${refreshKey}`
    ;(async () => {
      try {
        const pos = await fetchFilePosition(fileId, {
          order: order === 'random' ? 'recent' : order,
          model_ids: modelIds,
          tag_ids: tagIds,
          exclude_tag_ids: excludeTagIds,
          strict,
          min_heat: minHeat,
          max_heat: maxHeat,
          min_duration_ms: minDurationMs,
          max_duration_ms: maxDurationMs,
          min_size_bytes: minSizeBytes,
          max_size_bytes: maxSizeBytes,
          name: searchTerm,
          media_kind: mediaKind,
          page_size: PAGE_SIZE,
        })
        if (locateFileIdRef.current !== fileId) return
        // 定位期间筛选已变化 → 放弃本次定位结果，按新筛选重新加载
        if (filterKeyRef.current !== filterSig) {
          locateProcessingRef.current = false
          locateFileIdRef.current = null
          onLocateRequestClear?.()
          resetToFirstPage()
          return
        }
        // 只加载目标页
        const res = await fetchMedia({
          model_ids: modelIds,
          tag_ids: tagIds,
          exclude_tag_ids: excludeTagIds,
          page: pos.page,
          page_size: PAGE_SIZE,
          strict,
          min_heat: minHeat,
          max_heat: maxHeat,
          min_duration_ms: minDurationMs,
          max_duration_ms: maxDurationMs,
          min_size_bytes: minSizeBytes,
          max_size_bytes: maxSizeBytes,
          order,
          seed: order === 'random' ? seed : undefined,
          name: searchTerm,
          media_kind: mediaKind,
          edit_mode: selectMode,
          true_random: order === 'random' && randomMode === 'true_random',
        })
        if (locateFileIdRef.current !== fileId) return
        // 定位请求发出后筛选已变化 → 放弃旧结果，按新筛选重新加载
        if (filterKeyRef.current !== filterSig) {
          locateProcessingRef.current = false
          locateFileIdRef.current = null
          onLocateRequestClear?.()
          resetToFirstPage()
          return
        }
        // 重置状态
        fetchedKeysRef.current.clear()
        retryCountsRef.current.clear()
        pageOfRef.current.clear()
        colBaseHeightsRef.current = []
        pendingTrimScrollRef.current = null
        if (trimScrollRafRef.current !== null) {
          window.cancelAnimationFrame(trimScrollRafRef.current)
          trimScrollRafRef.current = null
        }
        res.items.forEach(it => pageOfRef.current.set(it.id, pos.page))
        fetchedKeysRef.current.add(`${pos.page}|${filterSig}`)
        earliestPageRef.current = pos.page
        setShowPrevPageBtn(pos.page > 1)
        setItems(res.items)
        setPage(pos.page + 1)
        setHasMore(res.hasMore)
        setLoading(false)
        hasMoreRef.current = res.hasMore
        loadingRef.current = false
        // 定位页的最后一项作为后续向前翻页的 keyset 游标
        if (order !== 'random' && res.items.length > 0) {
          const it = res.items[res.items.length - 1]
          const c = it.created_at ?? ''
          cursorRef.current = (order === 'duration' || order === 'duration_asc')
            ? `${Number(it.duration_ms ?? 0)}|${c}|${it.id}`
            : (order === 'heat' || order === 'heat_asc')
              ? `${Number(it.heat_value ?? 0)}|${c}|${it.id}`
              : `${c}|${it.id}`
        } else {
          cursorRef.current = null
        }
        if (retryTimerRef.current) {
          window.clearTimeout(retryTimerRef.current)
          retryTimerRef.current = null
        }
        initialLoadedRef.current = true
        if (res.items.length === 0) hideSkeleton()
        else fadeSkeletonOut()
        filterKeyRef.current = filterSig
        locateProcessingRef.current = false
        // 高亮标记交由 items 变化后的 effect 处理
      } catch (e: any) {
        if (locateFileIdRef.current !== fileId) return
        const msg = String(e?.message || e || '')
        if (msg.includes('404') || msg.includes('不在当前筛选结果中')) {
          setReloadHint(false)
          // 显示错误提示（置 initialLoaded 避免骨架屏永久显示）
          setItems([])
          setPage(1)
          setHasMore(true)
          setLoading(false)
          hasMoreRef.current = true
          loadingRef.current = false
          initialLoadedRef.current = true
          hideSkeleton()
          fetchedKeysRef.current.clear()
          pageOfRef.current.clear()
          colBaseHeightsRef.current = []
          pendingTrimScrollRef.current = null
          if (trimScrollRafRef.current !== null) {
            window.cancelAnimationFrame(trimScrollRafRef.current)
            trimScrollRafRef.current = null
          }
          filterKeyRef.current = filterSig
          showToast('该文件不在当前筛选结果中')
        }
        locateProcessingRef.current = false
        locateFileIdRef.current = null
        onLocateRequestClear?.()
      }
    })()
  }, [locateRequest])

  // 定位后的滚动高亮 effect
  useEffect(() => {
    if (!locateFileIdRef.current) return
    const targetId = locateFileIdRef.current
    const found = items.find(it => it.id === targetId)
    if (!found) return
    // 目标文件已加载，滚动并高亮
    const timer = setTimeout(() => {
      const el = document.querySelector(`[data-media-id="${targetId}"]`)
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' })
        setHighlightId(targetId)
        setTimeout(() => setHighlightId(null), 3500)
      }
      locateFileIdRef.current = null
      onLocateRequestClear?.()
    }, 200)
    return () => clearTimeout(timer)
  }, [items])

  useEffect(() => {
    const run = async () => {
      if (!hasMoreRef.current || loadingRef.current || locateProcessingRef.current) return
      const filterSig = `${modelIds.join(',')}|${tagIds.join(',')}|${excludeTagIds.join(',')}|${strict}|${minHeat ?? ''}|${maxHeat ?? ''}|${minDurationMs ?? ''}|${maxDurationMs ?? ''}|${minSizeBytes ?? ''}|${maxSizeBytes ?? ''}|${order}|${randomMode}|${trueRandomCacheEnabled}|${seed}|${mediaKind}|${searchTerm.trim().toLowerCase()}|${refreshKey}`
      const key = `${page}|${filterSig}`
      if (fetchedKeysRef.current.has(key)) return
      const controller = new AbortController()
      abortControllerRef.current?.abort()
      abortControllerRef.current = controller
      setLoading(true)
      loadingRef.current = true
      const applyPerModelLimit = (arr: MediaItem[], limitPerModel = 2, targetCount = PAGE_SIZE): MediaItem[] => {
        const counts = new Map<string, number>()
        const chosen: MediaItem[] = []
        const skipped: MediaItem[] = []
        const uniq = (ids: string[]) => Array.from(new Set(ids))
        for (let i = 0; i < arr.length; i++) {
          const it = arr[i]
          const ids = uniq(it.models.map(m => m.id))
          if (ids.length === 0) {
            chosen.push(it)
          } else {
            let ok = true
            for (const id of ids) {
              const c = counts.get(id) || 0
              if (c >= limitPerModel) { ok = false; break }
            }
            if (ok) {
              chosen.push(it)
              for (const id of ids) counts.set(id, (counts.get(id) || 0) + 1)
            } else {
              skipped.push(it)
            }
          }
          if (chosen.length >= targetCount) break
        }
        if (chosen.length < targetCount) {
          for (const it of skipped) {
            chosen.push(it)
            if (chosen.length >= targetCount) break
          }
        }
        return chosen
      }
      try {
        const buildCursorFor = (it: MediaItem): string => {
          const c = it.created_at ?? ''
          if (order === 'duration' || order === 'duration_asc') return `${Number(it.duration_ms ?? 0)}|${c}|${it.id}`
          if (order === 'heat' || order === 'heat_asc') return `${Number(it.heat_value ?? 0)}|${c}|${it.id}`
          return `${c}|${it.id}`
        }
        const res = await fetchMedia({
          model_ids: modelIds,
          tag_ids: tagIds,
          exclude_tag_ids: excludeTagIds,
          page,
          page_size: PAGE_SIZE,
          strict,
          min_heat: minHeat,
          max_heat: maxHeat,
          min_duration_ms: minDurationMs,
          max_duration_ms: maxDurationMs,
          min_size_bytes: minSizeBytes,
          max_size_bytes: maxSizeBytes,
          order,
          seed: order === 'random' ? seed : undefined,
          name: searchTerm,
          media_kind: mediaKind,
          edit_mode: selectMode,
          true_random: order === 'random' && randomMode === 'true_random',
          cursor: (page > 1 && order !== 'random' && cursorRef.current) ? cursorRef.current : undefined,
        }, controller.signal)
        if (filterKeyRef.current !== filterSig) return
        fetchedKeysRef.current.add(key)
        retryCountsRef.current.delete(key)
        res.items.forEach(it => pageOfRef.current.set(it.id, page))
        const hasFilters = modelIds.length > 0 || tagIds.length > 0 || excludeTagIds.length > 0 || searchTerm.trim() !== '' || mediaKind !== 'all' || minHeat !== undefined || maxHeat !== undefined || minDurationMs !== undefined || maxDurationMs !== undefined || minSizeBytes !== undefined || maxSizeBytes !== undefined
        setItems(prev => {
          const seen = new Set(prev.map(i => i.id))
          const merged = [...prev]
          const diversified = (order === 'random' && !hasFilters) ? applyPerModelLimit(res.items, 2, PAGE_SIZE) : res.items
          for (const it of diversified) {
            if (!seen.has(it.id)) {
              seen.add(it.id)
              merged.push(it)
            }
          }
          // 记录最后一项的排序键作为下一翻页的 keyset 游标
          if (order !== 'random' && merged.length > 0) {
            cursorRef.current = buildCursorFor(merged[merged.length - 1])
          }
          return merged
        })
        setHasMore(res.items.length > 0 ? res.hasMore : false)
        if (page === 1) {
          initialLoadedRef.current = true
          if (res.items.length === 0) hideSkeleton()
          else fadeSkeletonOut()
        }
      } catch {
        if (filterKeyRef.current !== filterSig) return
        const nextRetryCount = (retryCountsRef.current.get(key) ?? 0) + 1
        retryCountsRef.current.set(key, nextRetryCount)
        if (nextRetryCount <= 1) {
          fetchedKeysRef.current.add(key)
          if (retryTimerRef.current) window.clearTimeout(retryTimerRef.current)
          retryTimerRef.current = window.setTimeout(() => {
            fetchedKeysRef.current.delete(key)
            setRequestRetryTick(t => t + 1)
          }, 600)
        } else {
          fetchedKeysRef.current.add(key)
        }
      } finally {
        if (filterKeyRef.current === filterSig) {
          setLoading(false)
          loadingRef.current = false
        }
      }
    }
    run()
    return () => {
      abortControllerRef.current?.abort()
      if (retryTimerRef.current) {
        window.clearTimeout(retryTimerRef.current)
        retryTimerRef.current = null
      }
    }
  }, [page, modelIds.join(','), tagIds.join(','), excludeTagIds.join(','), strict, minHeat, maxHeat, minDurationMs, maxDurationMs, minSizeBytes, maxSizeBytes, order, randomMode, trueRandomCacheEnabled, seed, searchTerm, mediaKind, refreshKey, selectMode, requestRetryTick])

  // ── 长翻页窗口裁剪 ─────────────────────────────────────────
  // 只保留最近 MAX_ITEMS 条：从头部丢弃旧页，控制 DOM 数量与内存。
  // 已选中的 selectedIds 独立于 items 保存，不受裁剪影响；
  // 被裁掉的旧页可通过顶部「加载上一页」按钮按页码重新拉取。
  //
  // 关键点：
  // 1. 使用 useLayoutEffect，让「追加一页 + 裁掉一页」在浏览器绘制前一次性完成，
  //    避免 sentinel 先被新页顶出视口、再被裁剪拉回视口，从而反复触发 IntersectionObserver 连环加载。
  // 2. 裁剪前记录视口内一张保留卡片作为滚动锚点，裁剪后把它还原到原位置，
  //    页面不会因为头部内容被删除而乱跳。
  // 3. 被裁掉的内容累计到 colBaseHeightsRef，作为列布局的虚拟基线，
  //    剩余卡片仍落在原列，避免横向重排。
  useLayoutEffect(() => {
    if (items.length <= MAX_ITEMS) return
    // 灯箱打开 / 定位处理中 / 页面在顶部附近时不裁剪，避免打断当前操作
    if (selectedIndex !== null) return
    if (locateProcessingRef.current || locateFileIdRef.current) return
    if (window.scrollY < window.innerHeight * 2) return
    const cut = items.length - MAX_ITEMS
    const kept = items.slice(cut)
    for (let i = 0; i < cut; i++) pageOfRef.current.delete(items[i].id)
    // 用保留卡片中实际的最小页码推算最早页（个别 id 映射缺失时回退到上次记录）
    let minKeptPage = Number.POSITIVE_INFINITY
    for (const it of kept) {
      const p = pageOfRef.current.get(it.id)
      if (p !== undefined && Number.isFinite(p) && p < minKeptPage) minKeptPage = p
    }
    const minPage = Number.isFinite(minKeptPage)
      ? Math.max(1, minKeptPage)
      : Math.max(1, earliestPageRef.current)
    earliestPageRef.current = minPage
    // 清理被裁分页的取数/重试记录，避免 Set/Map 无限增长
    for (const k of Array.from(fetchedKeysRef.current)) {
      const p = Number(k.split('|')[0])
      if (Number.isFinite(p) && p < minPage) fetchedKeysRef.current.delete(k)
    }
    for (const k of Array.from(retryCountsRef.current.keys())) {
      const p = Number(k.split('|')[0])
      if (Number.isFinite(p) && p < minPage) retryCountsRef.current.delete(k)
    }
    prefetchedRef.current.clear()
    setShowPrevPageBtn(minPage > 1)

    // 累计本次裁剪掉的各列高度，作为下次布局的虚拟基线
    const cc = Math.max(1, colCount)
    const oldBase = colBaseHeightsRef.current.length === cc
      ? colBaseHeightsRef.current
      : Array(cc).fill(0)
    const removedByCol = columns.map(col => col.reduce<number>((sum, entry) => (
      entry.idx < cut ? sum + getEstimatedCardHeight(entry.item, colWidth) : sum
    ), 0))
    colBaseHeightsRef.current = oldBase.map((h, c) => (h || 0) + (removedByCol[c] || 0))

    // 记录裁剪前的滚动锚点（优先选视口中心附近的保留卡片）
    let anchorId: string | null = null
    let anchorTop = 0
    let fallbackBeforeHeight = 0
    const grid = gridRef.current
    if (grid) {
      fallbackBeforeHeight = grid.getBoundingClientRect().height
      const center = window.innerHeight / 2
      let bestDist = Number.POSITIVE_INFINITY
      grid.querySelectorAll<HTMLElement>('[data-media-id]').forEach(el => {
        const r = el.getBoundingClientRect()
        if (r.bottom <= 0 || r.top >= window.innerHeight) return
        const mid = (r.top + r.bottom) / 2
        const dist = Math.abs(mid - center)
        if (dist < bestDist) {
          bestDist = dist
          anchorId = el.dataset.mediaId || null
          anchorTop = r.top
        }
      })
    }
    pendingTrimScrollRef.current = { anchorId, anchorTop, fallbackBeforeHeight }

    setItems(kept)

    // setItems 在 layout effect 中同步重渲染，rAF 在绘制前执行补偿，用户不会看到中间状态
    if (trimScrollRafRef.current !== null) window.cancelAnimationFrame(trimScrollRafRef.current)
    trimScrollRafRef.current = window.requestAnimationFrame(() => {
      trimScrollRafRef.current = null
      const pending = pendingTrimScrollRef.current
      pendingTrimScrollRef.current = null
      const el = gridRef.current
      if (!pending || !el) return
      let delta = 0
      if (pending.anchorId) {
        const anchor = el.querySelector<HTMLElement>(`[data-media-id="${pending.anchorId}"]`)
        if (anchor) delta = anchor.getBoundingClientRect().top - pending.anchorTop
      }
      // 找不到锚点（极端情况下视口内没有卡片）时，回退为保持网格底部位置不变
      if (delta === 0 && pending.fallbackBeforeHeight > 0) {
        const afterHeight = el.getBoundingClientRect().height
        if (afterHeight > 0) delta = afterHeight - pending.fallbackBeforeHeight
      }
      if (Math.abs(delta) > 0.5) {
        window.scrollBy(0, delta)
      }
    })
  }, [items, selectedIndex, columns, colWidth, colCount])

  useEffect(() => {
    if (manualLoadMore) return
    const el = sentinel.current
    if (!el) return
    const obs = new IntersectionObserver(entries => {
      entries.forEach(e => {
        if (e.isIntersecting && !loadingRef.current && hasMoreRef.current && initialLoadedRef.current) {
          setPage(p => p + 1)
        }
      })
    })
    obs.observe(el)
    return () => obs.disconnect()
  }, [sentinel.current, manualLoadMore])

  useEffect(() => {
    if (selectedIndex === null) return
    const set = prefetchedRef.current
    const ids = [selectedIndex - 1, selectedIndex + 1]
    ids.forEach(idx => {
      if (idx < 0 || idx >= items.length) return
      const it = items[idx]
      const key = it.file_path || ''
      if (!key || set.has(key)) return
      if (!isVideoFile(it.file_type, it.media_kind)) return
      set.add(key)
      try {
        ;(async () => {
          try {
            await fetch(key, { method: 'GET', headers: { Range: 'bytes=0-65535' } })
          } catch {}
        })().catch(() => {})
      } catch {}
    })
  }, [selectedIndex, items])

  const lightboxItem = selectedIndex !== null ? items[selectedIndex] : undefined
  const lightboxAmbient = lightboxItem ? coverUrl(lightboxItem) : undefined

  return (
    <div className="container">
      {loadBar !== 'idle' && (
        <div className={`load-bar ${loadBar}`} aria-hidden="true">
          <div className="load-bar-indicator" />
        </div>
      )}
      {selectMode && (
        <BulkBar
          selectedCount={selectedIds.size}
          onAddTags={() => setPickerOpen({ type:'add' })}
          onRemoveTags={() => setPickerOpen({ type:'remove' })}
          onSetType={() => setTypePickerOpen(true)}
          onChangeModel={() => setModelPickerOpen(true)}
          onIncreaseHeat={() => { void applyBulkHeat(1) }}
          onDecreaseHeat={() => { void applyBulkHeat(-1) }}
          onBlacklist={() => { void applyBulkBlacklist() }}
          onRefresh={() => triggerRefresh()}
          onSelectAll={() => {
            try {
              const all = new Set(items.map(i => i.id))
              setSelectedIds(all)
            } catch {
              setSelectedIds(new Set(items.map(i => i.id)))
            }
          }}
          onClear={() => setSelectedIds(new Set())}
          onExit={() => {
            setSelectMode(false)
            setSelectedIds(new Set())
            try {
              const url = new URL(window.location.href)
              url.searchParams.delete('mode')
              window.history.replaceState({}, '', url.toString())
              // replaceState 不触发 popstate，手动派发让 App.tsx 的 editMode 同步
              window.dispatchEvent(new PopStateEvent('popstate'))
            } catch {}
          }}
          heatBusy={heatBusy}
        />
      )}
      {reloadHint && (
        <div className="toast"><div className="bubble">{strict ? '强关联已开启，重新加载…' : '强关联已关闭，重新加载…'}</div></div>
      )}
      {selectMode && order === 'random' && randomMode === 'true_random' && (
        <div className="toast"><div className="bubble">{trueRandomCacheEnabled ? '真随机缓存过滤已启用' : '真随机缓存过滤已关闭'}</div></div>
      )}
      {toastVisible && (
        <div className="toast"><div className="bubble">{toastMsg}</div></div>
      )}
      {showPrevPageBtn && (
        <div style={{ textAlign: 'center', padding: '10px 0' }}>
          <button
            className="pill pill-accent clickable"
            style={{ fontSize: 14, padding: '8px 24px' }}
            onClick={() => { if (!loadingRef.current) loadPreviousPage() }}
          >
            加载上一页
          </button>
        </div>
      )}
      <div
        className={`masonry${dragSelecting ? ' selecting' : ''}`}
        ref={gridRef}
        style={{ '--col-w': `${colWidth}px` } as React.CSSProperties}
        onMouseDown={onMasonryMouseDown}
        onClickCapture={(e) => {
          if (blockClickRef.current) {
            e.preventDefault()
            e.stopPropagation()
          }
        }}
      >
        {items.length > 0 && columns.map((col, ci) => (
          <div className="col" key={`col-${ci}`} style={{ '--col-index': ci } as React.CSSProperties}>
            {col.map(({ item, idx }, ri) => (
              <div key={item.id} data-media-id={item.id} style={{ '--row-index': ri } as React.CSSProperties}>
              <MediaCard
                key={item.id}
                item={item}
                index={idx}
                onOpen={handleOpen}
                onLocate={handleLocate}
                highlighted={highlightId === item.id}
                onOpenSystem={handleOpenSystem}
                onTagClick={onTagClick}
                onModelClick={onModelClick}
                selectable={selectMode}
                selected={selectedIds.has(item.id)}
                onSelectToggle={handleSelectToggle}
              />
              </div>
            ))}
          </div>
        ))}
        {skeletonMode !== 'hidden' && (
          <div className={`skeleton-layer${items.length > 0 ? ' overlay' : ''}`} aria-hidden="true">
            {skeletonCols.map((col, ci) => (
              <div className="col" key={`sk-col-${ci}`}>
                {col.map(sk => (
                  <div key={sk.id} className="skeleton" style={{ '--sk-h': `${sk.h}px`, '--sk-i': sk.i } as React.CSSProperties}>
                    <div className="sk-thumb" />
                    <div className="sk-meta">
                      <div className="sk-title" />
                      <div className="sk-tag-row">
                        <div className="sk-tag" />
                        <div className="sk-tag short" />
                        <div className="sk-tag short" />
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            ))}
          </div>
        )}
      </div>
      {selectRect && (
        <div
          className="selection-rect"
          style={{ left: selectRect.left, top: selectRect.top, width: selectRect.width, height: selectRect.height }}
        />
      )}
      {!loading && items.length === 0 && initialLoadedRef.current && (
        <div className="empty-state-panel">
          <div className="empty-state-title">暂无内容</div>
        </div>
      )}
      <div ref={sentinel} />
      {loading && items.length > 0 && (
        <div className="loadmore-panel">
          <div className="spinner" />
          <div className="loadmore-text">正在加载更多…</div>
        </div>
      )}
      {!loading && hasMore && items.length > 0 && manualLoadMore && (
        <div className="loadmore-panel">
          <button className="tool-btn primary" onClick={() => setPage(p => p + 1)}>加载下一页</button>
          <div className="loadmore-text muted">真随机缓存模式下改为手动分页</div>
        </div>
      )}
      {!hasMore && <div className="muted end-of-list">没有更多了</div>}
      <Lightbox
        open={selectedIndex !== null && items[selectedIndex] !== undefined}
        onClose={() => setSelectedIndex(null)}
        onPrev={() => setSelectedIndex(i => (i === null ? i : Math.max(0, i - 1)))}
        onNext={() => setSelectedIndex(i => (i === null ? i : Math.min(items.length - 1, i + 1)))}
        canPrev={selectedIndex !== null && selectedIndex > 0}
        canNext={selectedIndex !== null && selectedIndex < items.length - 1}
        flipKey={selectedIndex}
        ambientSrc={lightboxAmbient}
        position={selectedIndex !== null ? { index: selectedIndex, total: items.length } : null}
        filmstrip={selectedIndex !== null ? (
          <LightboxFilmstrip items={items} index={selectedIndex} onSelect={setSelectedIndex} />
        ) : null}
        leftAside={(() => {
          if (selectedIndex === null) return null
          const it = items[selectedIndex]
          if (!it) return null
          const kind = mediaKindOf(it.file_type, it.media_kind)
          const w = kind === 'video' ? (vMeta?.w ?? it.video_width) : it.image_width
          const h = kind === 'video' ? (vMeta?.h ?? it.video_height) : it.image_height
          const wh = w && h ? `${w}×${h}` : null
          const sizeResolved = formatFileSize((vSize ?? it.file_size) ?? null)
          const durZh = kind === 'video' || kind === 'audio'
            ? formatDurationZh((vMeta?.d ? vMeta.d * 1000 : it.duration_ms) ?? null)
            : null
          const fmt = (s?: string | null): string | null => {
            if (!s) return null
            const d = new Date(s)
            if (isNaN(d.getTime())) return s
            const y = d.getFullYear()
            const m = String(d.getMonth() + 1).padStart(2, '0')
            const day = String(d.getDate()).padStart(2, '0')
            const hh = String(d.getHours()).padStart(2, '0')
            const mm = String(d.getMinutes()).padStart(2, '0')
            return `${y}-${m}-${day} ${hh}:${mm}`
          }
          const ts = fmt(it.created_at)
          return (
            <div className="lightbox-meta lightbox-left">
              <div className="lightbox-title">详情</div>
              <div className="lightbox-row"><span className="muted">类型：</span><span className="pill">{MEDIA_KIND_LABELS[mediaKindOf(it.file_type, it.media_kind)]} · {it.file_type || '未知'}</span></div>
              {wh && <div className="lightbox-row"><span className="muted">尺寸：</span><span className="pill">{wh}</span></div>}
              {sizeResolved && <div className="lightbox-row"><span className="muted">大小：</span><span className="pill">{sizeResolved}</span></div>}
              {durZh && <div className="lightbox-row"><span className="muted">时长：</span><span className="pill">{durZh}</span></div>}
              {ts && (
                <div className="lightbox-row"><span className="muted">时间：</span><span className="pill">{ts}</span></div>
              )}
            </div>
          )
        })()}
        rightAside={(() => {
          if (selectedIndex === null) return null
          const it = items[selectedIndex]
          if (!it) return null
          const onOpenInSystem = () => { void openInSystem(it.file_path || '') }
          const displayTitle = stripMediaExtension(it.title || '')
          return (
            <div className="lightbox-meta lightbox-right">
              <div className="lightbox-title">{displayTitle}</div>
              <div className="lightbox-row">
                <button className="pill pill-dark clickable" onClick={(e) => { e.stopPropagation(); onOpenInSystem() }}>
                  用系统工具打开
                </button>
                <a
                  className="pill pill-dark clickable"
                  style={{ marginLeft: 8 }}
                  href={it.file_path}
                  target="_blank"
                  rel="noreferrer"
                  onClick={(e) => {
                    // 仅放行 http(s) 与同源相对路径，拦截 javascript: 等协议注入
                    if (!/^(https?:\/\/|\/)/.test(it.file_path || '')) e.preventDefault()
                  }}
                >
                  在浏览器打开原文件
                </a>
              </div>
              {selectMode && onLocateRequest && (
                <div className="lightbox-row">
                  <button className="pill pill-accent clickable" onClick={(e) => { e.stopPropagation(); setSelectedIndex(null); onLocateRequest(it.id) }}>
                    定位到最新排序
                  </button>
                </div>
              )}
              <div className="lightbox-row"><span className="muted">模特：</span>{it.models.length === 0 ? (<span className="muted">无</span>) : it.models.map(m => (
                <button key={m.id} className="pill pill-dark clickable" onClick={() => { onModelClick && onModelClick(m.id); setSelectedIndex(null) }} title={`按模特筛选：${m.name}`}>
                  {m.name}{m.type ? ` · ${m.type}` : ''}
                </button>
              ))}</div>
              <div className="lightbox-row"><span className="muted">标签：</span>{it.tags.length === 0 ? (<span className="muted">无</span>) : it.tags.map(t => (
                <button key={t.id} className="pill pill-dark clickable" onClick={() => { onTagClick && onTagClick(t.id); setSelectedIndex(null) }} title={`按标签筛选：${t.name}`}>
                  {t.name}
                </button>
              ))}</div>
            </div>
          )
        })()}
      >
        {selectedIndex !== null && items[selectedIndex] && (
          (() => {
            const it = items[selectedIndex]
            const kind = mediaKindOf(it.file_type, it.media_kind)
            const src = it.file_path || ''
            const onVideoMeta = (e: React.SyntheticEvent<HTMLVideoElement>) => {
              const el = e.currentTarget
              const w = el.videoWidth || 0
              const h = el.videoHeight || 0
              const d = isFinite(el.duration) && el.duration > 0 ? Math.round(el.duration) : null
              if ((w > 0 && h > 0) || (d && d > 0)) setVMeta({ w, h, d })
            }
            const onAudioMeta = (e: React.SyntheticEvent<HTMLAudioElement>) => {
              const el = e.currentTarget
              const d = isFinite(el.duration) && el.duration > 0 ? Math.round(el.duration) : null
              if (d) setVMeta({ w: 0, h: 0, d })
            }
            if (kind === 'video') {
              // 高度预算与灯箱包裹层共用同一个 CSS 变量：VideoPlayer 会从它减去控件高度，
              // 写死 90vh（组件默认）会让竖屏视频把两行播放控件顶到胶片条底下。
              return <VideoPlayer src={src} onLoadedMetadata={onVideoMeta} autoplay initialVolume={0.08} style={{ maxHeight: 'var(--lb-video-max, 74vh)' }} />
            }
            if (kind === 'audio') {
              return (
                <AudioPlayer
                  src={src}
                  poster={coverUrl(it)}
                  title={stripMediaExtension(it.title)}
                  autoplay
                  initialVolume={0.08}
                  onLoadedMetadata={onAudioMeta}
                />
              )
            }
            return <ZoomableImage src={it.file_path} alt={it.title} resetKey={it.id} />
          })()
        )}
      </Lightbox>
      <TypePicker
        open={typePickerOpen}
        onClose={() => setTypePickerOpen(false)}
        onApply={(kind) => { void applyBulkMediaKind(kind) }}
      />
      <ModelPicker
        open={modelPickerOpen}
        onClose={() => setModelPickerOpen(false)}
        onApply={(model) => { void applyBulkModel(model) }}
      />
      <TagPicker
        open={pickerOpen.type !== null}
        title={pickerOpen.type === 'add' ? '批量添加标签' : '批量移除标签'}
        mode={pickerOpen.type === 'remove' ? 'remove' : 'add'}
        onClose={() => setPickerOpen({ type:null })}
        onApply={async (tagIdsSel: string[]) => {
          const ids = Array.from(selectedIds)
          if (ids.length === 0 || tagIdsSel.length === 0) { setPickerOpen({ type:null }); return }
          try {
            if (pickerOpen.type === 'add') {
              await bulkAddTags(ids, tagIdsSel)
              setItems(prev => prev.map(it => {
                if (!selectedIds.has(it.id)) return it
                const exist = new Set(it.tags.map(t => t.id))
                const newTags = [...it.tags]
                tagIdsSel.forEach(tid => {
                  if (!exist.has(tid)) {
                    const meta = tagMeta.get(tid)
                    newTags.push({ id: tid, name: meta?.name || tid, category_name: meta?.category_name })
                  }
                })
                return { ...it, tags: newTags }
              }))
            } else {
              await bulkRemoveTags(ids, tagIdsSel)
              setItems(prev => prev.map(it => {
                if (!selectedIds.has(it.id)) return it
                const tset = new Set(tagIdsSel)
                return { ...it, tags: it.tags.filter(t => !tset.has(t.id)) }
              }))
            }
          } catch {}
          setPickerOpen({ type:null })
        }}
      />
    </div>
  )
}
