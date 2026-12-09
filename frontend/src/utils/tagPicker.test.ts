import { describe, expect, it } from 'vitest'
import {
  UNCATEGORIZED_TAG_GROUP,
  applyLabel,
  filterTagGroups,
  flatTagIds,
  matchesTagQuery,
  nextFocusIndex,
  onlyMatch,
  selectionSummary,
} from './tagPicker'

const TAGS = [
  { id: 't1', name: '婚礼', category_name: '场景' },
  { id: 't2', name: '白纱', category_name: '服装' },
  { id: 't3', name: '街拍', category_name: '场景' },
  { id: 't4', name: '夜景' },
  { id: 't5', name: 'WeddingNight', category_name: '场景' },
]

describe('tag picker grouping and search', () => {
  it('groups by category and keeps first-seen order', () => {
    const groups = filterTagGroups(TAGS, '')
    expect(groups.map(g => g.label)).toEqual(['场景', '服装', UNCATEGORIZED_TAG_GROUP])
    expect(groups[0].tags.map(t => t.id)).toEqual(['t1', 't3', 't5'])
    expect(groups[2].tags.map(t => t.id)).toEqual(['t4'])
  })

  it('matches the tag name, the category name, and both case-insensitively', () => {
    expect(filterTagGroups(TAGS, '白纱').flatMap(g => g.tags.map(t => t.id))).toEqual(['t2'])
    expect(filterTagGroups(TAGS, '服装').flatMap(g => g.tags.map(t => t.id))).toEqual(['t2'])
    expect(filterTagGroups(TAGS, 'wedding').flatMap(g => g.tags.map(t => t.id))).toEqual(['t5'])
  })

  it('ignores surrounding whitespace and treats a blank query as “everything”', () => {
    expect(filterTagGroups(TAGS, '   ').flatMap(g => g.tags)).toHaveLength(TAGS.length)
    expect(filterTagGroups(TAGS, '  街拍  ').flatMap(g => g.tags.map(t => t.id))).toEqual(['t3'])
  })

  it('drops empty groups instead of leaving headers behind', () => {
    const groups = filterTagGroups(TAGS, '街拍')
    expect(groups).toHaveLength(1)
    expect(groups[0].label).toBe('场景')
  })

  it('never matches on ids — a uuid query must not surface everything', () => {
    expect(matchesTagQuery(TAGS[0], 't1')).toBe(false)
  })
})

describe('tag picker keyboard order', () => {
  it('flattens in the visual order', () => {
    expect(flatTagIds(filterTagGroups(TAGS, ''))).toEqual(['t1', 't3', 't5', 't2', 't4'])
  })

  it('walks with wrap-around in both directions', () => {
    expect(nextFocusIndex(0, -1, 3)).toBe(2)
    expect(nextFocusIndex(2, 1, 3)).toBe(0)
    expect(nextFocusIndex(1, 1, 3)).toBe(2)
  })

  it('enters the list from either end and stays inert when empty', () => {
    expect(nextFocusIndex(-1, 1, 4)).toBe(0)
    expect(nextFocusIndex(-1, -1, 4)).toBe(3)
    expect(nextFocusIndex(0, 1, 0)).toBe(-1)
  })

  it('does not break on an index left over from a longer list', () => {
    expect(nextFocusIndex(9, 1, 3)).toBe(1)
  })
})

describe('tag picker quick apply', () => {
  it('offers the single search hit for Enter', () => {
    const groups = filterTagGroups(TAGS, '白纱')
    expect(onlyMatch(groups)?.id).toBe('t2')
  })

  it('refuses to guess when the query is ambiguous or empty', () => {
    expect(onlyMatch(filterTagGroups(TAGS, '场景'))).toBeNull()
    expect(onlyMatch(filterTagGroups(TAGS, ''))).toBeNull()
    expect(onlyMatch([])).toBeNull()
  })
})

describe('tag picker copy', () => {
  it('summarises the selection with a remainder count', () => {
    expect(selectionSummary([])).toBe('')
    expect(selectionSummary(['婚礼'])).toBe('婚礼')
    expect(selectionSummary(['婚礼', '白纱', '街拍', '夜景'])).toBe('婚礼、白纱、街拍 +1')
  })

  it('labels the apply button by direction', () => {
    expect(applyLabel('add', 0)).toBe('添加')
    expect(applyLabel('add', 3)).toBe('添加 3 个标签')
    expect(applyLabel('remove', 2)).toBe('移除 2 个标签')
  })
})
