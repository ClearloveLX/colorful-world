import { memo, useEffect, useMemo, useRef } from 'react'
import type { MediaItem } from '../types'
import { coverUrl, isAudioMedia, isVideoFile, stripMediaExtension } from '../utils/format'

type Props = {
  items: MediaItem[]
  index: number
  onSelect: (index: number) => void
}

const WINDOW_BEFORE = 8
const WINDOW_SIZE = 17

/** 灯箱底部胶片条：窗口化渲染 + 自动把当前项滚到中间。 */
function LightboxFilmstrip({ items, index, onSelect }: Props) {
  const trackRef = useRef<HTMLDivElement | null>(null)
  const { start, list } = useMemo(() => {
    if (items.length <= WINDOW_SIZE) return { start: 0, list: items.map((item, i) => ({ item, i })) }
    let s = Math.max(0, index - WINDOW_BEFORE)
    s = Math.min(s, items.length - WINDOW_SIZE)
    return { start: s, list: items.slice(s, s + WINDOW_SIZE).map((item, k) => ({ item, i: s + k })) }
  }, [items, index])

  useEffect(() => {
    const track = trackRef.current
    if (!track) return
    const active = track.querySelector<HTMLElement>('[data-active="1"]')
    if (!active) return
    active.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' })
  }, [index, start])

  if (items.length <= 1) return null

  return (
    <div className="filmstrip" onClick={e => e.stopPropagation()}>
      <div className="filmstrip-track" ref={trackRef}>
        {list.map(({ item, i }) => {
          const kind = isVideoFile(item.file_type, item.media_kind) ? 'video' : isAudioMedia(item.file_type, item.media_kind) ? 'audio' : 'image'
          return (
            <button
              key={item.id}
              type="button"
              className={`filmstrip-item${i === index ? ' active' : ''}`}
              data-active={i === index ? '1' : '0'}
              onClick={() => onSelect(i)}
              title={stripMediaExtension(item.title || '')}
              aria-label={`第 ${i + 1} 项`}
              aria-current={i === index}
            >
              <img src={coverUrl(item)} alt="" loading="lazy" decoding="async" draggable={false} />
              {kind !== 'image' && <span className="filmstrip-kind" aria-hidden>{kind === 'video' ? '▶' : '♫'}</span>}
            </button>
          )
        })}
      </div>
      <div className="filmstrip-fade left" aria-hidden />
      <div className="filmstrip-fade right" aria-hidden />
    </div>
  )
}

export default memo(LightboxFilmstrip)
