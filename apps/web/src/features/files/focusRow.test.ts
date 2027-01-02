import { expect, test } from 'vitest';
import { readFileSync } from 'node:fs';

const css = readFileSync('src/features/files/files.module.css', 'utf8').replace(/\r/g, '');

test('Filesのフォーカスは名前ボタンの枠線ではなく行全体の色と左バーで示す', () => {
  expect(css).toMatch(/\.row:has\(> button\[data-open\]:focus\)[^{]*\{[^}]*background: color-mix\(in srgb, var\(--primary\) 15%, var\(--background\)\)/);
  expect(css).toMatch(/\.row:has\(> button\[data-open\]:focus\)[^{]*\{[^}]*box-shadow: inset 3px 0 var\(--primary\)/);
  expect(css).toMatch(/\.row > button\[data-open\]:focus[^{]*\{ outline: none; \}/);
  // 選択済み行にフォーカスが来ても、選択だけの行より濃く判別できる
  expect(css).toMatch(/\.row\[data-selected="true"\]:has\(> button\[data-open\]:focus\)/);
});

test('フォーカス行の色変化は共通モーションで遷移し、動きを減らす設定では止まる', () => {
  expect(css).toMatch(/\.row, \.card \{[^}]*transition:[^}]*background-color var\(--motion-enter\) var\(--ease-enter\)/);
  expect(css).toMatch(/@media \(prefers-reduced-motion: no-preference\) \{\s*\.row, \.card \{[^}]*transition:/);
});
