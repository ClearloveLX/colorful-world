import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { parse } from 'postcss'

// Read the real stylesheet: Vitest stubs CSS imports in its Node environment.
const source = readFileSync(new URL('../styles.css', import.meta.url), 'utf8')
const css = parse(source)

const CINEMA_BANNER = '/* Cinema presentation'
const cinemaIndex = source.indexOf(CINEMA_BANNER)
// 影院呈现层单独解析：这些契约只约束这一段，旧层里的同名规则不该让它们通过。
const layer = parse(source.slice(cinemaIndex))

function value(selector, property) {
  let result
  css.walkRules(rule => {
    if (rule.parent?.type !== 'root' || !rule.selectors.includes(selector)) return
    rule.walkDecls(property, declaration => { result = declaration.value })
  })
  return result
}

/** 影院层里所有规则（含媒体查询内的），返回 { selector, atRule, decls } */
function layerRules() {
  const rules = []
  layer.walkRules(rule => {
    const decls = {}
    rule.walkDecls(declaration => { decls[declaration.prop] = declaration.value })
    rules.push({
      selector: rule.selector,
      selectors: rule.selectors,
      atRule: rule.parent?.type === 'atrule' ? rule.parent.params : null,
      decls,
    })
  })
  return rules
}

/** 选择器权重：只比较到「类/属性/伪类」这一级就够用了，元素名用来打破平手。 */
function specificity(selector) {
  // :has()/:not() 的权重取参数里最具体的那个，先摊平再计数
  const flat = selector.replace(/:has\(([^)]*)\)|:not\(([^)]*)\)/g, (_, a, b) => ` ${a ?? b} `)
  const ids = (flat.match(/#[\w-]+/g) || []).length
  const classes = (flat.match(/\.[\w-]+|\[[^\]]+\]|:(?!:)[\w-]+/g) || []).length
  const types = (flat.match(/(?:^|[\s>+~])([a-z][\w-]*)/g) || []).length
  return ids * 10000 + classes * 100 + types
}

function componentSources() {
  const files = []
  const walk = dir => {
    for (const name of readdirSync(dir)) {
      const path = join(dir, name)
      if (statSync(path).isDirectory()) walk(path)
      else if (/\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name)) files.push(path)
    }
  }
  walk(fileURLToPath(new URL('../', import.meta.url)))
  return files.map(file => readFileSync(file, 'utf8')).join('\n')
}

describe('cinema presentation contracts', () => {
  it('uses a near-black stage and a distinct raised surface', () => {
    expect(value(':root', '--cinema-stage')).toBe('#080a0d')
    expect(value(':root', '--cinema-panel')).toBe('#10141b')
  })

  it('keeps card hit targets stationary and perspective on the parent', () => {
    expect(value('.card', 'transform')).toBeUndefined()
    expect(value('.card', 'perspective')).toBe('720px')
    expect(value('.card-tilt', 'transform')).toContain('rotateX')
    expect(value('.card-tilt', 'transform')).not.toContain('perspective(')
  })

  it('reveals cards without overriding pointer tilt or animating layout', () => {
    const properties = []
    css.walkAtRules('keyframes', rule => {
      if (rule.params === 'cinemaCardEnter') {
        rule.walkDecls(declaration => { properties.push(declaration.prop) })
      }
    })
    expect(properties.length).toBeGreaterThan(0)
    expect(properties.every(property => ['opacity', 'translate'].includes(property))).toBe(true)
  })

  it('does not hide or shrink quick-filter groups on narrow screens', () => {
    expect(value('.cmdbar-group', 'flex-wrap')).toBe('wrap')
    expect(value('.cmdbar-group', 'max-width')).toBe('100%')
    expect(value('.cmdbar-search input', 'flex')).toBe('1 1 110px')
  })

  it('places the cinema layer before the final effects-off override', () => {
    const cinema = source.indexOf(CINEMA_BANNER)
    expect(cinema).toBeGreaterThan(0)
    expect(source.lastIndexOf('html[data-effects="off"] *')).toBeGreaterThan(cinema)
    expect(source.lastIndexOf('@media (prefers-reduced-motion: reduce)')).toBeGreaterThan(cinema)
  })

  // 定位高亮过去复用旧入场（30px + rotateX 翻折），与影院层的短距离落定不一致。
  it('uses the cinema entrance for the locate highlight as well', () => {
    const rule = layerRules().find(r => r.selectors.includes('.card.highlight-pulse .card-tilt'))
    expect(rule).toBeTruthy()
    expect(rule.decls.animation).toContain('cinemaCardEnter')
    expect(rule.decls.animation).toContain('highlightPulse')
    expect(rule.decls.animation).not.toMatch(/\bcardEnter\b/)
  })

  // 关特效 / 框选时卡片必须完全静止。`.card:hover .card-glare`(0,3,0) 比
  // `html[data-effects="off"] .card-glare`(0,2,1) 更具体 —— 少了 `.card` 那一层，
  // hover 时仍会亮出光斑（相邻的倾斜规则写的是 (0,3,1)，所以一直没暴露）。
  it('outranks the hover glare so effects-off and select mode really go still', () => {
    const hover = specificity('.card:hover .card-glare')
    const killers = layerRules()
      .filter(rule => rule.decls.opacity === '0')
      .flatMap(rule => rule.selectors.filter(selector => selector.includes('.card-glare')))
    expect(killers.length).toBeGreaterThan(0)
    expect(Math.max(...killers.map(specificity))).toBeGreaterThan(hover)
    for (const required of ['.card:has(.card-select-toggle)', 'html[data-effects="off"]']) {
      expect(killers.some(selector => selector.includes(required))).toBe(true)
    }
  })

  // 半途改样式最常见的残留：选择器拼错（`.video-controls` 从未存在过）——
  // 规则不报错、也不生效，肉眼只能靠"这里怎么没变"发现。
  it('only targets class names that exist in the components', () => {
    const classes = new Set()
    for (const rule of layerRules()) {
      for (const match of rule.selector.matchAll(/\.([a-zA-Z][\w-]*)/g)) classes.add(match[1])
    }
    const markup = componentSources()
    const missing = [...classes].filter(name => !new RegExp(`[\\s"'\`{.-]${name}(?![\\w-])`).test(markup))
    expect(missing).toEqual([])
  })

  // 窄屏侧栏折叠到顶部后不限高，103 个模特会把命令栏与瀑布流顶出首屏（实测 920/390 全屏只有模特）。
  it('keeps the stacked sidebar from pushing the command bar off screen', () => {
    const capped = layerRules().filter(rule => rule.atRule === '(max-width: 920px)' && rule.decls['max-height'])
    expect(capped.map(rule => rule.selector)).toEqual(expect.arrayContaining(['.app-sidebar-shell', '.sidebar']))
    for (const rule of capped) expect(rule.decls['max-height']).toMatch(/vh$/)
  })
})

describe('lightbox media budget contracts', () => {
  const mediaGrid = readFileSync(new URL('../components/MediaGrid.tsx', import.meta.url), 'utf8')

  // 灯箱的高度预算分叉过一次：CSS 把包裹层压在 74vh，而 VideoPlayer 的默认基准是 90vh，
  // 于是竖屏视频比包裹层高出 (16vh - 104px)，两行播放控件被顶到胶片条底下 —— 点不到播放/全屏/进度。
  it('gives the wrapper and the inner video element one shared height budget', () => {
    expect(value('.lightbox-media', '--lb-video-max')).toBe('74vh')
    expect(value('.lightbox-media .video-player-wrap', 'max-height')).toBe('var(--lb-video-max)')
  })

  it('hands that same budget to every VideoPlayer instance', () => {
    const usages = mediaGrid.match(/<VideoPlayer\b[^>]*>/g) ?? []
    expect(usages.length).toBeGreaterThan(0)
    for (const usage of usages) expect(usage).toContain('var(--lb-video-max')
  })

  // 窄屏另有 55vh 的上限：只改媒体查询里的变量，组件那一侧自动跟着走。
  it('narrows the budget on small screens through the same variable', () => {
    const small = []
    css.walkRules(rule => {
      if (rule.parent?.type !== 'atrule' || rule.parent.params !== '(max-width: 920px)') return
      rule.walkDecls('--lb-video-max', declaration => { small.push(declaration.value) })
    })
    expect(small).toContain('55vh')
  })
})
