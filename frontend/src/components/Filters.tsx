import { useEffect, useMemo, useState } from 'react'
import { fetchModels, fetchTags, recalcTagCounts } from '../api'
import type { Model, Tag } from '../types'
import WhaleMark from './WhaleMark'
import { toggleGroupOpen } from '../utils/toggleGroupOpen'

type Props = {
  selectedModels: string[]
  selectedTags: string[]
  excludedTags: string[]
  strict: boolean
  editMode: boolean
  onChange: (models: string[], tags: string[], excludedTags: string[], strict: boolean) => void
  trueRandomCacheEnabled: boolean
  trueRandomCacheCount: number
  settingsBusy: boolean
  settingsHint: string
  onToggleTrueRandomCache: (enabled: boolean) => void
  onClearTrueRandomCache: () => void
}

export default function Filters({
  selectedModels,
  selectedTags,
  excludedTags,
  strict,
  editMode,
  onChange,
  trueRandomCacheEnabled,
  trueRandomCacheCount,
  settingsBusy,
  settingsHint,
  onToggleTrueRandomCache,
  onClearTrueRandomCache,
}: Props) {
  const [models, setModels] = useState<Model[]>([])
  const [tags, setTags] = useState<Tag[]>([])
  const [refreshingTags, setRefreshingTags] = useState(false)
  const [refreshingModels, setRefreshingModels] = useState(false)
  const [modelSearch, setModelSearch] = useState('')
  const [tagSearch, setTagSearch] = useState('')

  const [modelOpenGroups, setModelOpenGroups] = useState<Record<string, boolean>>({})
  const [tagOpenGroups, setTagOpenGroups] = useState<Record<string, boolean>>({})
  const [sectionOpen, setSectionOpen] = useState<{ system: boolean; selected: boolean; models: boolean; tags: boolean }>({ system: false, selected: true, models: true, tags: true })

  useEffect(() => {
    fetchModels().then(setModels)
    fetchTags().then(setTags)
    const onModelsChanged = () => {
      fetchModels().then(setModels)
    }
    window.addEventListener('cw:models-changed', onModelsChanged)
    return () => window.removeEventListener('cw:models-changed', onModelsChanged)
  }, [])

  const modelGroups = useMemo(() => {
    const groups: Record<string, Model[]> = {}
    models.forEach(m => {
      const key = m.type || '未分类'
      if (!groups[key]) groups[key] = []
      groups[key].push(m)
    })
    return groups
  }, [models])

  const tagGroups = useMemo(() => {
    const groups: Record<string, Tag[]> = {}
    tags.forEach(t => {
      const key = t.category_name || '未分类'
      if (!groups[key]) groups[key] = []
      groups[key].push(t)
    })
    return groups
  }, [tags])

  const toggle = (arr: string[], id: string) => {
    const s = new Set(arr)
    if (s.has(id)) s.delete(id)
    else s.add(id)
    return Array.from(s)
  }
  const [btnBurst, setBtnBurst] = useState<{ id: string; type: 'in' | 'ex'; key: number } | null>(null)
  const fireBurst = (id: string, type: 'in' | 'ex') => {
    setBtnBurst({ id, type, key: Date.now() })
    window.setTimeout(() => {
      setBtnBurst(cur => (cur && cur.id === id && cur.type === type ? null : cur))
    }, 460)
  }
  const applyInclude = (id: string) => {
    const nextInclude = toggle(selectedTags, id)
    const nextExclude = excludedTags.filter(t => t !== id)
    fireBurst(id, 'in')
    onChange(selectedModels, nextInclude, nextExclude, strict)
  }
  const applyExclude = (id: string) => {
    const nextExclude = toggle(excludedTags, id)
    const nextInclude = selectedTags.filter(t => t !== id)
    fireBurst(id, 'ex')
    onChange(selectedModels, nextInclude, nextExclude, strict)
  }

  const filteredModelsByGroup = useMemo(() => {
    const q = modelSearch.trim().toLowerCase()
    const entries = Object.entries(modelGroups)
    if (!q) return entries
    return entries.map(([g, list]) => [g, list.filter(m => `${m.name}${m.type ?? ''}`.toLowerCase().includes(q))] as [string, Model[]])
  }, [modelGroups, modelSearch])

  const filteredTagsByGroup = useMemo(() => {
    const q = tagSearch.trim().toLowerCase()
    const entries = Object.entries(tagGroups)
    if (!q) return entries
    return entries.map(([g, list]) => [g, list.filter(t => `${t.name}${t.category_name ?? ''}`.toLowerCase().includes(q))] as [string, Tag[]])
  }, [tagGroups, tagSearch])
  const refreshTags = async () => {
    setRefreshingTags(true)
    try {
      // 先全量重算计数(纠正增量维护漂移),再拉取最新列表
      await recalcTagCounts().catch(() => undefined)
      setTags(await fetchTags())
    } finally {
      setRefreshingTags(false)
    }
  }
  const refreshModels = () => {
    setRefreshingModels(true)
    fetchModels().then(setModels).finally(() => setRefreshingModels(false))
  }
  return (
    <div className="sidebar">
      <div className="sidebar-curation-head">
        <WhaleMark className="sidebar-brand-mark" />
        <div className="sidebar-brand-copy">
          <span className="sidebar-brand-eyebrow">COLORFULWORLD</span>
          <div className="sidebar-title">媒体图库</div>
        </div>
      </div>
      {(() => {
        const modelMeta = new Map(models.map(m => [m.id, m]))
        const tagMeta = new Map(tags.map(t => [t.id, t]))
        const total = selectedModels.length + selectedTags.length + excludedTags.length
        if (total === 0) return null
        return (
          <section className="filter-section-card filter-section-card-emphasis" style={{ marginBottom: 12 }}>
            <button
              type="button"
              className="section-header"
              aria-expanded={sectionOpen.selected}
              onClick={() => setSectionOpen(s => ({ ...s, selected: !s.selected }))}
            >
              <span className="section-name">已选</span>
              <span className="section-header-side">
                <span className={`caret${sectionOpen.selected ? ' open' : ''}`} />
                <span className="badge-count">{total}</span>
              </span>
            </button>
            {sectionOpen.selected && (
              <div style={{ display:'grid', gap:8, marginTop:8 }}>
                {selectedModels.length > 0 && (
                  <div>
                    <div className="section-title" style={{ margin: '0 0 6px' }}>模特</div>
                    <div className="chips">
                      {selectedModels.map(id => {
                        const m = modelMeta.get(id)
                        return (
                          <button
                            key={`sel-m-${id}`}
                            className="chip selected"
                            onClick={() => onChange(selectedModels.filter(x => x !== id), selectedTags, excludedTags, strict)}
                            title="移除该模特"
                          >
                            {m?.preview_image_path ? (
                              <img src={m.preview_image_path} alt={m?.name || id} width={20} height={20} style={{ borderRadius: '50%', objectFit: 'cover' }} />
                            ) : (
                              <div style={{ width: 20, height: 20, borderRadius: '50%', background: '#161617', color: '#fff', display: 'grid', placeItems: 'center', fontSize: 12 }}>{(m?.name || id)[0]}</div>
                            )}
                            <span>{m?.name || id}</span>
                            <span aria-hidden="true">×</span>
                          </button>
                        )
                      })}
                      <button className="tool-btn" onClick={() => onChange([], selectedTags, excludedTags, strict)}>清空模特</button>
                    </div>
                  </div>
                )}
                {selectedTags.length > 0 && (
                  <div>
                    <div className="section-title" style={{ margin: '0 0 6px' }}>包含标签</div>
                    <div className="chips">
                      {selectedTags.map(id => {
                        const t = tagMeta.get(id)
                        return (
                          <button
                            key={`sel-t-${id}`}
                            className="tag-chip selected"
                            onClick={() => onChange(selectedModels, selectedTags.filter(x => x !== id), excludedTags, strict)}
                            title="移除该标签"
                          >
                            {t?.preview_image_path ? (
                              <img
                                className="tag-avatar"
                                src={t.preview_image_path}
                                alt=""
                                onError={e => { e.currentTarget.style.display = 'none' }}
                              />
                            ) : null}
                            <span>{t?.name || id}</span>
                            <span aria-hidden="true">×</span>
                          </button>
                        )
                      })}
                      <button className="tool-btn" onClick={() => onChange(selectedModels, [], excludedTags, strict)}>清空包含</button>
                    </div>
                  </div>
                )}
                {excludedTags.length > 0 && (
                  <div>
                    <div className="section-title" style={{ margin: '0 0 6px' }}>排除标签</div>
                    <div className="chips">
                      {excludedTags.map(id => {
                        const t = tagMeta.get(id)
                        return (
                          <button
                            key={`sel-et-${id}`}
                            className="tag-chip exclude"
                            onClick={() => onChange(selectedModels, selectedTags, excludedTags.filter(x => x !== id), strict)}
                            title="移除该排除"
                          >
                            {t?.preview_image_path ? (
                              <img
                                className="tag-avatar"
                                src={t.preview_image_path}
                                alt=""
                                onError={e => { e.currentTarget.style.display = 'none' }}
                              />
                            ) : null}
                            <span>{t?.name || id}</span>
                            <span aria-hidden="true">×</span>
                          </button>
                        )
                      })}
                      <button className="tool-btn" onClick={() => onChange(selectedModels, selectedTags, [], strict)}>清空排除</button>
                    </div>
                  </div>
                )}
                <div>
                  <button className="tool-btn" onClick={() => onChange([], [], [], strict)}>清空全部</button>
                </div>
              </div>
            )}
          </section>
        )
      })()}
      <section className="filter-section-card" style={{ marginBottom: 12 }}>
        <div className="section-header-row">
          <button
            type="button"
            className="section-header"
            aria-expanded={sectionOpen.models}
            onClick={() => setSectionOpen(s => ({ ...s, models: !s.models }))}
          >
            <span className="section-name">模特</span>
            <span className="section-header-side">
              <span className={`caret${sectionOpen.models ? ' open' : ''}`} />
              <span className="badge-count">{models.length}</span>
            </span>
          </button>
          <button
            className={`refresh-btn${refreshingModels ? ' spinning' : ''}`}
            title="刷新模特计数"
            aria-label="刷新模特"
            onClick={(e) => { e.stopPropagation(); e.currentTarget.blur(); refreshModels(); }}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <path d="M17.65 6.35C16.2 4.9 14.21 4 12 4c-4.42 0-7.99 3.58-8 8s3.57 8 8 8c3.73 0 6.84-2.55 7.73-6h-2.08c-.82 2.33-3.04 4-5.65 4-3.31 0-6-2.69-6-6s2.69-6 6-6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z" />
            </svg>
          </button>
        </div>
        {sectionOpen.models && (
          <>
            <input className="search-input" value={modelSearch} onChange={e => setModelSearch(e.target.value)} placeholder="搜索模特或类型" />
            <div style={{ display: 'grid', gap: 8 }}>
              {filteredModelsByGroup.map(([group, list]) => (
                <div key={`model-group-${group}`}>
                  <button
                    type="button"
                    className="group-header"
                    onClick={() => setModelOpenGroups(s => ({ ...s, [group]: toggleGroupOpen(s[group]) }))}
                    aria-expanded={modelOpenGroups[group] !== false}
                  >
                    <span className="group-name">{group}</span>
                    <span className="section-header-side">
                      <span className={`caret${(modelOpenGroups[group] !== false) ? ' open' : ''}`} />
                      <span className="badge-count">{list.length}</span>
                    </span>
                  </button>
                  {modelOpenGroups[group] !== false && (
                    <div className="chips" style={{ marginTop: 6 }}>
                      {list.map(m => (
                        <button
                          key={m.id}
                          className={`chip${selectedModels.includes(m.id) ? ' selected' : ''}`}
                          onClick={() => onChange(toggle(selectedModels, m.id), selectedTags, excludedTags, strict)}
                          title={`按模特筛选：${m.name}`}
                        >
                          {m.preview_image_path ? (
                            <img src={m.preview_image_path} alt={m.name} width={20} height={20} style={{ borderRadius: '50%', objectFit: 'cover' }} />
                          ) : (
                            <div style={{ width: 20, height: 20, borderRadius: '50%', background: '#161617', color: '#fff', display: 'grid', placeItems: 'center', fontSize: 12 }}>{m.name[0]}</div>
                          )}
                          <span>{m.name} <span className="file-count">({m.file_count ?? 0})</span></span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </>
        )}
      </section>
      <section className="filter-section-card" style={{ marginBottom: 12 }}>
        <div className="section-header-row">
          <button
            type="button"
            className="section-header"
            aria-expanded={sectionOpen.tags}
            onClick={() => setSectionOpen(s => ({ ...s, tags: !s.tags }))}
          >
            <span className="section-name">标签</span>
            <span className="section-header-side">
              <span className={`caret${sectionOpen.tags ? ' open' : ''}`} />
              <span className="badge-count">{tags.length}</span>
            </span>
          </button>
          <button
            className={`refresh-btn${refreshingTags ? ' spinning' : ''}`}
            title="刷新标签计数"
            aria-label="刷新标签"
            onClick={(e) => { e.stopPropagation(); e.currentTarget.blur(); refreshTags(); }}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <path d="M17.65 6.35C16.2 4.9 14.21 4 12 4c-4.42 0-7.99 3.58-8 8s3.57 8 8 8c3.73 0 6.84-2.55 7.73-6h-2.08c-.82 2.33-3.04 4-5.65 4-3.31 0-6-2.69-6-6s2.69-6 6-6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z" />
            </svg>
          </button>
        </div>
        {sectionOpen.tags && (
          <>
            <input className="search-input" value={tagSearch} onChange={e => setTagSearch(e.target.value)} placeholder="搜索标签" />
            <div style={{ display:'flex', gap:8, flexWrap:'wrap', margin: '8px 0 4px' }}>
              <span className="muted">包含 {selectedTags.length} · 排除 {excludedTags.length}</span>
            </div>
            <div style={{ display: 'grid', gap: 8 }}>
              {filteredTagsByGroup.map(([group, list]) => (
                <div key={group}>
                  <button
                    type="button"
                    className="group-header"
                    onClick={() => setTagOpenGroups(s => ({ ...s, [group]: toggleGroupOpen(s[group]) }))}
                    aria-expanded={tagOpenGroups[group] !== false}
                  >
                    <span className="group-name">{group}</span>
                    <span className="section-header-side">
                      <span className={`caret${(tagOpenGroups[group] !== false) ? ' open' : ''}`} />
                      <span className="badge-count">{list.length}</span>
                    </span>
                  </button>
                  {tagOpenGroups[group] !== false && (
                    <div className="chips" style={{ marginTop: 6 }}>
                      {list.map(t => (
                        <span
                          key={t.id}
                          className={`tag-chip${selectedTags.includes(t.id) ? ' selected' : ''}${excludedTags.includes(t.id) ? ' exclude' : ''}`}
                        >
                          <button
                            className={`tag-action-btn include-btn${selectedTags.includes(t.id) ? ' active' : ''}${btnBurst?.id === t.id && btnBurst.type === 'in' ? ' burst' : ''}`}
                            onClick={(e) => { e.stopPropagation(); e.currentTarget.blur(); applyInclude(t.id); }}
                            title="包含"
                          ><span className="tag-action-glyph">+</span></button>
                          {/* 整条标签就是「包含」开关：原先只有左右两个 18px 小圆点可点，
                              触屏上更是完全够不到 —— 点名字没反应是最费解的交互 */}
                          <button
                            type="button"
                            className="tag-chip-main"
                            onClick={(e) => { e.currentTarget.blur(); applyInclude(t.id); }}
                            title={selectedTags.includes(t.id) ? `取消包含「${t.name}」` : `按标签筛选：${t.name}`}
                            aria-pressed={selectedTags.includes(t.id)}
                          >
                            {t.preview_image_path ? (
                              <img
                                className="tag-avatar"
                                src={t.preview_image_path}
                                alt=""
                                loading="lazy"
                                onError={e => { e.currentTarget.style.display = 'none' }}
                              />
                            ) : null}
                            <span>{t.name} <span className="file-count">({t.file_count ?? 0})</span></span>
                          </button>
                          <button
                            className={`tag-action-btn exclude-btn${excludedTags.includes(t.id) ? ' active' : ''}${btnBurst?.id === t.id && btnBurst.type === 'ex' ? ' burst' : ''}`}
                            onClick={(e) => { e.stopPropagation(); e.currentTarget.blur(); applyExclude(t.id); }}
                            title="排除"
                          ><span className="tag-action-glyph">−</span></button>
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </>
        )}
      </section>

      {editMode && (
        <section className="filter-section-card" style={{ marginBottom: 12 }}>
          <button
            type="button"
            className="section-header"
            aria-expanded={sectionOpen.system}
            onClick={() => setSectionOpen(s => ({ ...s, system: !s.system }))}
          >
            <span className="section-name">系统设置</span>
            <span className="section-header-side">
              <span className={`caret${sectionOpen.system ? ' open' : ''}`} />
              <span className="badge-count">{trueRandomCacheCount}</span>
            </span>
          </button>
          {sectionOpen.system && (
            <div className="system-settings-panel">
              <div className="system-setting-row">
                <div>
                  <div className="system-setting-title">真随机缓存</div>
                  <div className="muted">仅编辑模式下的真随机会自动排除历史缓存数据</div>
                </div>
                <label className={`switch${trueRandomCacheEnabled ? ' on' : ''}${settingsBusy ? ' disabled' : ''}`}>
                  <input
                    type="checkbox"
                    checked={trueRandomCacheEnabled}
                    disabled={settingsBusy}
                    onChange={e => onToggleTrueRandomCache(e.target.checked)}
                  />
                  <span className="switch-track"><span className="switch-thumb" /></span>
                </label>
              </div>
              <div className="system-setting-meta">
                <span className={`cache-state-pill${trueRandomCacheEnabled ? ' active' : ''}`}>
                  {trueRandomCacheEnabled ? '缓存过滤已启用' : '缓存过滤已停用'}
                </span>
                <span className="cache-state-pill">已缓存 {trueRandomCacheCount} 条</span>
              </div>
              <div className="system-setting-actions">
                <button className="tool-btn" disabled={settingsBusy} onClick={onClearTrueRandomCache}>清理全部缓存</button>
                {settingsHint && <span className="system-setting-hint">{settingsHint}</span>}
              </div>
            </div>
          )}
        </section>
      )}
    </div>
  )
}
