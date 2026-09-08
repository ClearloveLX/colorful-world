import { useEffect, useMemo, useRef, useState } from 'react'
import { fetchModels } from '../api'
import type { Model } from '../types'

type Props = {
  open: boolean
  onClose: () => void
  onApply: (model: Model) => void
  title?: string
}

export default function ModelPicker({ open, onClose, onApply, title }: Props) {
  const [models, setModels] = useState<Model[]>([])
  const [search, setSearch] = useState('')
  const [selected, setSelected] = useState<Model | null>(null)
  const searchRef = useRef<HTMLInputElement | null>(null)
  const lastFocusedRef = useRef<HTMLElement | null>(null)

  useEffect(() => {
    if (!open) return
    fetchModels().then(setModels).catch(() => setModels([]))
    setSelected(null)
    setSearch('')
  }, [open])

  useEffect(() => {
    if (!open) return
    lastFocusedRef.current = document.activeElement as HTMLElement | null
    const raf = requestAnimationFrame(() => searchRef.current?.focus())
    return () => {
      cancelAnimationFrame(raf)
      lastFocusedRef.current?.focus?.()
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open, onClose])

  const groups = useMemo(() => {
    const g: Record<string, Model[]> = {}
    const q = search.trim().toLowerCase()
    models.forEach(m => {
      const key = m.type || '未分类'
      if (!q || `${m.name}${m.type ?? ''}`.toLowerCase().includes(q)) {
        if (!g[key]) g[key] = []
        g[key].push(m)
      }
    })
    return g
  }, [models, search])

  if (!open) return null

  return (
    <div className="lightbox-backdrop" onClick={onClose}>
      <div
        className="lightbox-body anim-in dialog-panel tag-picker-panel"
        role="dialog"
        aria-modal="true"
        aria-label={title || '批量更改模特'}
        onClick={e => e.stopPropagation()}
      >
        <div className="dialog-header tag-picker-header">
          <div className="dialog-title">{title || '批量更改模特'}</div>
          <div className="dialog-actions">
            <button
              className="tool-btn primary"
              onClick={() => { if (selected) onApply(selected) }}
              disabled={!selected}
            >
              应用
            </button>
            <button className="tool-btn" onClick={onClose}>关闭</button>
          </div>
        </div>
        <input
          ref={searchRef}
          className="search-input"
          placeholder="搜索模特"
          aria-label="搜索模特"
          value={search}
          onChange={e => setSearch(e.target.value)}
        />
        <div className="tag-picker-body">
          {Object.entries(groups).map(([key, list]) => (
            <div key={key}>
              <div className="section-title">{key}（{list.length}）</div>
              <div className="tag-picker-tags">
                {list.map(m => {
                  const isSel = selected?.id === m.id
                  const choose = () => setSelected(isSel ? null : m)
                  return (
                    <button
                      key={m.id}
                      type="button"
                      className={`tag-chip${isSel ? ' selected' : ''}`}
                      onClick={choose}
                      aria-pressed={isSel}
                      title={`更改为模特：${m.name}`}
                    >
                      {m.preview_image_path ? (
                        <img src={m.preview_image_path} alt="" width={18} height={18} style={{ borderRadius: '50%', objectFit: 'cover' }} />
                      ) : null}
                      <span>{m.name}</span>
                      {isSel && <span className="tag-picker-check">✓</span>}
                    </button>
                  )
                })}
              </div>
            </div>
          ))}
          {models.length === 0 && (
            <div className="muted" style={{ padding: '12px 4px' }}>暂无模特</div>
          )}
        </div>
        <p className="muted" style={{ margin: '8px 4px 0' }}>
          将更新所选文件的模特关联，并把文件移动到新模特的文件夹；当前按单个模特筛选时只处理该模特下的文件。
        </p>
      </div>
    </div>
  )
}
