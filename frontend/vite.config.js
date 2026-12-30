import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { visualizer } from 'rollup-plugin-visualizer'

const target =
  process.env.VITE_PROXY_TARGET ||
  process.env.VITE_API_BASE_URL ||
  'http://127.0.0.1:5003'

const vitePort = Number(process.env.VITE_PORT || 5173)

const attachProxyErrorHandler = (proxy) => {
  proxy.on('error', (err, req, res) => {
    if (!res || res.headersSent) return
    res.writeHead(502, { 'Content-Type': 'application/json' })
    res.end(
      JSON.stringify({
        ok: false,
        error: 'backend_unreachable',
        detail: String(err?.message || err || 'proxy error'),
        path: req?.url || '',
      })
    )
  })
}

export default defineConfig({
  plugins: [
    react(),
    // The bundle report lists the full folder path of every source file, which
    // names the computer that built it. It is only made when ANALYZE is set, and
    // it is never written inside dist/, which is the folder the site serves.
    process.env.ANALYZE &&
      visualizer({ filename: 'bundle-report.html', gzipSize: true, brotliSize: true, template: 'treemap' })
  ],
  build: {
    outDir: 'dist',
    sourcemap: true,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ['react','react-dom'],
        }
      }
    }
  },
  server: {
    host: '127.0.0.1',
    port: vitePort,
    strictPort: true,
    // No hmr.port: the HMR socket then rides on whatever port the server
    // actually listens on. Pinning it to vitePort broke any second dev server
    // started with `--port` (e.g. two worktrees on 5173 and 5174): its page
    // attached to the OTHER server's HMR socket and full-reloaded every few
    // seconds, so data never finished loading.
    hmr: {
      host: '127.0.0.1',
      protocol: 'ws'
    },
    proxy: {
      '/data': { target, changeOrigin: true, configure: attachProxyErrorHandler },
      '/api': { target, changeOrigin: true, xfwd: true, ws: true, configure: attachProxyErrorHandler },
      // Keep legacy sentiment paths working, but route through the main backend proxy target.
      '/api/sentiment': { target, changeOrigin: true, configure: attachProxyErrorHandler },
      '/sentiment': { target, changeOrigin: true, configure: attachProxyErrorHandler },
    }
  },
  preview: { port: vitePort }
})
