import { describe, expect, it } from 'vitest'
import { clamp, clamp01, lerp, scrollProgress, tiltFromPointer } from './motion'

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
