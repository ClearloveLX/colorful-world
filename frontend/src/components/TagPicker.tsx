import { useEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent } from 'react'
import { fetchTags } from '../api'
import type { Tag } from '../types'
import {
  applyLabel,
  filterTagGroups,
  flatTagIds,
  nextFocusIndex,
  onlyMatch,
  selectionSummary,
} from '../utils/tagPicker'

type Props = {
  open: boolean
  onClose: () => void
  onApply: (tagIds: string[]) => void
  title?: string
  /** 决定按钮与提示的动词：批量添加 / 批量移除 */
  mode?: 'add' | 'remove'
}

/**
 * 标签选择器（批量添加 / 移除标签）。
 *
 * 操作设计：
 * - 点一下 = 勾选，再点一下 = 取消；勾选结果立刻回显在右上角按钮上（`添加 3 个标签`）；
 * - 搜索框里 **回车**：只搜出一条时直接应用那一条（打标签最常见的路径），
 *   否则应用当前已勾选的；
 * - 列表里 ↑↓/←→ 移动、空格/回车勾选、Esc 关闭，全程不用鼠标；
 * - 关闭时把焦点还给打开它的那个按钮，键盘用户不会掉回页面顶端。
 */
export default function TagPicker({ open, onClose, onApply, title, mode = 'add' }: Props) {
  const [tags, setTags] = useState<Tag[]>([])
  const [search, setSearch] = useState('')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const searchRef = useRef<HTMLInputElement | null>(null)
  const panelRef = useRef<HTMLDivElement | null>(null)
  const chipRefs = useRef<Map<string, HTMLButtonElement>>(new Map())
  const lastFocusedRef = useRef<HTMLElement | null>(null)

  useEffect(() => {
    if (!open) return
    fetchTags().then(setTags).catch(() => setTags([]))
    setSelected(new Set())
    setSearch('')
  }, [open])

  // 打开时聚焦搜索框，关闭时归还焦点
  useEffect(() => {
    if (!open) return
    lastFocusedRef.current = document.activeElement as HTMLElement | null
    const raf = requestAnimationFrame(() => searchRef.current?.focus())
    return () => {
      cancelAnimationFrame(raf)
      lastFocusedRef.current?.focus?.()
    }
  }, [open])

  const groups = useMemo(() => filterTagGroups(tags, search), [tags, search])
  const visibleIds = useMemo(() => flatTagIds(groups), [groups])
  const selectedTags = useMemo(
    () => tags.filter(t => selected.has(t.id)).map(t => t.name),
    [tags, selected],
  )
  const single = useMemo(() => onlyMatch(groups), [groups])

  const apply = (ids: string[]) => {
    if (ids.length === 0) return
    onApply(ids)
  }

  const toggle = (id: string) => {
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const focusChip = (index: number) => {
    const id = visibleIds[index]
    if (!id) return
    const el = chipRefs.current.get(id)
    el?.focus()
    el?.scrollIntoView({ block: 'nearest' })
  }

  // 在标签网格里的方向键移动：上下左右都按视觉顺序走，首尾循环
  const moveFocus = (delta: number) => {
    const current = visibleIds.findIndex(id => chipRefs.current.get(id) === document.activeElement)
    const target = nextFocusIndex(current, delta, visibleIds.length)
    if (target >= 0) focusChip(target)
  }

  /** 模态对话框把 Tab 圈在自己里面，键盘用户不会掉到背后的页面 */
  const trapTab = (e: ReactKeyboardEvent) => {
    const panel = panelRef.current
    if (!panel) return
    const focusables = Array.from(
      panel.querySelectorAll<HTMLElement>('button:not(:disabled), input, [tabindex]:not([tabindex="-1"])'),
    ).filter(el => el.offsetParent !== null)
    if (focusables.length === 0) return
    const first = focusables[0]
    const last = focusables[focusables.length - 1]
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault()
      last.focus()
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault()
      first.focus()
    }
  }

  if (!open) return null

  return (
    <div className="lightbox-backdrop" onClick={onClose}>
      <div
        ref={panelRef}
        className="lightbox-body anim-in dialog-panel tag-picker-panel"
        role="dialog"
        aria-modal="true"
        aria-label={title || '选择标签'}
        onClick={e => e.stopPropagation()}
        onKeyDown={e => {
          if (e.key === 'Escape') {
            e.stopPropagation()
            onClose()
            return
          }
          // Ctrl/Cmd+Enter 随时应用，光标停留在搜索框里也不用先跳出去
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
            e.preventDefault()
            apply(Array.from(selected))
            return
          }
          // 搜索框里的左右键属于光标，不能被列表导航吃掉
          const typing = e.target === searchRef.current
          if (e.key === 'ArrowDown' || (e.key === 'ArrowRight' && !typing)) {
            e.preventDefault()
            moveFocus(1)
          } else if (e.key === 'ArrowUp' || (e.key === 'ArrowLeft' && !typing)) {
            e.preventDefault()
            moveFocus(-1)
          } else if (e.key === 'Tab') {
            trapTab(e)
          }
        }}
      >
        <div className="dialog-header tag-picker-header">
          <div className="dialog-title">
            {title || '选择标签'}
            {selected.size > 0 && (
              <span className="tag-picker-count" title={selectionSummary(selectedTags, 8)}>
                已选 {selected.size}
              </span>
            )}
          </div>
          <div className="dialog-actions">
            {selected.size > 0 && (
              <button className="tool-btn" onClick={() => setSelected(new Set())}>清空</button>
            )}
            <button
              className="tool-btn primary"
              onClick={() => apply(Array.from(selected))}
              disabled={selected.size === 0}
            >
              {applyLabel(mode, selected.size)}
            </button>
            <button className="tool-btn" onClick={onClose}>关闭</button>
          </div>
        </div>
        <input
          ref={searchRef}
          className="search-input"
          placeholder="搜索标签（回车直接应用唯一结果）"
          aria-label="搜索标签"
          value={search}
          onChange={e => setSearch(e.target.value)}
          onKeyDown={e => {
            if (e.key !== 'Enter') return
            e.preventDefault()
            // 只搜出一条 → 那就是用户要的那条，不必再点一次
            if (single) apply([single.id])
            else apply(Array.from(selected))
          }}
        />
        <div className="tag-picker-body">
          {groups.length === 0 && (
            <div className="tag-picker-empty">没有匹配「{search.trim()}」的标签</div>
          )}
          {groups.map(group => (
            <div key={group.key}>
              <div className="section-title">{group.label}（{group.tags.length}）</div>
              <div className="tag-picker-tags">
                {group.tags.map(t => {
                  const isSel = selected.has(t.id)
                  return (
                    <button
                      key={t.id}
                      type="button"
                      ref={el => {
                        if (el) chipRefs.current.set(t.id, el)
                        else chipRefs.current.delete(t.id)
                      }}
                      className={`tag-chip${isSel ? ' selected' : ''}`}
                      onClick={() => toggle(t.id)}
                      aria-pressed={isSel}
                      title={isSel ? `取消「${t.name}」` : `勾选「${t.name}」`}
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
                      <span>{t.name}</span>
                      {isSel && <span className="tag-picker-check" aria-hidden>✓</span>}
                    </button>
                  )
                })}
              </div>
            </div>
          ))}
        </div>
        <div className="tag-picker-hint" aria-hidden>
          <span>↑↓ 移动</span>
          <span>空格 / 回车 勾选</span>
          <span>Ctrl+Enter 应用</span>
          <span>Esc 关闭</span>
        </div>
      </div>
    </div>
  )
}
