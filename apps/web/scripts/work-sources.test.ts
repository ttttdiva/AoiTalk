import { resolve } from 'node:path';
import { normalizePath } from 'vite';
import { expect, test } from 'vitest';
import { markElements, workSources } from './work-sources';

const path = 'apps/web/src/Example.tsx';

test('部品の入れ子と同じ行の要素を元の行・列で区別する', () => {
  const source = [
    'function Panel() {',
    '  const Row = () => <input />;',
    '  return <div>日本語<Row/><button/></div>;',
    '}',
  ].join('\r\n');
  const marked = markElements(source, path)!;
  expect(marked.entry).toEqual({ path, components: { '2:21': 'Row', '3:10': 'Panel', '3:24': 'Panel' } });
  expect(marked.code).toContain(`<Row/><button data-source="${marked.id}:3:24"/>`);
  expect(marked.code.replace(/ data-source="[\d:]+"/g, '')).toBe(source);
  expect(markElements(source, path)?.id).toBe(marked.id);
  expect(markElements(source, 'apps/web/src/Other.tsx')?.id).not.toBe(marked.id);
  expect(markElements('const sample = "<button/>"', path)).toBeUndefined();
});

test.each(['personal', 'enterprise'])('%s の配布物に含まれる印と対応表を照合する', profile => {
  const plugin = workSources();
  let table: { fileName: string; source: string } | undefined;
  const context = {
    environment: { name: 'client' },
    emitFile(asset: typeof table) { table = asset; },
  };
  const env = { VITE_AOITALK_PROFILE: profile, VITE_WORK_SOURCES: '' };
  const config = { root: process.cwd(), env, command: 'build', mode: 'production' };
  Reflect.apply(plugin.configResolved, context, [config]);
  const file = normalizePath(resolve('src/Example.tsx'));
  expect(Reflect.apply(plugin.transform, context, ['const View = () => <html/>', normalizePath(resolve('src/Document.tsx'))])).toBeUndefined();
  const output = Reflect.apply(plugin.transform, context, ['function Test() { return <p/> }', file]);
  Reflect.apply(plugin.renderStart, context, []);
  if (profile === 'enterprise') {
    expect(table).toBeUndefined();
    expect(output).toBeUndefined();
    expect(env.VITE_WORK_SOURCES).toBe('');
  } else {
    expect(table?.fileName).toMatch(/^assets\/work-sources-[a-f0-9]+\.json$/);
    expect(Reflect.apply(plugin.renderChunk, context, [env.VITE_WORK_SOURCES])).toBe('./' + table!.fileName);
    const id = output.code.match(/data-source="(\d+):/)[1];
    expect(JSON.parse(table!.source)[id]?.path).toBe(path);
  }
});
