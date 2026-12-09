import { describe, expect, it } from 'vitest'
import { INTERACTIVE_TARGET_SELECTOR, closestInteractiveTarget, isInteractiveTarget } from './interactiveTarget'

/**
 * 极简假 DOM：只实现生产选择器用到的那点语法（tag / tag[attr] / [attr] / [attr="value"]）。
 * 目的不是复刻 CSS 引擎，而是让"控件祖先链"这个真实判定可以在 node 环境下被验证——
 * 有人把 button / label / [role="button"] 从选择器里删掉时，这里会红。
 */
type FakeEl = {
  tag: string
  attrs: Record<string, string>
  parent?: FakeEl
  closest(selector: string): FakeEl | null
}

const MATCHER = /^([a-z0-9]+)?(?:\[([a-z-]+)(?:="([^"]*)")?\])?$/

function matches(el: FakeEl, part: string): boolean {
  const m = MATCHER.exec(part)
  if (!m) throw new Error(`测试假 DOM 不支持这个选择器片段：${part}`)
  const [, tag, attr, value] = m
  if (tag && el.tag !== tag) return false
  if (attr) {
    if (!(attr in el.attrs)) return false
    if (value !== undefined && el.attrs[attr] !== value) return false
  }
  return true
}

function el(tag: string, attrs: Record<string, string> = {}, parent?: FakeEl): FakeEl {
  const node: FakeEl = {
    tag,
    attrs,
    parent,
    closest(selector: string) {
      for (let n: FakeEl | undefined = node; n; n = n.parent) {
        for (const part of selector.split(',').map(s => s.trim())) {
          if (matches(n, part)) return n
        }
      }
      return null
    },
  }
  return node
}

describe('INTERACTIVE_TARGET_SELECTOR', () => {
  it('全部片段都能被理解（新增语法要同步测试假 DOM）', () => {
    for (const part of INTERACTIVE_TARGET_SELECTOR.split(',').map(s => s.trim())) {
      expect(part).toMatch(MATCHER)
    }
  })
})

describe('isInteractiveTarget', () => {
  it('封面 / 图片 / 占位层不算控件', () => {
    const cover = el('div', { class: 'card-cover' })
    expect(isInteractiveTarget(el('img', {}, cover))).toBe(false)
    expect(isInteractiveTarget(cover)).toBe(false)
  })

  it('按钮内部的 span 也算控件（定位按钮里的文字）', () => {
    const cover = el('div', { class: 'card-cover' })
    const btn = el('button', { class: 'card-locate-btn' }, cover)
    expect(isInteractiveTarget(el('span', {}, btn))).toBe(true)
  })

  it('勾选框 label、输入框、卡片标签/模特按钮都算控件', () => {
    const cover = el('div', { class: 'card-cover' })
    const label = el('label', { class: 'card-select-toggle' }, cover)
    expect(isInteractiveTarget(el('input', { type: 'checkbox' }, label))).toBe(true)
    expect(isInteractiveTarget(el('input', { type: 'checkbox' }))).toBe(true)
    expect(isInteractiveTarget(el('button', { class: 'card-tag' }))).toBe(true)
  })

  it('role="button" 的标题区算控件（避免拖拽标题时被当成框选起手）', () => {
    expect(isInteractiveTarget(el('div', { role: 'button' }))).toBe(true)
  })

  it('带 href 的链接是控件，裸 <a> 不是（与选择器保持一致）', () => {
    expect(isInteractiveTarget(el('a', { href: '/x' }))).toBe(true)
    expect(isInteractiveTarget(el('a'))).toBe(false)
  })

  it('data-no-drag-select 可作为显式逃生口', () => {
    expect(isInteractiveTarget(el('div', { 'data-no-drag-select': '' }))).toBe(true)
  })

  it('非 DOM 目标：null / undefined / 没有 closest 的对象都返回 false', () => {
    expect(isInteractiveTarget(null)).toBe(false)
    expect(isInteractiveTarget(undefined)).toBe(false)
    expect(isInteractiveTarget({})).toBe(false)
    expect(isInteractiveTarget('button')).toBe(false)
    expect(isInteractiveTarget({ closest: 'not-a-function' })).toBe(false)
  })
})

describe('closestInteractiveTarget', () => {
  it('返回控件元素本身（不是内部 span），供 setPointerCapture 使用', () => {
    const cover = el('div', { class: 'card-cover' })
    const btn = el('button', { class: 'like-btn' }, cover)
    const span = el('span', {}, btn)
    expect(closestInteractiveTarget(span)).toBe(btn)
    expect(closestInteractiveTarget(btn)).toBe(btn)
  })

  it('封面/图片没有控件祖先时返回 null', () => {
    const cover = el('div', { class: 'card-cover' })
    expect(closestInteractiveTarget(el('img', {}, cover))).toBeNull()
    expect(closestInteractiveTarget(null)).toBeNull()
    expect(closestInteractiveTarget({})).toBeNull()
  })
})
