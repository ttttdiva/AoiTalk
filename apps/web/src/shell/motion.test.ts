import { expect, test } from 'vitest';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { ease, motion, rise } from './motion';

function sheets(dir: string): string[] {
  return readdirSync(dir).flatMap(name => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? sheets(path) : path.endsWith('.css') ? [path] : [];
  });
}

test('CSSの動きの基準値とスクリプト側の値を一致させる', () => {
  const base = readFileSync('src/styles/base.css', 'utf8');
  const token = (name: string) => base.match(new RegExp('--' + name + ':\\s*([^;]+);'))?.[1]?.trim();
  expect(token('motion-quick')).toBe(motion.quick + 'ms');
  expect(token('motion-enter')).toBe(motion.enter + 'ms');
  expect(token('motion-slide')).toBe(motion.slide + 'ms');
  expect(token('ease-enter')).toBe(ease.enter);
  expect(token('ease-exit')).toBe(ease.exit);
  expect(token('motion-rise')).toBe(rise + 'px');
});

test('画面の動きは基準値だけで指定し、個別の長さや緩急を書かない', () => {
  // The login background is a slow ambient loop, not interface motion.
  const ambient = /loginCells/;
  const offenders = sheets('src').flatMap(path => readFileSync(path, 'utf8').split(/\r?\n/)
    .filter(line => /(^|[\s{;])(transition|animation)(-duration|-timing-function)?\s*:/.test(line))
    .filter(line => !ambient.test(line) && !/:\s*none\b/.test(line))
    .filter(line => /\d+(\.\d+)?m?s\b|\bease(-in|-out|-in-out)?\b(?!-)|cubic-bezier|linear\b/.test(line.replace(/var\(--[\w-]+\)/g, '')))
    .map(line => path + ': ' + line.trim()));
  expect(offenders).toEqual([]);
});

test('動きを減らす設定では画面の動きを止める', () => {
  for (const path of sheets('src')) {
    const text = readFileSync(path, 'utf8');
    if (!/(transition|animation)\s*:\s*(?!none)/.test(text)) continue;
    expect(text, path).toMatch(/prefers-reduced-motion/);
  }
});
