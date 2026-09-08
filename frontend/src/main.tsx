import { createRoot } from 'react-dom/client'
import App from './App'
import { initEffects } from './utils/effects'
import './styles.css'

// 渲染前先应用特效开关（写入 <html data-effects>），避免关闭后仍闪一下动画
initEffects()

const rootEl = document.getElementById('root')!
createRoot(rootEl).render(<App />)
