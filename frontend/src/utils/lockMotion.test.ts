import { describe, expect, it } from 'vitest'
import { caretRatio, energyDots, lockEnergy, parallaxOffset, scrambleText } from './lockMotion'

describe('caretRatio', () => {
  it('sits at the centre for an empty input', () => {
    expect(caretRatio(0, 11, 398)).toBe(0.5)
  })
  it('moves right as characters are typed', () => {
    const one = caretRatio(1, 11, 398)
    const six = caretRatio(6, 11, 398)
    expect(one).toBeGreaterThan(0.5)
    expect(six).toBeGreaterThan(one)
  })
  it('stays clamped inside the input box', () => {
    expect(caretRatio(999, 40, 100)).toBeLessThanOrEqual(0.94)
    expect(caretRatio(999, 40, 100)).toBeGreaterThanOrEqual(0.06)
  })
  it('survives non-finite / zero inputs', () => {
    expect(caretRatio(Number.NaN, 11, 398)).toBe(0.5)
    expect(caretRatio(4, 0, 0)).toBeGreaterThanOrEqual(0.06)
    expect(Number.isFinite(caretRatio(4, Number.NaN, Number.NaN))).toBe(true)
  })
})

describe('lockEnergy', () => {
  it('is zero when empty', () => {
    expect(lockEnergy(0)).toBe(0)
    expect(lockEnergy(-3)).toBe(0)
    expect(lockEnergy(Number.NaN)).toBe(0)
  })
  it('ramps to 1 at the full length', () => {
    expect(lockEnergy(6, 12)).toBe(0.5)
    expect(lockEnergy(12, 12)).toBe(1)
    expect(lockEnergy(30, 12)).toBe(1)
  })
  it('falls back to the default capacity for bad values', () => {
    expect(lockEnergy(6, 0)).toBe(0.5)
    expect(lockEnergy(6, Number.NaN)).toBe(0.5)
  })
})

describe('energyDots', () => {
  it('lights the first n nodes in order', () => {
    expect(energyDots(3, 6)).toEqual([1, 1, 1, 0, 0, 0])
    expect(energyDots(0, 4)).toEqual([0, 0, 0, 0])
  })
  it('clamps over-length input to the node count', () => {
    expect(energyDots(99, 5)).toEqual([1, 1, 1, 1, 1])
  })
  it('falls back to 12 nodes for bad counts and ignores bad lengths', () => {
    expect(energyDots(2, 0)).toHaveLength(12)
    expect(energyDots(2, Number.NaN)).toHaveLength(12)
    expect(energyDots(Number.NaN, 3)).toEqual([0, 0, 0])
    expect(energyDots(-4, 3)).toEqual([0, 0, 0])
  })
})

describe('parallaxOffset', () => {
  it('is centred at the middle of the viewport', () => {
    expect(parallaxOffset(0.5, 0.5)).toEqual({ x: 0, y: 0 })
  })
  it('moves the layer opposite to the pointer', () => {
    const right = parallaxOffset(1, 0.5, 30, 20)
    expect(right.x).toBe(-30)
    const bottom = parallaxOffset(0.5, 1, 30, 20)
    expect(bottom.y).toBe(-20)
    expect(parallaxOffset(0, 0, 30, 20)).toEqual({ x: 30, y: 20 })
  })
  it('clamps out-of-range and non-finite coordinates', () => {
    expect(parallaxOffset(2, -1, 10, 10)).toEqual({ x: -10, y: 10 })
    expect(parallaxOffset(Number.NaN, Number.NaN, 10, 10)).toEqual({ x: 0, y: 0 })
  })
  it('falls back to the default travel for bad maxima', () => {
    expect(parallaxOffset(1, 1, Number.NaN, Number.NaN)).toEqual({ x: -30, y: -22 })
  })
})

describe('scrambleText', () => {
  const TARGET = 'ACCESS GRANTED'

  it('returns the exact target at progress 1', () => {
    expect(scrambleText(TARGET, 1)).toBe(TARGET)
    expect(scrambleText(TARGET, 4)).toBe(TARGET)
  })
  it('never reveals the full string before progress 1', () => {
    expect(scrambleText(TARGET, 0.5, 3, 7)).not.toBe(TARGET)
    expect(scrambleText(TARGET, 0, 3, 7)).not.toBe(TARGET)
  })
  it('keeps the length and the space positions', () => {
    const out = scrambleText(TARGET, 0.3, 5, 11)
    expect(out).toHaveLength(TARGET.length)
    expect(out.indexOf(' ')).toBe(TARGET.indexOf(' '))
  })
  it('is deterministic for the same seed and tick, and flickers when tick changes', () => {
    expect(scrambleText(TARGET, 0.25, 9, 3)).toBe(scrambleText(TARGET, 0.25, 9, 3))
    expect(scrambleText(TARGET, 0.25, 9, 3)).not.toBe(scrambleText(TARGET, 0.25, 9, 4))
  })
  it('reveals characters left to right', () => {
    // 80% 进度时前 11 个字符已揭示，后面的仍是乱码
    const late = scrambleText(TARGET, 0.8, 1, 1)
    expect(late.slice(0, 8)).toBe(TARGET.slice(0, 8))
    expect(late.slice(12)).not.toBe(TARGET.slice(12))
  })
  it('handles empty and non-finite input', () => {
    expect(scrambleText('', 0.5)).toBe('')
    expect(scrambleText(TARGET, Number.NaN)).toHaveLength(TARGET.length)
  })
})
