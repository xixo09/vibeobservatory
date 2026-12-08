import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  // Relative asset URLs: the same build works at / and behind a proxy sub-path (nginx, Caddy, tailscale serve…).
  base: './',
  plugins: [react()],
  build: {
    // One bundle served from localhost: splitting it would not make the first load faster.
    chunkSizeWarningLimit: 1024,
    rolldownOptions: {
      onwarn(warning, defaultHandler) {
        // react-compiler-runtime ships a "use no memo" directive that is meaningless once bundled.
        if (warning.code === 'MODULE_LEVEL_DIRECTIVE' && warning.id?.includes('node_modules')) return
        defaultHandler(warning)
      },
    },
  },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8765',
      '/ws': { target: 'ws://127.0.0.1:8765', ws: true },
    },
  },
})
