import { memo, useEffect, useRef } from 'react'
import type { MediaKind } from '../types'
import { MEDIA_KIND_LABELS } from '../utils/format'
import { CARD_WIDTH_MAX, CARD_WIDTH_MIN, CARD_WIDTH_STEP } from '../utils/cardWidth'
import { DURATION_UNIT_LABELS, isDurationInputActive, type DurationUnit } from '../utils/durationFilter'
import { SIZE_UNIT_LABELS, isSizeInputActive, type SizeUnit } from '../utils/sizeFilter'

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
  /** 时长范围：输入框保存用户原始文本，单位只决定它被解释成秒还是分 */
  minDuration: string
  maxDuration: string
  durationUnit: DurationUnit
  onDurationChange: (min: string, max: string) => void
  onDurationUnitChange: (unit: DurationUnit) => void
  /** 文件大小范围：同样保存用户原始文本，单位只决定它被解释成 KB / MB / GB */
  minSize: string
  maxSize: string
  sizeUnit: SizeUnit
  onSizeChange: (min: string, max: string) => void
  onSizeUnitChange: (unit: SizeUnit) => void
  cardWidth: number
  onCardWidthChange: (width: number) => void
  onCardWidthSave: (width: number) => void
  /** 快速名称搜索（输入实时回显） */
  nameSearch: string
  onNameSearchChange: (q: string) => void
  /** 是否正处于「已停止输入、等待防抖提交」的窗口内 */
  searchPending?: boolean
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
 * （媒体类型 / 排序 / 换一批 / 强关联 / 热度 / 时长 / 大小 / 名称搜索 / 卡片宽度 / 重置）。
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
  minDuration,
  maxDuration,
  durationUnit,
  onDurationChange,
  onDurationUnitChange,
  minSize,
  maxSize,
  sizeUnit,
  onSizeChange,
  onSizeUnitChange,
  cardWidth,
  onCardWidthChange,
  onCardWidthSave,
  nameSearch,
  onNameSearchChange,
  searchPending,
  effects,
  onToggleEffects,
  activeFilterCount,
  onResetFilters,
  loadedCount,
  hasMore,
  loading,
}: Props) {
  const innerRef = useRef<HTMLDivElement | null>(null)
  /** 三个区间各自是否生效：只用来点亮色标，不参与筛选计算 */
  const heatActive = minHeat !== undefined || maxHeat !== undefined
  const durationActive = isDurationInputActive(minDuration, durationUnit) || isDurationInputActive(maxDuration, durationUnit)
  const sizeActive = isSizeInputActive(minSize, sizeUnit) || isSizeInputActive(maxSize, sizeUnit)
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

        {/* ── 筛选：强关联 ── */}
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
        </div>

        <span className="cmdbar-divider" aria-hidden />

        {/* ── 筛选：三个区间，一盒一个 ────────────────────────────────
            标签 / 一对输入框 / 单位全部装进同一个 `.cmdbar-range`：
            换行时整盒一起走，绝不会出现"标签留在这行、输入框被甩到下一行"。
            每盒有自己的色标（`--range-hue`）与左端竖条，聚焦时整盒高亮、
            标签同步变色 —— 手一落到格子里就能确认自己在改哪一项，
            这是「想填时长却填进了热度」的修复。 */}
        <div className="cmdbar-group cmdbar-ranges">
          <div
            className={`cmdbar-range${heatActive ? ' is-set' : ''}`}
            data-range="heat"
            title="热度区间：留空表示不限"
          >
            <span className="cmdbar-range-name cmdbar-label">热度</span>
            <div className="cmdbar-range-body">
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
                title="热度下限：留空表示不限"
              />
              <span className="cmdbar-range-dash" aria-hidden>–</span>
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
                title="热度上限：留空表示不限"
              />
              {heatActive && (
                <button
                  type="button"
                  className="cmdbar-range-clear"
                  onClick={() => onHeatChange && onHeatChange(undefined, undefined)}
                  aria-label="清空热度筛选"
                  title="清空热度筛选"
                >×</button>
              )}
            </div>
          </div>

          <div
            className={`cmdbar-range${durationActive ? ' is-set' : ''}`}
            data-range="duration"
            title="时长区间：留空表示不限"
          >
            <span className="cmdbar-range-name cmdbar-label">时长</span>
            <div className="cmdbar-range-body">
              <input
                type="text"
                inputMode="decimal"
                autoComplete="off"
                className="cmdbar-num"
                placeholder="最小"
                value={minDuration}
                onChange={e => onDurationChange(e.target.value, maxDuration)}
                aria-label={`最小时长（${DURATION_UNIT_LABELS[durationUnit]}）`}
                title="时长下限：留空表示不限；可填小数"
              />
              <span className="cmdbar-range-dash" aria-hidden>–</span>
              <input
                type="text"
                inputMode="decimal"
                autoComplete="off"
                className="cmdbar-num"
                placeholder="最大"
                value={maxDuration}
                onChange={e => onDurationChange(minDuration, e.target.value)}
                aria-label={`最大时长（${DURATION_UNIT_LABELS[durationUnit]}）`}
                title="时长上限：留空表示不限；可填小数"
              />
              <div className="cmdbar-seg cmdbar-unit" role="group" aria-label="时长单位">
                {(['sec', 'min'] as DurationUnit[]).map(u => (
                  <button
                    key={u}
                    type="button"
                    className={`cmdbar-seg-btn${durationUnit === u ? ' active' : ''}`}
                    onClick={() => onDurationUnitChange(u)}
                    aria-pressed={durationUnit === u}
                    title={`按${DURATION_UNIT_LABELS[u]}填写时长`}
                  >{DURATION_UNIT_LABELS[u]}</button>
                ))}
              </div>
              {durationActive && (
                <button
                  type="button"
                  className="cmdbar-range-clear"
                  onClick={() => onDurationChange('', '')}
                  aria-label="清空时长筛选"
                  title="清空时长筛选"
                >×</button>
              )}
            </div>
          </div>

          <div
            className={`cmdbar-range${sizeActive ? ' is-set' : ''}`}
            data-range="size"
            title="文件大小区间：留空表示不限"
          >
            <span className="cmdbar-range-name cmdbar-label">大小</span>
            <div className="cmdbar-range-body">
              <input
                type="text"
                inputMode="decimal"
                autoComplete="off"
                className="cmdbar-num"
                placeholder="最小"
                value={minSize}
                onChange={e => onSizeChange(e.target.value, maxSize)}
                aria-label={`最小文件大小（${SIZE_UNIT_LABELS[sizeUnit]}）`}
                title="大小下限：留空表示不限；可填小数"
              />
              <span className="cmdbar-range-dash" aria-hidden>–</span>
              <input
                type="text"
                inputMode="decimal"
                autoComplete="off"
                className="cmdbar-num"
                placeholder="最大"
                value={maxSize}
                onChange={e => onSizeChange(minSize, e.target.value)}
                aria-label={`最大文件大小（${SIZE_UNIT_LABELS[sizeUnit]}）`}
                title="大小上限：留空表示不限；可填小数"
              />
              <div className="cmdbar-seg cmdbar-unit" role="group" aria-label="文件大小单位">
                {(['kb', 'mb', 'gb'] as SizeUnit[]).map(u => (
                  <button
                    key={u}
                    type="button"
                    className={`cmdbar-seg-btn${sizeUnit === u ? ' active' : ''}`}
                    onClick={() => onSizeUnitChange(u)}
                    aria-pressed={sizeUnit === u}
                    title={`按 ${SIZE_UNIT_LABELS[u]} 填写文件大小`}
                  >{SIZE_UNIT_LABELS[u]}</button>
                ))}
              </div>
              {sizeActive && (
                <button
                  type="button"
                  className="cmdbar-range-clear"
                  onClick={() => onSizeChange('', '')}
                  aria-label="清空大小筛选"
                  title="清空大小筛选"
                >×</button>
              )}
            </div>
          </div>
        </div>

        <span className="cmdbar-divider" aria-hidden />

        {/* ── 搜索 ── */}
        <label className="cmdbar-search" title={searchPending ? '停止输入后自动搜索' : '按文件名搜索'}>
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden>
            <circle cx="11" cy="11" r="7" /><path d="M20 20l-3.5-3.5" />
          </svg>
          <input
            type="search"
            value={nameSearch}
            onChange={e => onNameSearchChange(e.target.value)}
            onKeyDown={e => {
              // Esc = 一键回到全量列表（搜索是最高频的操作，退出也必须一键）
              if (e.key === 'Escape' && nameSearch) {
                e.preventDefault()
                onNameSearchChange('')
              }
            }}
            placeholder="搜索文件名…"
            aria-label="按文件名搜索"
          />
          {searchPending && <span className="cmdbar-search-typing" aria-hidden />}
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
          <div className="cmdbar-stat" title={searchPending ? '停止输入后自动搜索' : hasMore ? '已加载的卡片数量' : '全部结果'}>
            {searchPending ? (
              <span className="cmdbar-stat-label is-searching">
                输入中
                <i className="cmdbar-typing-dots" aria-hidden><i /><i /><i /></i>
              </span>
            ) : (
              <>
                <span className={`cmdbar-stat-value${loading ? ' is-loading' : ''}`} key={loadedCount}>
                  {loadedCount}
                </span>
                <span className="cmdbar-stat-label">项</span>
              </>
            )}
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
