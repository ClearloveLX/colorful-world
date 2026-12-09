import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'

import { fetchCurrentPassword, validatePassword } from '../api'
import { useMagnetic } from '../hooks/useMagnetic'
import { useEffectsEnabled } from '../utils/effects'
import { caretRatio, energyDots, lockEnergy, parallaxOffset, scrambleText } from '../utils/lockMotion'
import { clamp01, rafThrottle, tiltFromPointer } from '../utils/motion'
import DigitileWhale from './DigitileWhale'
import ParticleWhale from './ParticleWhale'
import WhaleMark from './WhaleMark'

const UNLOCK_MS = 680
const MAX_TILT = 5.5
const ENERGY_DOTS = 12
const IDLE_MS = 5200
const EYEBROW_IDLE = 'COLORFULWORLD'
const EYEBROW_UNLOCK = 'ACCESS GRANTED'

/** 向全屏粒子场广播一次冲击波（ParticleWhale 监听 cw:burst）。 */
function burstAt(x: number, y: number, radius: number, force: number) {
  window.dispatchEvent(new CustomEvent('cw:burst', { detail: { x, y, radius, force } }))
}

function buzz(pattern: number | number[]) {
  try {
    if (typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') navigator.vibrate(pattern)
  } catch {}
}

type Phase = 'idle' | 'checking' | 'unlocking'
type Tone = 'blue' | 'error'

/** 一次性涟漪：扩散结束由 animationend 自己摘掉，不需要额外定时器。 */
type Ripple = { id: number; x: number; y: number; size: number; tone: Tone; delay: number }

type Props = {
  onUnlock: () => void
}

/**
 * 锁屏页：在原有粒子鲸鱼 / 数字瓦片 / 玻璃卡片基础上叠加交互层。
 *
 * 背景：粒子鲸鱼 + 数字瓦片鲸鱼 + 极光光斑（跟随指针，screen 混合）+ 指针视差。
 * 卡片：3D 视差 + 光斑跟随指针（外层 .lock-card 固定命中区，内层负责 transform，
 *   透视放在父级 —— 与卡片 3D 倾斜同一套防漂移约定）。
 * 交互：敲键涟漪 + 能量节点 + 粒子冲击波、按住眼睛看密码、鲸鱼标记彩蛋、
 *   点击空白处聚焦并激起涟漪、空闲呼吸、失败抖动 / 红环 / 标题故障字、
 *   成功解码文字 + 三连冲击波 + 卡片升空。
 *
 * 所有指针特效统一由 useEffectsEnabled() 开关控制（不要直接判断
 * prefers-reduced-motion，见 utils/effects.ts 说明）。
 */
export default function LockScreen({ onUnlock }: Props) {
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const [capsOn, setCapsOn] = useState(false)
  const [phase, setPhase] = useState<Phase>('idle')
  const [shake, setShake] = useState(0)
  const [pulse, setPulse] = useState<{ id: number; x: number; tone: Tone } | null>(null)
  const [ripples, setRipples] = useState<Ripple[]>([])
  const [presses, setPresses] = useState<Ripple[]>([])
  const [peek, setPeek] = useState(false)
  const [awake, setAwake] = useState(0)
  const [idle, setIdle] = useState(false)

  const effects = useEffectsEnabled()
  const inputRef = useRef<HTMLInputElement | null>(null)
  const cardRef = useRef<HTMLFormElement | null>(null)
  const overlayRef = useRef<HTMLDivElement | null>(null)
  const eyebrowRef = useRef<HTMLDivElement | null>(null)
  const auroraGlowRef = useRef<HTMLSpanElement | null>(null)
  const auroraCoreRef = useRef<HTMLSpanElement | null>(null)
  const markRef = useRef<HTMLButtonElement | null>(null)
  const awakeTimerRef = useRef<number | null>(null)
  const pulseIdRef = useRef(0)
  const rippleIdRef = useRef(0)
  const timersRef = useRef<number[]>([])
  const lastActiveRef = useRef(0)
  const onUnlockRef = useRef(onUnlock)
  onUnlockRef.current = onUnlock
  const submitRef = useMagnetic<HTMLButtonElement>(0.06, 60)

  const energy = lockEnergy(code.length)
  const dots = useMemo(() => energyDots(code.length, ENERGY_DOTS), [code.length])
  const revealing = peek && phase === 'idle'
  const isIdle = idle && phase === 'idle'

  /** 统一登记定时器，卸载时一并清掉，避免卸载后回调。 */
  const later = useCallback((fn: () => void, ms: number) => {
    const id = window.setTimeout(() => {
      timersRef.current = timersRef.current.filter(t => t !== id)
      fn()
    }, ms)
    timersRef.current.push(id)
  }, [])

  useEffect(() => () => {
    if (awakeTimerRef.current) window.clearTimeout(awakeTimerRef.current)
    timersRef.current.forEach(t => window.clearTimeout(t))
    timersRef.current = []
  }, [])

  // 密码长度 → 光环亮度与转速；写到外层，内层及后代通过继承读取
  useEffect(() => {
    const card = cardRef.current
    if (!card) return
    card.style.setProperty('--lock-energy', energy.toFixed(3))
    card.style.setProperty('--lock-ring-dur', `${(7 - energy * 4).toFixed(2)}s`)
  }, [energy])

  const tiltWrite = useMemo(() => rafThrottle((x: number, y: number) => {
    const card = cardRef.current
    if (!card) return
    const t = tiltFromPointer(x, y, card.getBoundingClientRect(), MAX_TILT)
    card.style.setProperty('--lock-rx', `${t.rx}deg`)
    card.style.setProperty('--lock-ry', `${t.ry}deg`)
    card.style.setProperty('--lock-mx', `${t.mx}%`)
    card.style.setProperty('--lock-my', `${t.my}%`)
    card.style.setProperty('--lock-glare', '1')
  }), [])

  const resetTilt = useCallback(() => {
    tiltWrite.cancel()
    const card = cardRef.current
    if (!card) return
    card.classList.remove('is-tilting')
    card.style.setProperty('--lock-rx', '0deg')
    card.style.setProperty('--lock-ry', '0deg')
    card.style.setProperty('--lock-mx', '50%')
    card.style.setProperty('--lock-my', '50%')
    card.style.setProperty('--lock-glare', '0')
  }, [tiltWrite])

  // 背景层视差：整屏指针移动都驱动（不再只在卡片上生效）
  const parallaxWrite = useMemo(() => rafThrottle((x: number, y: number) => {
    const overlay = overlayRef.current
    if (!overlay) return
    const p = parallaxOffset(
      x / Math.max(1, window.innerWidth),
      y / Math.max(1, window.innerHeight),
      Math.min(30, window.innerWidth * 0.02),
      Math.min(22, window.innerHeight * 0.02),
    )
    overlay.style.setProperty('--lock-bgx', `${p.x}px`)
    overlay.style.setProperty('--lock-bgy', `${p.y}px`)
  }), [])

  const resetParallax = useCallback(() => {
    parallaxWrite.cancel()
    const overlay = overlayRef.current
    if (!overlay) return
    overlay.style.setProperty('--lock-bgx', '0px')
    overlay.style.setProperty('--lock-bgy', '0px')
  }, [parallaxWrite])

  useEffect(() => {
    if (!effects) return
    const card = cardRef.current
    if (!card) return
    const onMove = (e: PointerEvent) => {
      if (e.pointerType && e.pointerType !== 'mouse') return
      if (!card.classList.contains('is-tilting')) card.classList.add('is-tilting')
      tiltWrite(e.clientX, e.clientY)
    }
    const onLeave = () => resetTilt()
    card.addEventListener('pointermove', onMove)
    card.addEventListener('pointerleave', onLeave)
    return () => {
      card.removeEventListener('pointermove', onMove)
      card.removeEventListener('pointerleave', onLeave)
      resetTilt()
    }
  }, [effects, tiltWrite, resetTilt])

  /** 进入按钮的指针光斑：只写 CSS 变量，命中矩形误差 ≤4px（磁吸位移上限）。 */
  const btnGlareWrite = useMemo(() => rafThrottle((x: number, y: number) => {
    const el = submitRef.current
    if (!el) return
    const r = el.getBoundingClientRect()
    const mx = clamp01((x - r.left) / Math.max(1, r.width)) * 100
    const my = clamp01((y - r.top) / Math.max(1, r.height)) * 100
    el.style.setProperty('--btn-mx', `${mx.toFixed(1)}%`)
    el.style.setProperty('--btn-my', `${my.toFixed(1)}%`)
  }), [])

  useEffect(() => {
    if (!effects) return
    const el = submitRef.current
    if (!el) return
    const onMove = (e: PointerEvent) => {
      if (e.pointerType && e.pointerType !== 'mouse') return
      btnGlareWrite(e.clientX, e.clientY)
    }
    const onLeave = () => {
      btnGlareWrite.cancel()
      el.style.setProperty('--btn-mx', '50%')
      el.style.setProperty('--btn-my', '50%')
    }
    el.addEventListener('pointermove', onMove)
    el.addEventListener('pointerleave', onLeave)
    return () => {
      el.removeEventListener('pointermove', onMove)
      el.removeEventListener('pointerleave', onLeave)
    }
  }, [effects, btnGlareWrite])

  /** 极光光斑：rAF 缓动跟随指针，停下后自动停帧（不常驻占用 GPU）。 */
  useEffect(() => {
    if (!effects) return
    const glow = auroraGlowRef.current
    const core = auroraCoreRef.current
    if (!glow || !core) return

    let tx = window.innerWidth * 0.5
    let ty = window.innerHeight * 0.42
    let x = tx
    let y = ty
    let frame: number | null = null
    let settled = 0
    let visible = false

    const tick = () => {
      frame = null
      x += (tx - x) * 0.12
      y += (ty - y) * 0.12
      glow.style.transform = `translate3d(${x.toFixed(2)}px, ${y.toFixed(2)}px, 0)`
      core.style.transform = `translate3d(${(x + (tx - x) * 0.55).toFixed(2)}px, ${(y + (ty - y) * 0.55).toFixed(2)}px, 0)`
      if (Math.abs(tx - x) > 0.4 || Math.abs(ty - y) > 0.4) {
        settled = 0
        frame = requestAnimationFrame(tick)
      } else if (settled++ < 3) {
        frame = requestAnimationFrame(tick)
      }
    }
    const kick = () => { if (frame === null) frame = requestAnimationFrame(tick) }
    const show = (on: boolean) => {
      if (visible === on) return
      visible = on
      glow.style.opacity = on ? '1' : '0'
      core.style.opacity = on ? '1' : '0'
    }
    const onMove = (e: PointerEvent) => {
      if (e.pointerType && e.pointerType !== 'mouse') return
      tx = e.clientX
      ty = e.clientY
      show(true)
      kick()
    }
    const onLeave = () => show(false)

    window.addEventListener('pointermove', onMove, { passive: true })
    window.addEventListener('pointerleave', onLeave)
    return () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerleave', onLeave)
      if (frame !== null) cancelAnimationFrame(frame)
    }
  }, [effects])

  /** 空闲检测：5s 没有指针 / 键盘动作 → 卡片进入呼吸状态。 */
  useEffect(() => {
    if (!effects) { setIdle(false); return }
    lastActiveRef.current = performance.now()
    const onActivity = () => {
      lastActiveRef.current = performance.now()
      // 立即退出呼吸态，不用等下一次轮询（值未变时 React 会自动跳过重渲染）
      setIdle(false)
    }
    window.addEventListener('pointermove', onActivity, { passive: true })
    window.addEventListener('pointerdown', onActivity)
    window.addEventListener('keydown', onActivity)
    const timer = window.setInterval(() => {
      setIdle(performance.now() - lastActiveRef.current > IDLE_MS)
    }, 900)
    return () => {
      window.removeEventListener('pointermove', onActivity)
      window.removeEventListener('pointerdown', onActivity)
      window.removeEventListener('keydown', onActivity)
      window.clearInterval(timer)
    }
  }, [effects])

  /** 解锁成功：ACCESS GRANTED 逐字解码（直接写 textContent，避免逐帧 setState）。 */
  useLayoutEffect(() => {
    const el = eyebrowRef.current
    if (!el) return
    if (phase !== 'unlocking') {
      el.textContent = EYEBROW_IDLE
      return
    }
    if (!effects) {
      el.textContent = EYEBROW_UNLOCK
      return
    }
    const start = performance.now()
    let tick = 0
    let frame = requestAnimationFrame(function step() {
      const p = clamp01((performance.now() - start) / UNLOCK_MS)
      el.textContent = scrambleText(EYEBROW_UNLOCK, p, 17, Math.floor(tick++ / 2))
      if (p < 1) frame = requestAnimationFrame(step)
    })
    return () => cancelAnimationFrame(frame)
  }, [phase, effects])

  // 预取访问码写入 localStorage 供用户查看；输入框始终由用户手动输入，不自动填充（必需功能，用户指定不可移除）
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const r = await fetchCurrentPassword()
        if (!alive) return
        window.localStorage.setItem('cw_access_code', String(r.code || ''))
      } catch {}
    })()
    return () => { alive = false }
  }, [])

  // 未聚焦时直接敲键盘 → 自动聚焦输入框；Esc 直接清空（锁屏「直接输入」手感）
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return
      const input = inputRef.current
      if (!input || input.disabled || document.activeElement === input) return
      // 焦点在按钮上时不要抢走 Enter / Space：那是按钮自己的激活键
      // （提示条的「进入 / 清空」、密码窥视的键盘切换都靠它）
      if (document.activeElement instanceof HTMLButtonElement && (e.key === 'Enter' || e.key === ' ')) return
      if (e.key === 'Escape') {
        setCode('')
        setError('')
        input.focus()
        return
      }
      if (e.key.length === 1 || e.key === 'Backspace' || e.key === 'Enter') input.focus()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  const spawnRipples = useCallback((x: number, y: number, tone: Tone = 'blue') => {
    if (!effects) return
    const a = ++rippleIdRef.current
    const b = ++rippleIdRef.current
    setRipples(prev => [
      ...prev.slice(-10),
      { id: a, x, y, size: 130, tone, delay: 0 },
      { id: b, x, y, size: 220, tone, delay: 0.11 },
    ])
  }, [effects])

  const dropRipple = useCallback((id: number) => {
    setRipples(prev => prev.filter(r => r.id !== id))
  }, [])

  const dropPress = useCallback((id: number) => {
    setPresses(prev => prev.filter(r => r.id !== id))
  }, [])

  const syncCaps = useCallback((e: React.KeyboardEvent<HTMLInputElement>) => {
    setCapsOn(e.getModifierState('CapsLock'))
  }, [])

  const onCodeChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const next = e.target.value
    setCode(next)
    if (error) setError('')
    if (!effects) return
    const input = inputRef.current
    if (!input) return
    const rect = input.getBoundingClientRect()
    const ratio = caretRatio(Math.max(1, next.length), 11, rect.width)
    setPulse({ id: ++pulseIdRef.current, x: ratio, tone: 'blue' })
    burstAt(rect.left + rect.width * ratio, rect.top + rect.height / 2, 130, 5)
  }

  const reject = (message: string) => {
    setPhase('idle')
    setError(message)
    setShake(s => s + 1)
    if (effects) {
      const input = inputRef.current
      if (input) {
        const rect = input.getBoundingClientRect()
        setPulse({ id: ++pulseIdRef.current, x: 0.5, tone: 'error' })
        spawnRipples(rect.left + rect.width / 2, rect.top + rect.height / 2, 'error')
      }
      buzz(30)
    }
    // 输入框在 checking 期间是 disabled，等重新启用后再选中，方便直接重输
    window.requestAnimationFrame(() => inputRef.current?.select())
  }

  const handleSubmit = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    if (phase !== 'idle') return
    const value = code.trim()
    if (!value) {
      setError('请输入访问密码')
      setShake(s => s + 1)
      inputRef.current?.focus()
      return
    }
    setError('')
    setPhase('checking')
    try {
      const r = await validatePassword(value)
      if (r.ok) {
        setPhase('unlocking')
        const card = cardRef.current
        if (card && effects) {
          const rect = card.getBoundingClientRect()
          const cx = rect.left + rect.width / 2
          const cy = rect.top + rect.height / 2
          // 三连冲击波：一次比一次远，把整片粒子场推开
          burstAt(cx, cy, 460, 22)
          later(() => burstAt(cx, cy, 760, 30), 140)
          later(() => burstAt(cx, cy, 980, 16), 300)
        }
        buzz([12, 40, 26])
        later(() => onUnlockRef.current(), UNLOCK_MS)
      } else {
        reject('密码错误或已过期')
      }
    } catch {
      reject('请求失败，请稍后重试')
    }
  }

  /** 鲸鱼标记彩蛋：连点能量叠加，第 3 下起触发「鲸跃」。 */
  const onMarkClick = () => {
    const combo = awake + 1
    const mark = markRef.current
    if (mark && effects) {
      const rect = mark.getBoundingClientRect()
      const cx = rect.left + rect.width / 2
      const cy = rect.top + rect.height / 2
      burstAt(cx, cy, 150 + combo * 130, 8 + combo * 7)
      spawnRipples(cx, cy, 'blue')
    }
    setAwake(combo)
    if (awakeTimerRef.current) window.clearTimeout(awakeTimerRef.current)
    awakeTimerRef.current = window.setTimeout(() => setAwake(0), 1600)
  }

  const onCardPointerDown = (e: React.PointerEvent) => {
    if (!effects) return
    const card = cardRef.current
    if (!card) return
    const rect = card.getBoundingClientRect()
    const id = ++rippleIdRef.current
    setPresses(prev => [...prev.slice(-4), {
      id,
      x: e.clientX - rect.left,
      y: e.clientY - rect.top,
      size: 18,
      tone: 'blue',
      delay: 0,
    }])
  }

  const onOverlayPointerMove = (e: React.PointerEvent) => {
    if (e.pointerType && e.pointerType !== 'mouse') return
    parallaxWrite(e.clientX, e.clientY)
  }

  const onOverlayPointerDown = (e: React.PointerEvent) => {
    if (phase !== 'idle') return
    const card = cardRef.current
    if (card && e.target instanceof Node && card.contains(e.target)) return
    // 阻止指针事件的默认行为：否则随后的 mousedown 会把焦点抢到 body，
    // 我们刚 focus() 的输入框立刻失焦（点击空白处无法直接打字）。
    e.preventDefault()
    spawnRipples(e.clientX, e.clientY, 'blue')
    inputRef.current?.focus()
  }

  const onCardAnimationEnd = (e: React.AnimationEvent<HTMLDivElement>) => {
    if (e.target !== e.currentTarget) return
    if (e.animationName === 'lockShakeA' || e.animationName === 'lockShakeB') setShake(0)
  }

  const shakeClass = shake === 0 ? '' : shake % 2 === 1 ? ' is-shaking-a' : ' is-shaking-b'
  const innerClass = `lock-card-inner${shakeClass}${phase === 'checking' ? ' is-checking' : ''}${phase === 'unlocking' ? ' is-unlocking' : ''}`
  const energyClass = `lock-energy${code.length >= ENERGY_DOTS ? ' is-full' : ''}${error ? ' is-error' : ''}`

  return (
    <div
      ref={overlayRef}
      className={`lock-overlay${phase === 'unlocking' ? ' is-unlocking' : ''}`}
      onPointerDown={onOverlayPointerDown}
      onPointerMove={onOverlayPointerMove}
      onPointerLeave={resetParallax}
    >
      <ParticleWhale className="lock-whale" showWhale={false} opacity={0.9} />
      <DigitileWhale className="lock-digitile" spin={false} loose={1} />
      <div className="lock-scrim" />
      <div className="lock-aurora" aria-hidden="true">
        <span ref={auroraGlowRef} className="lock-aurora-glow" />
        <span ref={auroraCoreRef} className="lock-aurora-core" />
      </div>
      <div className="lock-ripples" aria-hidden="true">
        {ripples.map(r => (
          <span
            key={r.id}
            className={`lock-ripple${r.tone === 'error' ? ' is-error' : ''}`}
            style={{
              left: r.x,
              top: r.y,
              width: r.size,
              height: r.size,
              marginLeft: -r.size / 2,
              marginTop: -r.size / 2,
              animationDelay: `${r.delay}s`,
            }}
            onAnimationEnd={() => dropRipple(r.id)}
          />
        ))}
      </div>
      <form
        ref={cardRef}
        className={`lock-card${isIdle ? ' is-idle' : ''}`}
        onSubmit={handleSubmit}
        aria-label="访问密码"
      >
        <div className={innerClass} onAnimationEnd={onCardAnimationEnd} onPointerDown={onCardPointerDown}>
          <span className="lock-press" aria-hidden="true">
            {presses.map(p => (
              <span
                key={p.id}
                className="lock-press-dot"
                style={{ left: p.x, top: p.y, width: p.size, height: p.size, marginLeft: -p.size / 2, marginTop: -p.size / 2 }}
                onAnimationEnd={() => dropPress(p.id)}
              />
            ))}
          </span>
          {phase === 'checking' && <span className="lock-scan" aria-hidden="true" />}
          {phase === 'unlocking' && <span className="lock-shockwave" aria-hidden="true" />}
          <div className="lock-brand">
            <button
              ref={markRef}
              type="button"
              className={`lock-mark${awake ? ' is-awake' : ''}${awake >= 3 ? ' is-hyper' : ''}`}
              onClick={onMarkClick}
              aria-label="唤醒鲸鱼"
            >
              <WhaleMark className="lock-brand-mark" />
              {awake > 0 && <span key={awake} className="lock-mark-spark" aria-hidden="true" />}
            </button>
            <div className="lock-brand-copy">
              <div ref={eyebrowRef} className="lock-eyebrow" />
              <div className="lock-title">{phase === 'unlocking' ? '欢迎回来' : '输入密码进入'}</div>
            </div>
          </div>
          <div className="lock-field">
            <div className={`lock-input-wrap${revealing ? ' is-revealing' : ''}`}>
              <input
                ref={inputRef}
                className="lock-input"
                type={revealing ? 'text' : 'password'}
                autoFocus
                aria-label="访问密码"
                aria-invalid={error ? true : undefined}
                aria-describedby={error ? 'lock-error' : undefined}
                autoComplete="off"
                spellCheck={false}
                disabled={phase !== 'idle'}
                value={code}
                onChange={onCodeChange}
                onKeyDown={e => {
                  syncCaps(e)
                  if (e.key === 'Escape') {
                    e.preventDefault()
                    setCode('')
                    setError('')
                  }
                }}
                onKeyUp={syncCaps}
                placeholder="请输入访问密码"
              />
              {pulse && effects && (
                <span
                  key={pulse.id}
                  className={`lock-input-pulse${pulse.tone === 'error' ? ' is-error' : ''}`}
                  style={{ left: `${(pulse.x * 100).toFixed(2)}%` }}
                  aria-hidden="true"
                />
              )}
              <button
                type="button"
                className={`lock-peek${revealing ? ' is-on' : ''}`}
                disabled={phase !== 'idle' || code.length === 0}
                aria-label={revealing ? '松开隐藏密码' : '按住显示密码'}
                aria-pressed={revealing}
                onPointerDown={e => { e.preventDefault(); setPeek(true) }}
                onPointerUp={() => setPeek(false)}
                onPointerCancel={() => setPeek(false)}
                onPointerLeave={() => setPeek(false)}
                onClick={e => { if (e.detail === 0) setPeek(p => !p) }}
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M2.6 12S6.2 5.6 12 5.6 21.4 12 21.4 12 17.8 18.4 12 18.4 2.6 12 2.6 12Z" />
                  <circle cx="12" cy="12" r="3.1" />
                  {revealing && <path d="M4.4 19.6 19.6 4.4" />}
                </svg>
              </button>
            </div>
            <div className={energyClass} aria-hidden="true">
              {dots.map((lit, i) => (
                <span
                  key={i}
                  className={`lock-energy-dot${lit ? ' is-lit' : ''}`}
                  style={{ animationDelay: `${(i % 4) * 18}ms` }}
                />
              ))}
            </div>
            {capsOn && (
              <div className="lock-caps" role="status">
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M12 3 5 11h4v4h6v-4h4L12 3Zm-7 15h14v3H5v-3Z" fill="currentColor" />
                </svg>
                大写锁定已开启
              </div>
            )}
          </div>
          <div className="lock-actions">
            <button
              ref={submitRef}
              className="lock-btn"
              type="submit"
              disabled={phase !== 'idle'}
              aria-busy={phase === 'checking'}
            >
              {phase === 'checking' ? (
                <span className="lock-btn-busy">
                  <span className="lock-spinner" aria-hidden="true" />
                  验证中
                </span>
              ) : phase === 'unlocking' ? '已解锁' : '进入'}
            </button>
          </div>
          {error && <div className="lock-error" id="lock-error" role="alert">{error}</div>}
          <div className="lock-hints">
            <button type="button" className="lock-hint-btn" onClick={() => { void handleSubmit() }}>
              <kbd>Enter</kbd>进入
            </button>
            <button
              type="button"
              className="lock-hint-btn"
              onClick={() => { setCode(''); setError(''); inputRef.current?.focus() }}
            >
              <kbd>Esc</kbd>清空
            </button>
            <span className="lock-hint-static"><kbd>按住</kbd>显示密码</span>
          </div>
        </div>
      </form>
    </div>
  )
}
