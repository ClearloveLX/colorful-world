import { memo, useEffect, useRef } from 'react'
import type { MediaKind } from '../types'
import { MEDIA_KIND_LABELS } from '../utils/format'
import { CARD_WIDTH_MAX, CARD_WIDTH_MIN, CARD_WIDTH_STEP } from '../utils/cardWidth'

export type SortOrder = 'random' | 'duration' | 'duration_asc' | 'recent' | 'recent_asc' | 'heat' | 'heat_asc'

type Props = {
  /** 页面已滚动（玻璃条加强） */
  scrolled: boolean
  mediaKind: MediaKind | 'all'
  onMediaKindChange: (kind: MediaKind | 'all') => void
  order: SortOrder
  randomMode: 'random' | 'true_random'
  onOrderChange: (order: SortOrder) => void
  onRandomModeChange: (mode: 'random' | 'true_random') => void
  onRandomizeSeed?: () => void
  strict: boolean
  onStrictChange: (strict: boolean) => void
  minHeat?: number
  maxHeat?: number
  onHeatChange?: (min?: number, max?: number) => void
  cardWidth: number
  onCardWidthChange: (width: number) => void
  onCardWidthSave: (width: number) => void
  /** 快速名称搜索 */
  nameSearch: string
  onNameSearchChange: (q: string) => void
  /** 特效总开关 */
  effects: boolean
  onToggleEffects: () => void
  /** 当前生效的筛选条数（用于「重置」按钮） */
  activeFilterCount: number
  onResetFilters: () => void
  /** 已加载到前端的卡片数 */
  loadedCount: number
  hasMore: boolean
  loading: boolean
}

const KINDS: Array<MediaKind | 'all'> = ['all', 'image', 'video', 'audio', 'unknown']

/**
 * 悬浮命令栏：**所有「视图 + 筛选」控件的唯一入口**
 * （媒体类型 / 排序 / 换一批 / 强关联 / 热度 / 名称搜索 / 卡片宽度 / 重置）。
 * 侧栏只保留内容选择（已选 / 模特 / 标签）。
 * 宽度不足时整体换行，不隐藏任何控件；实测高度写入 --cmdbar-h 供 sticky 偏移使用。
 */
function CommandBar({
  scrolled,
  mediaKind,
  onMediaKindChange,
  order,
  randomMode,
  onOrderChange,
  onRandomModeChange,
  onRandomizeSeed,
  strict,
  onStrictChange,
  minHeat,
  maxHeat,
  onHeatChange,
  cardWidth,
  onCardWidthChange,
  onCardWidthSave,
  nameSearch,
  onNameSearchChange,
  effects,
  onToggleEffects,
  activeFilterCount,
  onResetFilters,
  loadedCount,
  hasMore,
  loading,
}: Props) {
  const innerRef = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    const el = innerRef.current
    if (!el) return
    const apply = () => {
      const h = Math.ceil(el.getBoundingClientRect().height)
      document.documentElement.style.setProperty('--cmdbar-h', `${h}px`)
    }
    apply()
    const ro = new ResizeObserver(apply)
    ro.observe(el)
    window.addEventListener('resize', apply)
    return () => {
      ro.disconnect()
      window.removeEventListener('resize', apply)
    }
  }, [])

  return (
    <div className={`app-cmdbar${scrolled ? ' scrolled' : ''}`}>
      <div className="cmdbar-inner" ref={innerRef}>
        {/* ── 媒体类型 ── */}
        <div className="cmdbar-group">
          <div className="cmdbar-seg" role="group" aria-label="媒体类型">
            {KINDS.map(kind => (
              <button
                key={kind}
                type="button"
                className={`cmdbar-seg-btn${mediaKind === kind ? ' active' : ''}`}
                onClick={() => onMediaKindChange(kind)}
                title={`仅显示${MEDIA_KIND_LABELS[kind]}文件`}
              >
                {MEDIA_KIND_LABELS[kind]}
              </button>
            ))}
          </div>
        </div>

        <span className="cmdbar-divider" aria-hidden />

        {/* ── 排序 ── */}
        <div className="cmdbar-group">
          <div className="cmdbar-seg" role="group" aria-label="排序方式">
            <button
              className={`cmdbar-seg-btn${order === 'random' && randomMode === 'random' ? ' active' : ''}`}
              onClick={() => { onRandomModeChange('random'); onOrderChange('random') }}
              title="随机排序"
            >随机</button>
            <button
              className={`cmdbar-seg-btn${order === 'random' && randomMode === 'true_random' ? ' active' : ''}`}
              onClick={() => { onRandomModeChange('true_random'); onOrderChange('random'); onRandomizeSeed && onRandomizeSeed() }}
              title="真随机，每次不同"
            >真随机</button>
            <button
              className={`cmdbar-seg-btn${order.startsWith('duration') ? ' active' : ''}`}
              onClick={() => onOrderChange(order === 'duration' ? 'duration_asc' : 'duration')}
              title={order === 'duration_asc' ? '按时长升序，点击切换降序' : '按时长降序，点击切换升序'}
            >时长<i className="cmdbar-dir">{order === 'duration_asc' ? '↑' : '↓'}</i></button>
            <button
              className={`cmdbar-seg-btn${order.startsWith('recent') ? ' active' : ''}`}
              onClick={() => onOrderChange(order === 'recent' ? 'recent_asc' : 'recent')}
              title={order === 'recent_asc' ? '按时间升序（旧→新），点击切换降序' : '按时间降序（新→旧），点击切换升序'}
            >最新<i className="cmdbar-dir">{order === 'recent_asc' ? '↑' : '↓'}</i></button>
            <button
              className={`cmdbar-seg-btn${order.startsWith('heat') ? ' active' : ''}`}
              onClick={() => onOrderChange(order === 'heat' ? 'heat_asc' : 'heat')}
              title={order === 'heat_asc' ? '按热度升序（冷→热），点击切换降序' : '按热度降序（热→冷），点击切换升序'}
            >热度<i className="cmdbar-dir">{order === 'heat_asc' ? '↑' : '↓'}</i></button>
          </div>
          <button
            className="cmdbar-icon-btn"
            onClick={() => {
              onRandomModeChange('random')
              onOrderChange('random')
              onRandomizeSeed && onRandomizeSeed()
            }}
            title="换一批：重新随机排序"
            aria-label="换一批"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
              <path d="M16 3h5v5" /><path d="M4 20L21 3" /><path d="M21 16v5h-5" />
              <path d="M15 15l6 6" /><path d="M4 4l5 5" />
            </svg>
          </button>
        </div>

        <span className="cmdbar-divider" aria-hidden />

        {/* ── 筛选：强关联 + 热度 ── */}
        <div className="cmdbar-group">
          <button
            type="button"
            className={`cmdbar-toggle${strict ? ' active' : ''}`}
            onClick={() => onStrictChange(!strict)}
            aria-pressed={strict}
            title={strict ? '强关联：只显示同时命中所选模特与标签的文件' : '弱关联：任一条件命中即可'}
          >
            <span className="cmdbar-toggle-dot" aria-hidden />
            强关联
          </button>

          <span className="cmdbar-label" aria-hidden>热度</span>
          <div className="cmdbar-heat">
            <input
              type="number"
              inputMode="numeric"
              className="cmdbar-num"
              placeholder="最小"
              value={minHeat ?? ''}
              onChange={e => {
                const val = e.target.value ? parseInt(e.target.value, 10) : undefined
                onHeatChange && onHeatChange(val, maxHeat)
              }}
              aria-label="最小热度"
            />
            <span className="cmdbar-heat-dash" aria-hidden>–</span>
            <input
              type="number"
              inputMode="numeric"
              className="cmdbar-num"
              placeholder="最大"
              value={maxHeat ?? ''}
              onChange={e => {
                const val = e.target.value ? parseInt(e.target.value, 10) : undefined
                onHeatChange && onHeatChange(minHeat, val)
              }}
              aria-label="最大热度"
            />
          </div>
        </div>

        <span className="cmdbar-divider" aria-hidden />

        {/* ── 搜索 ── */}
        <label className="cmdbar-search">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden>
            <circle cx="11" cy="11" r="7" /><path d="M20 20l-3.5-3.5" />
          </svg>
          <input
            type="search"
            value={nameSearch}
            onChange={e => onNameSearchChange(e.target.value)}
            placeholder="搜索名称…"
            aria-label="按名称搜索"
          />
          {nameSearch && (
            <button
              type="button"
              className="cmdbar-search-clear"
              onClick={() => onNameSearchChange('')}
              aria-label="清空搜索"
              title="清空搜索"
            >×</button>
          )}
        </label>

        {/* ── 右侧：计数 / 密度 / 重置 ── */}
        <div className="cmdbar-group cmdbar-right">
          <div className="cmdbar-stat" title={hasMore ? '已加载的卡片数量' : '全部结果'}>
            <span className={`cmdbar-stat-value${loading ? ' is-loading' : ''}`} key={loadedCount}>
              {loadedCount}
            </span>
            <span className="cmdbar-stat-label">项</span>
          </div>

          <label className="cmdbar-density" title={`卡片宽度 ${cardWidth}px`}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
              <path d="M3 12h18" />
              <path d="M7 8l-4 4 4 4" />
              <path d="M17 8l4 4-4 4" />
            </svg>
            <input
              className="cmdbar-slider"
              type="range"
              min={CARD_WIDTH_MIN}
              max={CARD_WIDTH_MAX}
              step={CARD_WIDTH_STEP}
              value={cardWidth}
              onChange={e => onCardWidthChange(Number(e.target.value))}
              onPointerUp={e => onCardWidthSave(Number((e.target as HTMLInputElement).value))}
              onTouchEnd={e => onCardWidthSave(Number((e.target as HTMLInputElement).value))}
              onKeyUp={e => onCardWidthSave(Number((e.target as HTMLInputElement).value))}
              aria-label="卡片宽度"
            />
          </label>

          <button
            className={`cmdbar-effects${effects ? ' active' : ''}`}
            onClick={onToggleEffects}
            aria-pressed={effects}
            title={effects ? '特效已开启：点击关闭（3D 倾斜 / 光斑 / 氛围光晕 / 视频预览）' : '特效已关闭：点击开启'}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
              <path d="M12 3l1.7 4.6L18 9.3l-4.3 1.7L12 15.6l-1.7-4.6L6 9.3l4.3-1.7L12 3z" />
              <path d="M18.5 15.5l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8.8-2.2z" />
            </svg>
          </button>

          {activeFilterCount > 0 && (
            <button className="cmdbar-reset" onClick={onResetFilters} title="清空全部筛选条件">
              <span className="cmdbar-reset-dot" aria-hidden />
              重置 {activeFilterCount}
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

export default memo(CommandBar)
