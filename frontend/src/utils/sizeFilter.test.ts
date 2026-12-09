import { describe, expect, it } from 'vitest'
import { convertSizeValue, isSizeInputActive, parseSizeBytes } from './sizeFilter'

describe('parseSizeBytes', () => {
  it('converts each unit to bytes with 1024-based steps', () => {
    expect(parseSizeBytes('1', 'kb')).toBe(1024)
    expect(parseSizeBytes('1', 'mb')).toBe(1024 ** 2)
    expect(parseSizeBytes('1', 'gb')).toBe(1024 ** 3)
  })

  it('accepts decimals (1.5 GB is a legitimate size)', () => {
    expect(parseSizeBytes('1.5', 'gb')).toBe(Math.round(1.5 * 1024 ** 3))
    expect(parseSizeBytes('0.5', 'mb')).toBe(512 * 1024)
  })

  it('treats empty / incomplete / invalid input as "no bound"', () => {
    expect(parseSizeBytes('', 'mb')).toBeUndefined()
    expect(parseSizeBytes('   ', 'mb')).toBeUndefined()
    expect(parseSizeBytes(undefined, 'kb')).toBeUndefined()
    expect(parseSizeBytes(null, 'gb')).toBeUndefined()
    expect(parseSizeBytes('1.', 'mb')).toBeUndefined()
    expect(parseSizeBytes('.', 'mb')).toBeUndefined()
    expect(parseSizeBytes('abc', 'mb')).toBeUndefined()
    expect(parseSizeBytes('-5', 'mb')).toBeUndefined()
    expect(parseSizeBytes('1e3', 'mb')).toBeUndefined()
  })

  it('rounds to whole bytes', () => {
    expect(parseSizeBytes('0.0004', 'kb')).toBe(0)
    expect(parseSizeBytes('1.0000001', 'kb')).toBe(1024)
  })
})

describe('convertSizeValue', () => {
  it('keeps the effective size when switching units', () => {
    expect(convertSizeValue('2048', 'kb', 'mb')).toBe('2')
    expect(convertSizeValue('2', 'mb', 'kb')).toBe('2048')
    expect(convertSizeValue('1024', 'mb', 'gb')).toBe('1')
    expect(convertSizeValue('1', 'gb', 'mb')).toBe('1024')
  })

  it('rounds to at most 2 decimals', () => {
    expect(convertSizeValue('100', 'kb', 'mb')).toBe('0.1')
    expect(convertSizeValue('1.5', 'mb', 'kb')).toBe('1536')
  })

  // 与时长不同：1024 倍的跨度会让 500KB → 0.00048GB 被 toFixed(2) 抹成 "0"，
  // 而 0 是一个真实条件（上限 0 = 只留空文件），用户没动筛选结果却变了。
  it('never collapses a non-zero size to zero', () => {
    expect(convertSizeValue('500', 'kb', 'gb')).not.toBe('0')
    expect(parseSizeBytes(convertSizeValue('500', 'kb', 'gb'), 'gb')).toBeGreaterThan(0)
    expect(parseSizeBytes(convertSizeValue('1', 'kb', 'gb'), 'gb')).toBeGreaterThan(0)
    // 逐位加精度直到能表示：换算误差控制在几个百分点内
    const round = parseSizeBytes(convertSizeValue('500', 'kb', 'gb'), 'gb')!
    expect(round).toBeGreaterThan(500 * 1024 * 0.9)
    expect(round).toBeLessThan(500 * 1024 * 1.1)
  })

  // 写回科学计数法("9.5e-7")等于让这一端静默失效：输入校验正则不接受 e。
  it('never writes scientific notation back into the input', () => {
    for (const raw of ['1', '0.5', '0.001']) {
      const converted = convertSizeValue(raw, 'kb', 'gb')
      expect(converted).not.toMatch(/e/i)
      expect(parseSizeBytes(converted, 'gb')).toBeGreaterThan(0)
    }
  })

  it('keeps zero as zero', () => {
    expect(convertSizeValue('0', 'kb', 'gb')).toBe('0')
  })

  it('passes through empty / invalid values and same-unit switches', () => {
    expect(convertSizeValue('', 'mb', 'gb')).toBe('')
    expect(convertSizeValue('   ', 'mb', 'gb')).toBe('   ')
    expect(convertSizeValue('abc', 'mb', 'gb')).toBe('abc')
    expect(convertSizeValue('1.', 'gb', 'mb')).toBe('1.')
    expect(convertSizeValue('1.5', 'mb', 'mb')).toBe('1.5')
  })
})

describe('isSizeInputActive', () => {
  it('detects whether a bound is in effect', () => {
    expect(isSizeInputActive('30', 'mb')).toBe(true)
    expect(isSizeInputActive('1.5', 'gb')).toBe(true)
    expect(isSizeInputActive('', 'mb')).toBe(false)
    expect(isSizeInputActive('abc', 'kb')).toBe(false)
  })
})
