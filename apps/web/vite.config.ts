import solid from '@solidjs/vite-plugin';
import { resolve } from 'node:path';
import { readFileSync } from 'node:fs';
import { defineConfig } from 'vitest/config';
import { workSources } from './scripts/work-sources.ts';

const api = process.env.AOITALK_API_ORIGIN;
// scripts/qa_web.py signs in, so that a check of the screen needs no password.
const qa = process.env.AOITALK_QA_COOKIE;
export default defineConfig({
  base: './',
  ssr: { noExternal: ['@solidjs/web', 'solid-js', '@solidjs/signals'] },
  ...(process.env.VITE_CACHE_DIR && { cacheDir: process.env.VITE_CACHE_DIR }),
  plugins: [
    workSources(),
    {
      name: 'kohaku-graph-elklayout',
      enforce: 'pre',
      apply: 'build',
      load(id) {
        if (!id.endsWith('/shared/kohaku/graph.js?url')) return;
        // ELK's Browserify table and its require() calls use relative file
        // names for modules already inside the bundle. Give them internal IDs
        // so that the Web asset verifier only sees real URLs.
        const source = readFileSync(id.slice(0,-4), 'utf8')
          .replaceAll('"./elk-api.js"', '"elk:api"')
          .replaceAll('"./elk-worker.min.js"', '"elk:worker"');
        const ref = this.emitFile({type:'asset', name:'graph.js', source});
        return 'export default import.meta.ROLLUP_FILE_URL_' + ref;
      },
    },
    solid({ start: true, diagnostics: true }),
    {
      name: 'aoitalk-local-build-output',
      enforce: 'post',
      configEnvironment(name, config) {
        const output = process.env.AOITALK_WEB_OUT_DIR;
        if (!output || (name !== 'client' && name !== 'ssr')) return;
        config.build ??= {};
        config.build.outDir = resolve(output, name === 'client' ? 'client' : 'server');
        config.build.emptyOutDir = false;
      },
    },
  ],
  server: {
    host: '127.0.0.1',
    port: 0,
    ...(api && { proxy: {
      '^/(at/)?(api/|ws(\\?|$))': {
        target: api, ws: true, ...(qa && { headers: { cookie: qa, 'X-AoiTalk-QA': '1' } }), rewrite: (path: string) => path.replace(/^\/at\//, '/'),
      },
    } }),
  },
  build: { target: 'esnext', assetsInlineLimit: 0 },
  test: {
    environment: 'jsdom',
    // Reuse the jsdom worker without sharing each test file's JS realm.
    pool: 'vmThreads',
    maxWorkers: 1,
    setupFiles: ['./vitest-setup.ts'],
  },
});
