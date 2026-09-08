import { useEffect, useState } from 'react'

/**
 * 特效总开关（持久化在 localStorage `cw_effects`）。
 *
 * 为什么需要它：所有指针特效（3D 倾斜 / 光斑 / 氛围光晕 / 磁吸 / 视频悬停预览）
 * 此前都依赖 `prefers-reduced-motion`。Windows 的「调整为最佳性能」、远程桌面、
 * 部分节能设置会让系统上报 reduce，于是整个界面变得毫无动效，用户会以为特效没了。
 * 现在默认**开启**，用户可在命令栏一键关闭；关闭时同时停掉 JS 特效与 CSS 动画。
 */
const STORAGE_KEY = 'cw_effects'

let enabled = true
const listeners = new Set<(v: boolean) => void>()

function applyToDom() {
  try {
    document.documentElement.dataset.effects = enabled ? 'on' : 'off'
  } catch {}
}

/** 渲染前调用一次：读取偏好并写入 <html data-effects>。返回当前状态。 */
export function initEffects(): boolean {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY)
    if (stored === '0') enabled = false
    else enabled = true
  } catch {
    enabled = true
  }
  applyToDom()
  return enabled
}

export function getEffectsEnabled(): boolean {
  return enabled
}

export function setEffectsEnabled(next: boolean): void {
  if (enabled === next) return
  enabled = next
  try { window.localStorage.setItem(STORAGE_KEY, next ? '1' : '0') } catch {}
  applyToDom()
  listeners.forEach(fn => { try { fn(next) } catch {} })
}

export function subscribeEffects(fn: (v: boolean) => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

/** 订阅式读取：切换开关时组件会重新渲染并重新挂载/卸载特效。 */
export function useEffectsEnabled(): boolean {
  const [value, setValue] = useState(enabled)
  useEffect(() => subscribeEffects(setValue), [])
  return value
}
