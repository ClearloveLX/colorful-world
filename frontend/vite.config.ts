import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  build: {
    // three.js 随主包一起打包（锁屏首屏即用，避免懒加载二次等待）
    chunkSizeWarningLimit: 900,
  },
  server: {
    port: 4398,
    strictPort: true,
    open: false,
    // WSL / 网络盘（/mnt/d 等）上 inotify 不生效，HMR 会读到旧模块；
    // 设 CHOKIDAR_USEPOLLING=1 时改用轮询监听。Windows 原生开发无需设置。
    watch: process.env.CHOKIDAR_USEPOLLING
      ? { usePolling: true, interval: 300 }
      : undefined,
    proxy: {
      '/api': {
        target: 'http://localhost:4396',
        changeOrigin: true,
      }
    }
  }
})
