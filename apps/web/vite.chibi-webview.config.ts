import { resolve } from 'node:path';
import { defineConfig } from 'vite';

const outDir = process.env.AOITALK_CHIBI_WEBVIEW_OUT_DIR
  ? resolve(process.env.AOITALK_CHIBI_WEBVIEW_OUT_DIR)
  : resolve(import.meta.dirname, 'dist-chibi-webview');

export default defineConfig({
  root: resolve(import.meta.dirname, 'webview-chibi'),
  base: './',
  publicDir: false,
  build: {
    outDir,
    emptyOutDir: true,
    target: 'esnext',
    assetsInlineLimit: 0,
    rollupOptions: {
      input: resolve(import.meta.dirname, 'webview-chibi/index.html'),
    },
  },
  worker: {
    format: 'es',
  },
});
