/**
 * 卡片内「控件」的判定：落在这些元素上的按下/点击属于控件自己，卡片封面与瀑布流框选都不该接管。
 *
 * 背景（别删，这是"点定位按钮却误选中卡片"的根因）：
 * 定位按钮只有 64×26，指针在按下过程中飘出按钮时，浏览器会把 click 派发到 mousedown / mouseup
 * 两个目标的**共同祖先**——也就是 .card-cover。于是按钮自己的 onClick 根本不会执行，
 * 点击被当成"点了封面"：多选（编辑）模式下误勾选卡片，普通模式下误开灯箱。
 * 同理，瀑布流的框选也不能从控件上起手，否则手抖几像素就会框住一片卡片。
 */
export const INTERACTIVE_TARGET_SELECTOR = [
  'button',
  'a[href]',
  'input',
  'label',
  'select',
  'textarea',
  'summary',
  '[role="button"]',
  '[role="checkbox"]',
  '[role="link"]',
  '[role="menuitem"]',
  '[role="switch"]',
  '[contenteditable="true"]',
  '[data-no-drag-select]',
].join(',')

/**
 * 命中的交互控件元素（没命中返回 null）。
 * 只依赖 closest()，非 DOM 目标（null / 事件里拿不到元素）一律视作"不是控件"。
 */
export function closestInteractiveTarget(target: unknown): Element | null {
  const el = target as { closest?: (selector: string) => unknown } | null | undefined
  if (!el || typeof el.closest !== 'function') return null
  return (el.closest(INTERACTIVE_TARGET_SELECTOR) as Element | null) ?? null
}

/** target 是否落在交互控件（或其内部）上 */
export function isInteractiveTarget(target: unknown): boolean {
  return closestInteractiveTarget(target) !== null
}
