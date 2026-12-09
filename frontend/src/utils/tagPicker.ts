/**
 * 标签选择器的纯逻辑（标签处理页面的「操作」一半）。
 *
 * 为什么抽出来：分组 / 搜索 / 键盘顺序 / 「只搜出一条」的快捷判定全是纯函数，
 * 组件里只留渲染与副作用，才能被 vitest 逐条钉住 —— 这类操作一旦错位，
 * 表现是「回车没反应」「焦点跳到别的标签」，肉眼很难复现。
 */

export type TagLike = {
  id: string
  name: string
  category_name?: string | null
}

export type TagGroup<T extends TagLike = TagLike> = {
  /** 分组键（= 分类名，未分类统一为「未分类」） */
  key: string
  label: string
  tags: T[]
}

export const UNCATEGORIZED_TAG_GROUP = '未分类'

/** 搜索：标签名 + 分类名都参与匹配，大小写不敏感，首尾空白不算有效输入。 */
export function matchesTagQuery(tag: TagLike, query: string): boolean {
  const q = query.trim().toLowerCase()
  if (!q) return true
  return `${tag.name}${tag.category_name ?? ''}`.toLowerCase().includes(q)
}

/**
 * 过滤 + 按分类分组。分组顺序沿用「首次出现」的顺序（后端已按分类 sort_order 排好），
 * 不重排 —— 重排会让用户在搜索时看到分类位置跳来跳去。
 */
export function filterTagGroups<T extends TagLike>(tags: T[], query: string): TagGroup<T>[] {
  const groups = new Map<string, TagGroup<T>>()
  for (const tag of tags) {
    if (!matchesTagQuery(tag, query)) continue
    const label = tag.category_name || UNCATEGORIZED_TAG_GROUP
    let group = groups.get(label)
    if (!group) {
      group = { key: label, label, tags: [] }
      groups.set(label, group)
    }
    group.tags.push(tag)
  }
  return Array.from(groups.values())
}

/** 平铺顺序（= 上下方向键的行走顺序），分组标签页里视觉顺序与它一致。 */
export function flatTagIds(groups: TagGroup[]): string[] {
  const ids: string[] = []
  for (const group of groups) for (const tag of group.tags) ids.push(tag.id)
  return ids
}

/** 方向键移动：首尾循环，空列表恒为 -1（调用方据此不发焦点）。 */
export function nextFocusIndex(current: number, delta: number, total: number): number {
  if (total <= 0) return -1
  if (current < 0) return delta > 0 ? 0 : total - 1
  return (current + delta + total * 2) % total
}

/**
 * 「只搜出一条」的直接应用：搜索框里回车时，用户显然只想要那一条。
 * 0 条或多于 1 条都返回 null —— 多义时必须让用户自己挑，不能替他猜。
 */
export function onlyMatch<T extends TagLike>(groups: TagGroup<T>[]): T | null {
  const all = groups.flatMap(group => group.tags)
  return all.length === 1 ? all[0] : null
}

/** 已选摘要：「婚礼、白纱 +2」；未选返回空串（按钮文案由组件决定）。 */
export function selectionSummary(names: string[], max = 3): string {
  const list = names.filter(Boolean)
  if (list.length === 0) return ''
  const head = list.slice(0, Math.max(1, max))
  const rest = list.length - head.length
  return rest > 0 ? `${head.join('、')} +${rest}` : head.join('、')
}

/** 应用结果的提示文案：「添加 3 个标签」/「移除 2 个标签」 */
export function applyLabel(mode: 'add' | 'remove', count: number): string {
  const verb = mode === 'add' ? '添加' : '移除'
  return count > 0 ? `${verb} ${count} 个标签` : verb
}
