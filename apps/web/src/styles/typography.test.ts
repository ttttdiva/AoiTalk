import { expect, test } from 'vitest';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { resolve } from 'node:path';

test('ブラウザの基準サイズを維持し、本文・入力・一覧・補足を用途別に指定する', () => {
  const style = document.createElement('style');
  style.textContent = readFileSync('src/styles/base.css', 'utf8');
  document.head.append(style);
  try {
    const rules = Array.from(style.sheet!.cssRules).filter((rule): rule is CSSStyleRule => 'selectorText' in rule);
    const root = rules.find(rule => rule.selectorText === ':root')!.style;
    expect(root.fontSize).toBe('');
    expect(root.fontFamily.split(',').map(part => part.trim().replace(/^['"]|['"]$/g, '')))
      .toEqual(['Inter', 'IBM Plex Sans JP', 'Noto Sans JP', 'Yu Gothic UI', 'system-ui', 'sans-serif']);
    const sizes = ['body', 'item', 'support', 'label', 'heading', 'title', 'dialog-title'];
    const values = sizes.map(name => root.getPropertyValue('--text-' + name).trim());
    expect(values.every(value => value.endsWith('rem'))).toBe(true);
    expect(values.map(value => parseFloat(value) * 16))
      .toEqual([16, 15, 14, 13, 18, 20, 22]);
    for (const [tag, role] of Object.entries({
      body: 'body', input: 'body', textarea: 'body', select: 'body', button: 'item', small: 'support',
    })) {
      const matching = rules.filter(rule => rule.selectorText.split(/,\s*/).includes(tag) && rule.style.fontSize);
      expect(matching.at(-1)?.style.fontSize).toBe('var(--text-' + role + ')');
    }
  } finally {
    style.remove();
  }
});

test('fonts.css が参照する woff2 ファイルとライセンス文書がすべて揃っており、base.css からは読み込まない', () => {
  const baseCss = readFileSync('src/styles/base.css', 'utf8');
  expect(baseCss).not.toMatch(/fonts\.css|\.woff2/i);

  const fontsCss = readFileSync('src/styles/fonts.css', 'utf8');
  const refs = Array.from(fontsCss.matchAll(/url\(\s*['"]?([^'")]+)['"]?\s*\)/g), m => m[1]!);
  expect(refs.length).toBeGreaterThan(0);

  const stylesDir = resolve('src/styles');
  const referenced = new Set<string>();
  for (const ref of refs) {
    expect(ref.startsWith('./fonts/')).toBe(true);
    expect(ref.endsWith('.woff2')).toBe(true);
    const full = resolve(stylesDir, ref);
    expect(existsSync(full), `missing font file: ${ref}`).toBe(true);
    expect(statSync(full).size, `empty font file: ${ref}`).toBeGreaterThan(0);
    referenced.add(ref.slice('./fonts/'.length));
  }

  const diskWoff2 = new Set(readdirSync(resolve(stylesDir, 'fonts')).filter(name => name.endsWith('.woff2')));
  expect(diskWoff2).toEqual(referenced);

  expect(fontsCss).toContain("font-family: 'Inter';");
  expect(fontsCss).toContain("font-family: 'IBM Plex Sans JP';");
  expect(fontsCss).toContain('font-display: swap;');
  expect(existsSync(resolve(stylesDir, 'fonts/OFL-Inter.txt'))).toBe(true);
  expect(existsSync(resolve(stylesDir, 'fonts/OFL-IBM-Plex-Sans-JP.txt'))).toBe(true);
  expect(existsSync(resolve(stylesDir, 'fonts/README.md'))).toBe(true);
});
