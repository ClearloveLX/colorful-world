import { describe, expect, it } from 'vitest'
import { SEARCH_DEBOUNCE_MS, debounceDelayFor, normalizeSearchTerm } from './searchDebounce'

describe('normalizeSearchTerm', () => {
  it('trims surrounding whitespace', () => {
    expect(normalizeSearchTerm('  azami ')).toBe('azami')
    expect(normalizeSearchTerm('\t\n')).toBe('')
  })
  it('keeps inner whitespace so multi-word names still match', () => {
    expect(normalizeSearchTerm(' azami fgo ')).toBe('azami fgo')
  })
  it('tolerates nullish input', () => {
    expect(normalizeSearchTerm(undefined as unknown as string)).toBe('')
    expect(normalizeSearchTerm(null as unknown as string)).toBe('')
  })
})

describe('debounceDelayFor', () => {
  it('waits the full debounce window while the user is typing', () => {
    expect(debounceDelayFor('a')).toBe(SEARCH_DEBOUNCE_MS)
    expect(debounceDelayFor('azami')).toBe(SEARCH_DEBOUNCE_MS)
  })
  it('applies immediately when the box is cleared', () => {
    // 点 × / 删光 → 回到全量列表是明确意图，不该再等 650ms
    expect(debounceDelayFor('')).toBe(0)
    expect(debounceDelayFor('   ')).toBe(0)
  })
  it('uses a delay long enough to cover a full LIKE scan (>0.5s of server work)', () => {
    expect(SEARCH_DEBOUNCE_MS).toBeGreaterThanOrEqual(500)
  })
})
