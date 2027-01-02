import { resolve } from 'node:path';
import { defineConfig } from 'vite';

// The script is kept with the Android sources; Gradle takes the pictures straight from living/assets.
export default defineConfig({
  root: resolve(import.meta.dirname, 'webview-life'),
  base: './',
  publicDir: false,
  plugins: [{
    name: 'pictures-stay-in-web',
    generateBundle(_options, bundle) {
      for (const name of Object.keys(bundle)) if (name.endsWith('.webp')) delete bundle[name];
    },
  }],
  build: {
    outDir: resolve(import.meta.dirname, '../mobile/app/src/main/assets/life'),
    emptyOutDir: true,
    target: 'es2022',
    assetsInlineLimit: 0,
    modulePreload: false,
    rollupOptions: {
      output: { entryFileNames: 'life.js', chunkFileNames: 'life-[name].js', assetFileNames: 'art/[name][extname]' },
    },
  },
});
