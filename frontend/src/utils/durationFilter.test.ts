import { describe, expect, it } from 'vitest'
import { convertDurationValue, isDurationInputActive, parseDurationMs } from './durationFilter'

describe('parseDurationMs', () => {
  it('converts seconds and minutes to milliseconds', () => {
    expect(parseDurationMs('30', 'sec')).toBe(30_000)
    expect(parseDurationMs('2', 'min')).toBe(120_000)
  })

  it('accepts decimals so "1.5 分" works', () => {
    expect(parseDurationMs('1.5', 'min')).toBe(90_000)
    expect(parseDurationMs('0.5', 'sec')).toBe(500)
  })

  it('treats empty / partial / invalid input as "this bound is not set"', () => {
    expect(parseDurationMs('', 'sec')).toBeUndefined()
    expect(parseDurationMs('   ', 'sec')).toBeUndefined()
    expect(parseDurationMs(undefined, 'sec')).toBeUndefined()
    expect(parseDurationMs(null, 'min')).toBeUndefined()
    // 打字中间态不能触发一次错误的筛选
    expect(parseDurationMs('1.', 'sec')).toBeUndefined()
    expect(parseDurationMs('.', 'sec')).toBeUndefined()
    expect(parseDurationMs('abc', 'sec')).toBeUndefined()
    expect(parseDurationMs('-5', 'sec')).toBeUndefined()
    expect(parseDurationMs('1e3', 'sec')).toBeUndefined()
  })

  it('rounds to whole milliseconds', () => {
    expect(parseDurationMs('0.0004', 'sec')).toBe(0)
    expect(parseDurationMs('1.2345', 'sec')).toBe(1235)
  })
})

describe('convertDurationValue', () => {
  it('keeps the effective duration when switching units', () => {
    // 60 秒 → 1 分，而不是 60 分
    expect(convertDurationValue('60', 'sec', 'min')).toBe('1')
    expect(convertDurationValue('120', 'sec', 'min')).toBe('2')
    expect(convertDurationValue('2', 'min', 'sec')).toBe('120')
    expect(convertDurationValue('90', 'sec', 'min')).toBe('1.5')
  })

  it('rounds repeating decimals to 2 places', () => {
    expect(convertDurationValue('100', 'sec', 'min')).toBe('1.67')
  })

  it('leaves empty and invalid input untouched', () => {
    expect(convertDurationValue('', 'sec', 'min')).toBe('')
    expect(convertDurationValue('   ', 'sec', 'min')).toBe('   ')
    expect(convertDurationValue('abc', 'sec', 'min')).toBe('abc')
    expect(convertDurationValue('1.', 'min', 'sec')).toBe('1.')
  })

  it('is a no-op for the same unit', () => {
    expect(convertDurationValue('1.5', 'min', 'min')).toBe('1.5')
  })
})

describe('isDurationInputActive', () => {
  it('only counts values that actually produce a bound', () => {
    expect(isDurationInputActive('30', 'sec')).toBe(true)
    expect(isDurationInputActive('1.5', 'min')).toBe(true)
    expect(isDurationInputActive('', 'sec')).toBe(false)
    expect(isDurationInputActive('abc', 'min')).toBe(false)
  })
})
