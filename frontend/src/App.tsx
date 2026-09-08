import { useCallback, useEffect, useRef, useState } from 'react'
import { validatePassword, fetchCurrentPassword, fetchTrueRandomCacheSettings, updateTrueRandomCacheSettings, clearTrueRandomCache } from './api'
import Filters from './components/Filters'
import MediaGrid from './components/MediaGrid'
import ParticleWhale from './components/ParticleWhale'
import DigitileWhale from './components/DigitileWhale'
import WhaleMark from './components/WhaleMark'
import AmbientCursor from './components/AmbientCursor'
import CommandBar from './components/CommandBar'
import { useMagnetic } from './hooks/useMagnetic'
import { scrollProgress } from './utils/motion'
import { getEffectsEnabled, setEffectsEnabled } from './utils/effects'
import type { MediaKind } from './types'
import { loadCardWidth, saveCardWidth } from './utils/cardWidth'

const RING_R = 21
const RING_C = 2 * Math.PI * RING_R

export default function App() {
  const [modelIds, setModelIds] = useState<string[]>([])
  const [tagIds, setTagIds] = useState<string[]>([])
  const [excludeTagIds, setExcludeTagIds] = useState<string[]>([])
  const [strict, setStrict] = useState<boolean>(true)
  const [minHeat, setMinHeat] = useState<number | undefined>()
  const [maxHeat, setMaxHeat] = useState<number | undefined>()
  const [order, setOrder] = useState<'random' | 'duration' | 'duration_asc' | 'recent' | 'recent_asc' | 'heat' | 'heat_asc'>('random')
  const [randomMode, setRandomMode] = useState<'random' | 'true_random'>('random')
  const [nameSearch, setNameSearch] = useState<string>('')
  const [mediaKind, setMediaKind] = useState<MediaKind | 'all'>('all')
  const [locked, setLocked] = useState<boolean>(true)
  const [code, setCode] = useState<string>('')
  const [error, setError] = useState<string>('')
  const [trueRandomCacheEnabled, setTrueRandomCacheEnabled] = useState(true)
  const [trueRandomCacheCount, setTrueRandomCacheCount] = useState(0)
  const [settingsBusy, setSettingsBusy] = useState(false)
  const [settingsHint, setSettingsHint] = useState('')
  const [editMode, setEditMode] = useState(false)
  const [cardWidth, setCardWidth] = useState<number>(() => loadCardWidth(window.localStorage))
  const [locateRequest, setLocateRequest] = useState<{ fileId: string } | null>(null)
  const [seed, setSeed] = useState<number>(() => {
    const d = new Date()
    const y = d.getFullYear()
    const m = d.getMonth() + 1
    const day = d.getDate()
    return y * 10000 + m * 100 + day
  })
  const [showTop, setShowTop] = useState(false)
  const [scrolled, setScrolled] = useState(false)
  const [effects, setEffects] = useState<boolean>(() => getEffectsEnabled())
  const [gridStats, setGridStats] = useState<{ loaded: number; hasMore: boolean; loading: boolean }>({ loaded: 0, hasMore: true, loading: false })
  const ringRef = useRef<SVGCircleElement | null>(null)
  const backTopRef = useMagnetic<HTMLButtonElement>(0.3, 110)
  const idleTimerRef = useRef<number | null>(null)
  const settingsHintTimerRef = useRef<number | null>(null)
  const loadTrueRandomSettings = useCallback(async () => {
    try {
      const r = await fetchTrueRandomCacheSettings()
      setTrueRandomCacheEnabled(r.enabled)
      setTrueRandomCacheCount(r.cached_count)
    } catch {}
  }, [])
  const handleCardWidthChange = useCallback((w: number) => {
    setCardWidth(w)
  }, [])
  const handleCardWidthSave = useCallback((w: number) => {
    saveCardWidth(w, window.localStorage)
  }, [])
  const flashSettingsHint = useCallback((text: string) => {
    setSettingsHint(text)
    if (settingsHintTimerRef.current) window.clearTimeout(settingsHintTimerRef.current)
    settingsHintTimerRef.current = window.setTimeout(() => setSettingsHint(''), 1800)
  }, [])
  useEffect(() => {
    let frame: number | null = null
    const apply = () => {
      frame = null
      const doc = document.documentElement
      const top = window.scrollY
      const p = scrollProgress(top, doc.scrollHeight, window.innerHeight)
      if (ringRef.current) {
        ringRef.current.style.strokeDashoffset = String(RING_C * (1 - p))
      }
      setShowTop(top > 600)
      setScrolled(top > 200)
    }
    const onScroll = () => {
      if (frame === null) frame = requestAnimationFrame(apply)
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll, { passive: true })
    apply()
    return () => {
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
      if (frame !== null) cancelAnimationFrame(frame)
    }
  }, [])
  const handleStatsChange = useCallback((s: { loaded: number; hasMore: boolean; loading: boolean }) => {
    setGridStats(prev => (
      prev.loaded === s.loaded && prev.hasMore === s.hasMore && prev.loading === s.loading ? prev : s
    ))
  }, [])
  const activeFilterCount = modelIds.length + tagIds.length + excludeTagIds.length
    + (minHeat !== undefined ? 1 : 0) + (maxHeat !== undefined ? 1 : 0)
    + (nameSearch.trim() ? 1 : 0) + (mediaKind !== 'all' ? 1 : 0)
  const resetFilters = useCallback(() => {
    setModelIds([])
    setTagIds([])
    setExcludeTagIds([])
    setMinHeat(undefined)
    setMaxHeat(undefined)
    setNameSearch('')
    setMediaKind('all')
    setStrict(true)
  }, [])
  useEffect(() => {
    if (locked) {
      if (idleTimerRef.current) {
        window.clearTimeout(idleTimerRef.current)
        idleTimerRef.current = null
      }
      return
    }
    const resetIdle = () => {
      if (idleTimerRef.current) window.clearTimeout(idleTimerRef.current)
      idleTimerRef.current = window.setTimeout(() => {
        setLocked(true)
        setCode('')
        setError('')
      }, 10 * 60 * 1000)
    }
    const onActivity = () => resetIdle()
    const events: Array<keyof WindowEventMap> = ['mousemove', 'mousedown', 'keydown', 'scroll', 'touchstart', 'wheel']
    events.forEach(evt => window.addEventListener(evt, onActivity, { passive: true }))
    resetIdle()
    return () => {
      if (idleTimerRef.current) {
        window.clearTimeout(idleTimerRef.current)
        idleTimerRef.current = null
      }
      events.forEach(evt => window.removeEventListener(evt, onActivity))
    }
  }, [locked])
  useEffect(() => {
    const applyFromUrl = () => {
      try {
        const params = new URLSearchParams(window.location.search)
        const mode = (params.get('mode') || '').toLowerCase()
        setEditMode(mode === 'edit')
      } catch {
        setEditMode(false)
      }
    }
    applyFromUrl()
    const onPop = () => applyFromUrl()
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])
  useEffect(() => {
    if (!editMode) return
    void loadTrueRandomSettings()
    const timer = window.setInterval(() => {
      void loadTrueRandomSettings()
    }, 15000)
    const onFocus = () => { void loadTrueRandomSettings() }
    window.addEventListener('focus', onFocus)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', onFocus)
      if (settingsHintTimerRef.current) {
        window.clearTimeout(settingsHintTimerRef.current)
        settingsHintTimerRef.current = null
      }
    }
  }, [editMode])
  const onToggleTrueRandomCache = async (enabled: boolean) => {
    if (settingsBusy) return
    setSettingsBusy(true)
    try {
      const r = await updateTrueRandomCacheSettings(enabled)
      setTrueRandomCacheEnabled(r.enabled)
      setTrueRandomCacheCount(r.cached_count)
      flashSettingsHint(r.enabled ? '真随机缓存已开启' : '真随机缓存已关闭')
    } catch {
      flashSettingsHint('设置保存失败')
    } finally {
      setSettingsBusy(false)
    }
  }
  const onClearTrueRandomCache = async () => {
    if (settingsBusy) return
    setSettingsBusy(true)
    try {
      const r = await clearTrueRandomCache()
      setTrueRandomCacheCount(r.cached_count)
      flashSettingsHint(`已清理 ${r.deleted} 条随机缓存`)
    } catch {
      flashSettingsHint('清理缓存失败')
    } finally {
      setSettingsBusy(false)
    }
  }
  const handleLocateRequest = useCallback((fileId: string) => {
    setOrder('recent')
    setLocateRequest({ fileId })
  }, [])
  const handleLocateRequestClear = useCallback(() => {
    setLocateRequest(null)
  }, [])
  const onTagClick = useCallback((id: string) => {
    setTagIds(prev => {
      const s = new Set(prev)
      s.add(id)
      return Array.from(s)
    })
    setExcludeTagIds(prev => prev.filter(x => x !== id))
  }, [])
  const onModelClick = useCallback((id: string) => {
    setModelIds([id])
  }, [])
  const onSubmit = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    setError('')
    const s = code.trim()
    if (!s) { setError(''); return }
    try {
      const r = await validatePassword(s)
      if (r.ok) { setLocked(false); setCode(''); return }
      setError('密码错误或已过期')
    } catch {
      setError('请求失败，请稍后重试')
    }
  }
  useEffect(() => {
    if (!locked) return
    // 预取访问码写入 localStorage 供用户查看；输入框始终由用户手动输入，不自动填充（必需功能，用户指定不可移除）
    ;(async () => {
      try {
        const r = await fetchCurrentPassword()
        const v = String(r.code || '')
        try {
          window.localStorage.setItem('cw_access_code', v)
        } catch {}
      } catch {}
    })()
  }, [locked])

  // 顶部加载进度线由 MediaGrid 依据真实数据请求驱动（见 MediaGrid 的 load-bar）

  return (
    <div className="app-layout">
      {locked && (
        <div className="lock-overlay">
          <ParticleWhale className="lock-whale" showWhale={false} opacity={0.9} />
          <DigitileWhale className="lock-digitile" spin={false} loose={1} />
          <div className="lock-scrim" />
          <form className="lock-card" onSubmit={onSubmit}>
            <div className="lock-brand">
              <WhaleMark className="lock-brand-mark" />
              <div className="lock-brand-copy">
                <div className="lock-eyebrow">COLORFULWORLD</div>
                <div className="lock-title">输入密码进入</div>
              </div>
            </div>
            <input
              className="lock-input"
              type="password"
              autoFocus
              aria-label="访问密码"
              autoComplete="off"
              value={code}
              onChange={e => setCode(e.target.value)}
              placeholder="请输入访问密码"
            />
            <div className="lock-actions">
              <button className="lock-btn" type="submit">进入</button>
            </div>
            {error && <div className="lock-error">{error}</div>}
          </form>
        </div>
      )}
      {!locked && (
        <>
          <ParticleWhale className="app-ambient-bg" showWhale={false} density={0} opacity={0.5} />
          <AmbientCursor />
          <aside className="app-sidebar-shell">
            <Filters
              selectedModels={modelIds}
              selectedTags={tagIds}
              excludedTags={excludeTagIds}
              strict={strict}
              editMode={editMode}
              onChange={(m, t, ex, s) => {
                setModelIds(m)
                setTagIds(t)
                setExcludeTagIds(ex)
                setStrict(s)
              }}
              trueRandomCacheEnabled={trueRandomCacheEnabled}
              trueRandomCacheCount={trueRandomCacheCount}
              settingsBusy={settingsBusy}
              settingsHint={settingsHint}
              onToggleTrueRandomCache={onToggleTrueRandomCache}
              onClearTrueRandomCache={onClearTrueRandomCache}
            />
          </aside>
          <main className="app-main-shell">
            <CommandBar
              scrolled={scrolled}
              mediaKind={mediaKind}
              onMediaKindChange={setMediaKind}
              order={order}
              randomMode={randomMode}
              onOrderChange={setOrder}
              onRandomModeChange={setRandomMode}
              onRandomizeSeed={() => setSeed(Date.now() + Math.floor(Math.random()*1e9))}
              strict={strict}
              onStrictChange={setStrict}
              minHeat={minHeat}
              maxHeat={maxHeat}
              onHeatChange={(min, max) => {
                setMinHeat(min)
                setMaxHeat(max)
              }}
              cardWidth={cardWidth}
              onCardWidthChange={handleCardWidthChange}
              onCardWidthSave={handleCardWidthSave}
              nameSearch={nameSearch}
              onNameSearchChange={setNameSearch}
              activeFilterCount={activeFilterCount}
              onResetFilters={resetFilters}
              effects={effects}
              onToggleEffects={() => { const next = !effects; setEffectsEnabled(next); setEffects(next) }}
              loadedCount={gridStats.loaded}
              hasMore={gridStats.hasMore}
              loading={gridStats.loading}
            />
            <MediaGrid
              modelIds={modelIds}
              tagIds={tagIds}
              excludeTagIds={excludeTagIds}
              strict={strict}
              minHeat={minHeat}
              maxHeat={maxHeat}
              order={order}
              randomMode={randomMode}
              trueRandomCacheEnabled={trueRandomCacheEnabled}
              nameSearch={nameSearch}
              mediaKind={mediaKind}
              seed={seed}
              cardWidthTarget={cardWidth}
              locateRequest={locateRequest}
              onLocateRequest={handleLocateRequest}
              onLocateRequestClear={handleLocateRequestClear}
              onTagClick={onTagClick}
              onModelClick={onModelClick}
              onStatsChange={handleStatsChange}
            />
          </main>
          <button
            ref={backTopRef}
            className={`back-to-top${showTop ? ' show' : ''}`}
            aria-label="回到顶部"
            title="回到顶部"
            onClick={() => window.scrollTo({ top: 0, behavior: 'smooth' })}
          >
            <svg className="btt-ring" viewBox="0 0 46 46" aria-hidden="true">
              <circle className="btt-ring-track" cx="23" cy="23" r={RING_R} />
              <circle
                ref={ringRef}
                className="btt-ring-progress"
                cx="23"
                cy="23"
                r={RING_R}
                style={{ strokeDasharray: RING_C, strokeDashoffset: RING_C }}
              />
            </svg>
            <svg className="btt-arrow" width="22" height="22" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
              <path d="M12 5l-7 7h4v7h6v-7h4l-7-7z" fill="currentColor"/>
            </svg>
          </button>
        </>
      )}
    </div>
  )
}
