import { useCallback, useEffect, useRef, useState } from 'react'

type Props = {
  src: string
  poster?: string | null
  title?: string
  autoplay?: boolean
  initialVolume?: number
  onLoadedMetadata?: (e: React.SyntheticEvent<HTMLAudioElement>) => void
}

function fmtTime(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) return '0:00'
  const total = Math.floor(sec)
  const m = Math.floor(total / 60)
  const s = total % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

/** 灯箱音频播放器：封面 + 频谱 + 进度条，替代此前「黑框视频」的音频展示。 */
export default function AudioPlayer({ src, poster, title, autoplay = false, initialVolume = 0.08, onLoadedMetadata }: Props) {
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const [playing, setPlaying] = useState(false)
  const [muted, setMuted] = useState(false)
  const [current, setCurrent] = useState(0)
  const [duration, setDuration] = useState(0)
  const [volume, setVolume] = useState(initialVolume)

  useEffect(() => {
    const el = audioRef.current
    if (!el) return
    el.volume = volume
    el.muted = muted
  }, [volume, muted])

  useEffect(() => {
    setPlaying(false)
    setCurrent(0)
    setDuration(0)
  }, [src])

  const toggle = useCallback(() => {
    const el = audioRef.current
    if (!el) return
    if (el.paused) {
      el.play().catch(() => setPlaying(false))
    } else {
      el.pause()
    }
  }, [])

  const onSeek = (value: number) => {
    const el = audioRef.current
    if (!el || !duration) return
    el.currentTime = value
    setCurrent(value)
  }

  const progress = duration > 0 ? (current / duration) * 100 : 0

  return (
    <div className="audio-player" onClick={e => e.stopPropagation()}>
      <div className="audio-art">
        {poster ? <img src={poster} alt="" draggable={false} /> : <div className="audio-art-fallback" aria-hidden>♫</div>}
        <span className={`audio-eq-big${playing ? ' playing' : ''}`} aria-hidden>
          <i /><i /><i /><i /><i /><i /><i />
        </span>
      </div>

      <div className="audio-body">
        <div className="audio-title" title={title}>{title || '音频'}</div>

        <div className="audio-progress">
          <div className="audio-progress-track" aria-hidden>
            <div className="audio-progress-fill" style={{ width: `${progress}%` }} />
          </div>
          <input
            className="audio-range"
            type="range"
            min={0}
            max={Math.max(duration, 0.1)}
            step={0.01}
            value={Math.min(current, duration || 0)}
            onChange={e => onSeek(Number(e.target.value))}
            aria-label="播放进度"
          />
        </div>

        <div className="audio-times">
          <span>{fmtTime(current)}</span>
          <span>{duration ? fmtTime(duration) : '--:--'}</span>
        </div>

        <div className="audio-controls">
          <button
            className={`audio-play${playing ? ' playing' : ''}`}
            onClick={toggle}
            aria-label={playing ? '暂停' : '播放'}
            title={playing ? '暂停' : '播放'}
          >
            {playing ? (
              <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden><rect x="6" y="5" width="4" height="14" rx="1" /><rect x="14" y="5" width="4" height="14" rx="1" /></svg>
            ) : (
              <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden><path d="M8 5l11 7-11 7V5z" /></svg>
            )}
          </button>

          <button
            className="audio-mute"
            onClick={() => setMuted(m => !m)}
            aria-label={muted ? '取消静音' : '静音'}
            title={muted ? '取消静音' : '静音'}
          >
            {muted ? (
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden><path d="M11 5L6 9H3v6h3l5 4V5z" /><path d="M17 9l4 6M21 9l-4 6" /></svg>
            ) : (
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden><path d="M11 5L6 9H3v6h3l5 4V5z" /><path d="M15.5 8.5a5 5 0 010 7" /><path d="M18.5 5.5a9 9 0 010 13" /></svg>
            )}
          </button>

          <input
            className="audio-volume"
            type="range"
            min={0}
            max={1}
            step={0.01}
            value={muted ? 0 : volume}
            onChange={e => { setMuted(false); setVolume(Number(e.target.value)) }}
            aria-label="音量"
          />
        </div>
      </div>

      <audio
        ref={audioRef}
        src={src}
        autoPlay={autoplay}
        preload="metadata"
        onLoadedMetadata={e => {
          const el = e.currentTarget
          setDuration(Number.isFinite(el.duration) ? el.duration : 0)
          el.volume = volume
          onLoadedMetadata?.(e)
        }}
        onTimeUpdate={e => setCurrent(e.currentTarget.currentTime)}
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => { setPlaying(false); setCurrent(0) }}
      />
    </div>
  )
}
