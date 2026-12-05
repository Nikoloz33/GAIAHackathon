import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The browser only talks to our own backends (never to the bank API). Same-origin proxies keep SSE simple.
// Targets come from the same env vars as the Python services (docker compose sets them); default: localhost.
const env = (globalThis as any).process?.env ?? {}
const svc = (port: number, prefix: string) => ({
  target: env[({ 8002: 'CONTROL_URL', 8003: 'MERCHANTS_URL', 8004: 'AGENT_URL', 8005: 'NOTIFIER_URL' } as Record<number, string>)[port]] ?? `http://localhost:${port}`,
  changeOrigin: true,
  rewrite: (p: string) => p.replace(new RegExp(`^${prefix}`), ''),
})

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      '/api/agent': svc(8004, '/api/agent'),
      '/api/control': svc(8002, '/api/control'),
      '/api/notifier': svc(8005, '/api/notifier'),
      '/api/merchants': svc(8003, '/api/merchants'),
    },
  },
})
