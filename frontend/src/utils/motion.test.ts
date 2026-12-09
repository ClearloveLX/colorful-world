import { describe, expect, it, vi } from 'vitest'
import {
  clamp, clamp01, lerp, scrollProgress, tiltFromPointer,
  coverPhase, coverStatus, setCoverStatus, resetCoverCache, previewWorthStarting, cardGeometrySignature,
  animateMediaChange,
} from './motion'

describe('clamp', () => {
  it('clamps into range', () => {
    expect(clamp(5, 0, 10)).toBe(5)
    expect(clamp(-1, 0, 10)).toBe(0)
    expect(clamp(99, 0, 10)).toBe(10)
  })
  it('falls back to min for non-finite input', () => {
    expect(clamp(Number.NaN, 2, 8)).toBe(2)
    expect(clamp(Number.POSITIVE_INFINITY, 2, 8)).toBe(8)
  })
  it('clamp01 is clamp to 0..1', () => {
    expect(clamp01(-3)).toBe(0)
    expect(clamp01(0.25)).toBe(0.25)
    expect(clamp01(3)).toBe(1)
  })
})

describe('lerp', () => {
  it('interpolates', () => {
    expect(lerp(0, 10, 0)).toBe(0)
    expect(lerp(0, 10, 1)).toBe(10)
    expect(lerp(0, 10, 0.5)).toBe(5)
  })
})

describe('scrollProgress', () => {
  it('maps scroll position to 0..1', () => {
    expect(scrollProgress(0, 2000, 1000)).toBe(0)
    expect(scrollProgress(500, 2000, 1000)).toBe(0.5)
    expect(scrollProgress(1000, 2000, 1000)).toBe(1)
  })
  it('clamps out of range values', () => {
    expect(scrollProgress(-50, 2000, 1000)).toBe(0)
    expect(scrollProgress(9999, 2000, 1000)).toBe(1)
  })
  it('returns 0 when the document cannot scroll', () => {
    expect(scrollProgress(10, 900, 1000)).toBe(0)
    expect(scrollProgress(Number.NaN, 2000, 1000)).toBe(0)
  })
})

describe('tiltFromPointer', () => {
  const rect = { left: 0, top: 0, width: 200, height: 100 }
  it('is neutral at the centre', () => {
    const t = tiltFromPointer(100, 50, rect)
    expect(t.rx).toBe(0)
    expect(t.ry).toBe(0)
    expect(t.mx).toBe(50)
    expect(t.my).toBe(50)
  })
  it('tilts toward the pointer', () => {
    const right = tiltFromPointer(200, 50, rect)
    expect(right.ry).toBeGreaterThan(0)
    const top = tiltFromPointer(100, 0, rect)
    expect(top.rx).toBeGreaterThan(0)
  })
  it('never exceeds maxDeg*2 and stays inside 0..100', () => {
    const t = tiltFromPointer(9999, -9999, rect, 7)
    expect(Math.abs(t.ry)).toBeLessThanOrEqual(14)
    expect(Math.abs(t.rx)).toBeLessThanOrEqual(14)
    expect(t.mx).toBeLessThanOrEqual(100)
    expect(t.my).toBeGreaterThanOrEqual(0)
  })
  it('survives zero-sized rects', () => {
    const t = tiltFromPointer(10, 10, { left: 0, top: 0, width: 0, height: 0 })
    expect(Number.isFinite(t.rx)).toBe(true)
    expect(Number.isFinite(t.my)).toBe(true)
  })
})

describe('coverPhase', () => {
  it('does nothing until the card is in view', () => {
    expect(coverPhase(false, false, false, false)).toBe('pending')
    // 已缓存但还没进视口也一样：等进视口再一次性呈现
    expect(coverPhase(false, false, true, false)).toBe('pending')
  })
  it('waits for decode once in view', () => {
    expect(coverPhase(true, false, false, false)).toBe('waiting')
  })
  it('lands on load without a fade replay when already cached', () => {
    expect(coverPhase(true, true, false, false)).toBe('landed')
    // 重新挂载且本次会话已加载过 → 直接落地，不重播淡入（否则就是"闪一下"）
    expect(coverPhase(true, false, true, false)).toBe('landed')
  })
  it('reports failure so the cover can fall back', () => {
    expect(coverPhase(true, true, true, true)).toBe('failed')
  })
})

describe('cover session cache', () => {
  it('remembers success and failure per url', () => {
    resetCoverCache()
    expect(coverStatus('a.jpg')).toBeUndefined()
    setCoverStatus('a.jpg', 'ok')
    setCoverStatus('b.jpg', 'fail')
    expect(coverStatus('a.jpg')).toBe('ok')
    expect(coverStatus('b.jpg')).toBe('fail')
  })
  it('never downgrades a url that already decoded', () => {
    resetCoverCache()
    setCoverStatus('a.jpg', 'ok')
    setCoverStatus('a.jpg', 'fail')
    expect(coverStatus('a.jpg')).toBe('ok')
  })
  it('ignores empty urls', () => {
    resetCoverCache()
    setCoverStatus('', 'ok')
    setCoverStatus(null, 'fail')
    expect(coverStatus('')).toBeUndefined()
    expect(coverStatus(undefined)).toBeUndefined()
  })
})

describe('previewWorthStarting', () => {
  it('starts when the pointer dwells in place', () => {
    expect(previewWorthStarting(100, 100, 104, 103)).toBe(true)
  })
  it('skips when the pointer swept across the card', () => {
    expect(previewWorthStarting(100, 100, 400, 100)).toBe(false)
    expect(previewWorthStarting(100, 100, 100, 100 + 35)).toBe(false)
  })
  it('treats the travel budget as inclusive', () => {
    expect(previewWorthStarting(0, 0, 34, 0)).toBe(true)
    expect(previewWorthStarting(0, 0, 34.5, 0)).toBe(false)
  })
})

describe('cardGeometrySignature', () => {
  it('is stable for sub-pixel noise', () => {
    expect(cardGeometrySignature(300.2, 400.4, 320.1)).toBe(cardGeometrySignature(300.4, 400.1, 319.8))
  })
  it('changes when the cover actually changes size', () => {
    expect(cardGeometrySignature(300, 400, 320)).not.toBe(cardGeometrySignature(300, 400, 401))
    expect(cardGeometrySignature(300, 400, 320)).not.toBe(cardGeometrySignature(300, 520, 320))
  })
})

describe('animateMediaChange', () => {
  it('shows the new media immediately, without an exit phase or a retained transform', () => {
    const animation = { cancel: vi.fn() } as unknown as Animation
    const animate = vi.fn(() => animation)
    const result = animateMediaChange({ animate }, true)
    expect(result).toBe(animation)
    const [frames, options] = animate.mock.calls[0] as unknown as [Keyframe[], KeyframeAnimationOptions]
    expect(frames[0].opacity).toBeGreaterThanOrEqual(0.7)
    expect(frames[frames.length - 1]).toEqual({ opacity: 1, transform: 'scale(1)' })
    expect(options.duration).toBeLessThanOrEqual(300)
    expect(options.delay ?? 0).toBe(0)
    expect(options.fill ?? 'none').toBe('none')
    expect(frames.every(frame => !String(frame.transform).includes('rotate'))).toBe(true)
  })

  it('does not animate when effects are disabled', () => {
    const animate = vi.fn()
    expect(animateMediaChange({ animate }, false)).toBeUndefined()
    expect(animate).not.toHaveBeenCalled()
  })

  it('leaves content usable without a mounted element or animation support', () => {
    expect(animateMediaChange(null, true)).toBeUndefined()
    expect(animateMediaChange({} as HTMLElement, true)).toBeUndefined()
  })

  it('tolerates browsers that reject an animation', () => {
    const animate = vi.fn(() => { throw new Error('Animation unavailable') })
    expect(animateMediaChange({ animate }, true)).toBeUndefined()
  })
})
