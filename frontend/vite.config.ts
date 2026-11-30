import { createRequire } from 'node:module'
import { defineConfig, normalizePath } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'
import { viteStaticCopy } from 'vite-plugin-static-copy'

const require = createRequire(import.meta.url)
const pdfAssets = path.dirname(require.resolve('pdfjs-dist/package.json'))
const { version: pdfVersion } = require('pdfjs-dist/package.json') as { version: string }

// https://vitejs.dev/config/
export default defineConfig({
  plugins: [
    react(),
    viteStaticCopy({
      targets: ['cmaps', 'standard_fonts', 'iccs', 'wasm'].map((directory) => ({
        src: normalizePath(path.join(pdfAssets, directory)),
        dest: `assets/pdfjs-${pdfVersion}`,
      })),
    }),
  ],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
      'konva': path.resolve(__dirname, 'node_modules/konva'),
      'react-konva': path.resolve(__dirname, 'node_modules/react-konva'),
    },
  },
  server: {
    port: 5173,
    host: true,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
})

