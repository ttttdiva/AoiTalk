import { hash } from 'node:crypto';
import { basename, relative } from 'node:path';
import { crc32 } from 'node:zlib';
import { normalizePath, parseSync, Visitor, type Plugin } from 'vite';

type Entry = { path: string; components: Record<string, string> };
const manifest = 'assets/work-sources.json';
const placeholder = '__AOITALK_WORK_SOURCE_TABLE__';

// Run before Solid. Static attributes stay in its templates, with no per-render JS.
export function markElements(code: string, path: string) {
  const id = crc32(code, crc32(path));
  const components: Entry['components'] = {};
  const names = [basename(path, '.tsx')];
  let line = 1, start = 0, next = code.indexOf('\n');
  let marked = '', cursor = 0;
  const { program } = parseSync(path, code);
  new Visitor({
    FunctionDeclaration(node) {
      names.push(node.id?.name || names.at(-1)!);
    },
    'FunctionDeclaration:exit'() { names.pop(); },
    VariableDeclarator(node) {
      const name = node.id.type === 'Identifier' ? node.id.name : '';
      names.push(/^[A-Z]/.test(name) ? name : names.at(-1)!);
    },
    'VariableDeclarator:exit'() { names.pop(); },
    JSXOpeningElement({ name, start: offset, attributes }) {
      if (name.type !== 'JSXIdentifier' || !/^[a-z]/.test(name.name)) return;
      if (attributes.some(a => a.type === 'JSXAttribute' && a.name.name === 'data-source')) return;
      while (next !== -1 && next < offset) {
        line++;
        start = next + 1;
        next = code.indexOf('\n', start);
      }
      const key = `${line}:${offset - start + 1}`;
      components[key] = names.at(-1)!;
      marked += code.slice(cursor, name.end) + ` data-source="${id}:${key}"`;
      cursor = name.end;
    },
  }).visit(program);
  if (cursor) return { code: marked + code.slice(cursor), id, entry: { path, components } };
}

export function workSources() {
  let root = '';
  let enabled = false;
  let url = '';
  const files: Record<number, Entry> = {};
  return {
    name: 'aoitalk-work-sources',
    enforce: 'pre',
    configResolved(config) {
      root = config.root;
      enabled = config.mode !== 'test' && config.env.VITE_AOITALK_PROFILE !== 'enterprise';
      config.env.VITE_WORK_SOURCES = !enabled ? '' : config.command === 'serve' ? './' + manifest : placeholder;
    },
    transform(code, id) {
      if (!enabled || !id.endsWith('.tsx')) return;
      const file = normalizePath(relative(root, id));
      // The prerender-only document shell has no corresponding client module.
      if (!file.startsWith('src/') || file === 'src/Document.tsx' || file.endsWith('.test.tsx')) return;
      const result = markElements(code, 'apps/web/' + file);
      if (!result) return;
      const previous = files[result.id];
      if (previous && previous.path !== result.entry.path) this.error('画面のソース番号が重複しています。');
      files[result.id] = result.entry;
      return { code: result.code, map: null };
    },
    configureServer(server) {
      if (!enabled) return;
      server.middlewares.use('/' + manifest, (_request, response) => {
        response.setHeader('Content-Type', 'application/json');
        response.setHeader('Cache-Control', 'no-store');
        response.end(JSON.stringify(files));
      });
    },
    // Retained generations can only serve their own immutable /assets/ URLs.
    renderStart() {
      if (enabled && this.environment.name === 'client') {
        const source = JSON.stringify(files);
        const fileName = `assets/work-sources-${hash('sha256', source).slice(0, 16)}.json`;
        this.emitFile({ type: 'asset', fileName, source });
        url = './' + fileName;
      }
    },
    renderChunk(code) {
      if (enabled && code.includes(placeholder)) return code.replaceAll(placeholder, url);
    },
  } satisfies Plugin;
}
