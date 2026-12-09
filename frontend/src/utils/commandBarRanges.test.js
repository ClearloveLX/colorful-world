import { readFileSync } from 'node:fs'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { parse } from 'postcss'
import CommandBar from '../components/CommandBar'

// 真实的样式表与组件源码：Vitest 在 Node 环境下会 stub 掉 CSS import，所以直接读文件。
const source = readFileSync(new URL('../styles.css', import.meta.url), 'utf8')
const css = parse(source)
const commandBar = readFileSync(new URL('../components/CommandBar.tsx', import.meta.url), 'utf8')

/** 取某个选择器在样式表里声明过的属性（只看顶层规则，忽略媒体查询里的副本） */
function decls(selector) {
  const found = {}
  css.walkRules(rule => {
    if (rule.parent?.type !== 'root' || !rule.selectors.includes(selector)) return
    rule.walkDecls(declaration => { found[declaration.prop] = declaration.value })
  })
  return found
}

function allSelectors() {
  const selectors = []
  css.walkRules(rule => selectors.push(...rule.selectors))
  return selectors
}

/** 三个区间盒在源码里的原文（从 ranges 分组开头到搜索框注释为止） */
function rangeBoxes() {
  const start = commandBar.indexOf('cmdbar-ranges')
  const end = commandBar.indexOf('{/* ── 搜索 ── */}')
  const group = commandBar.slice(start, end)
  const parts = group.split(/data-range="/).slice(1)
  return parts.map((part, index) => {
    const next = part.indexOf('data-range="')
    return {
      kind: part.slice(0, part.indexOf('"')),
      body: index === parts.length - 1 ? part : part.slice(0, next),
    }
  })
}

describe('command bar range fields', () => {
  const boxes = rangeBoxes()

  // 热度 / 时长 / 大小 三项必须各自成盒，且顺序固定 —— 顺序变了等于肌肉记忆失效。
  it('renders one box per range in a stable order', () => {
    expect(boxes.map(box => box.kind)).toEqual(['heat', 'duration', 'size'])
  })

  // 这是「想填时长却填进了热度」的根因：标签和它的输入框分家了。
  // 标签、输入框、单位必须落在同一个 data-range 盒子里。
  it('keeps each label inside the box that owns the inputs', () => {
    const expectedLabel = { heat: '热度', duration: '时长', size: '大小' }
    for (const box of boxes) {
      expect(box.body).toContain('cmdbar-range-name')
      expect(box.body).toContain('cmdbar-range-body')
      expect(box.body).toContain(`>${expectedLabel[box.kind]}<`)
    }
  })

  // 盒子里每一个可交互控件的无障碍名都必须点出自己属于哪一项：
  // 读屏/自动化按名字找控件时，也不会再把三个"最小"混成一个。
  it('names the dimension in every accessible label inside a box', () => {
    const expectedLabel = { heat: '热度', duration: '时长', size: '大小' }
    for (const box of boxes) {
      const labels = [...box.body.matchAll(/aria-label="([^"]+)"/g)].map(match => match[1])
      expect(labels.length).toBeGreaterThan(0)
      for (const label of labels) expect(label).toContain(expectedLabel[box.kind])
    }
  })

  // 正在输入的那一项必须整盒亮起来：否则光标落进哪个格子只能靠数位置。
  it('highlights the whole box that has focus', () => {
    const focused = decls('.cmdbar-range:focus-within')
    expect(focused['border-color']).toContain('var(--range-hue)')
    expect(focused['box-shadow']).toBeTruthy()
    expect(decls('.cmdbar-range:focus-within .cmdbar-range-name').color).toContain('var(--range-hue)')
  })

  // 三个区间各有自己的色标（左端竖条 + 标签颜色），一眼能分辨。
  it('gives every range its own colour cue', () => {
    const hues = ['heat', 'duration', 'size'].map(kind => decls(`.cmdbar-range[data-range="${kind}"]`)['--range-hue'])
    expect(hues.every(Boolean)).toBe(true)
    expect(new Set(hues).size).toBe(3)
    expect(decls('.cmdbar-range.is-set .cmdbar-range-name').color).toBeTruthy()
  })

  // 单项清空：填错框时的补救。只在真的填了值时才渲染（heatActive/durationActive/sizeActive）。
  it('offers a per-range clear only when that range has a bound', () => {
    for (const flag of ['heatActive', 'durationActive', 'sizeActive']) {
      expect(commandBar).toContain(`{${flag} && (`)
    }
    expect(decls('.cmdbar-range-clear')['border-radius']).toBeTruthy()
  })

  // 旧的"裸标签 + 裸输入框"包装类已删除；留着它们就意味着还有一处可能分家的布局。
  it('removed the old unlabeled range wrappers', () => {
    const selectors = allSelectors()
    for (const legacy of ['.cmdbar-heat', '.cmdbar-duration', '.cmdbar-size']) {
      expect(selectors).not.toContain(legacy)
    }
    // .cmdbar-label 仍被区间盒使用（影院层的类名契约测试也会检查这一点）
    expect(selectors).toContain('.cmdbar-label')
  })
})

// 真的把组件渲染出来（SSR 静态标记，不需要 jsdom）：源码断言可能被注释骗过，
// 这一层断言的是"实际产出的 DOM 里，标签确实和它自己的输入框在一起"。
describe('command bar range fields (rendered)', () => {
  const baseProps = {
    scrolled: false,
    mediaKind: 'all', onMediaKindChange: () => {},
    order: 'random', randomMode: 'random', onOrderChange: () => {}, onRandomModeChange: () => {},
    strict: true, onStrictChange: () => {},
    minHeat: undefined, maxHeat: undefined, onHeatChange: () => {},
    minDuration: '', maxDuration: '', durationUnit: 'sec', onDurationChange: () => {}, onDurationUnitChange: () => {},
    minSize: '', maxSize: '', sizeUnit: 'mb', onSizeChange: () => {}, onSizeUnitChange: () => {},
    cardWidth: 300, onCardWidthChange: () => {}, onCardWidthSave: () => {},
    nameSearch: '', onNameSearchChange: () => {},
    effects: true, onToggleEffects: () => {},
    activeFilterCount: 0, onResetFilters: () => {},
    loadedCount: 0, hasMore: false, loading: false,
  }
  const render = overrides => renderToStaticMarkup(createElement(CommandBar, { ...baseProps, ...overrides }))

  it('renders the three boxes in order, each with its own label', () => {
    const html = render({})
    expect([...html.matchAll(/data-range="([^"]+)"/g)].map(match => match[1]))
      .toEqual(['heat', 'duration', 'size'])
    for (const label of ['热度', '时长', '大小']) {
      expect(html).toContain(`class="cmdbar-range-name cmdbar-label">${label}</span>`)
    }
  })

  it('shows no clear button and no active cue until a bound is typed', () => {
    const html = render({})
    expect(html).not.toContain('cmdbar-range-clear')
    expect(html).not.toContain('is-set')
  })

  it('marks exactly the ranges that have a bound, each with its own clear button', () => {
    const html = render({ minHeat: 5, minDuration: '30', minSize: '2' })
    expect((html.match(/is-set/g) || []).length).toBe(3)
    expect((html.match(/cmdbar-range-clear/g) || []).length).toBe(3)
    // 每项的清除按钮都点名自己清的是哪一项
    for (const label of ['清空热度筛选', '清空时长筛选', '清空大小筛选']) {
      expect(html).toContain(`aria-label="${label}"`)
    }
  })

  it('only lights up the range that actually has a bound', () => {
    const html = render({ minSize: '2' })
    const marked = [...html.matchAll(/data-range="([^"]+)" class="cmdbar-range is-set"|class="cmdbar-range is-set" data-range="([^"]+)"/g)]
      .map(match => match[1] || match[2])
    expect(marked).toEqual(['size'])
    expect((html.match(/cmdbar-range-clear/g) || []).length).toBe(1)
  })
})
