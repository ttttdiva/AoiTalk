import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, test } from 'vitest';
import { sections } from './sections';
import { searchIndex, searchSettings } from './searchIndex';

const settingsDir = dirname(fileURLToPath(import.meta.url));
const integrationsDir = join(settingsDir, '..', 'personal-integrations');
const petsDir = join(settingsDir, '..', 'pets');

function collectTsxSource(dir: string): string {
  let combined = '';
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      combined += collectTsxSource(full);
    } else if (entry.name.endsWith('.tsx') && !entry.name.endsWith('.test.tsx')) {
      combined += '\n' + readFileSync(full, 'utf8');
    }
  }
  return combined;
}

describe('settings searchIndex', () => {
  test('すべての索引項目の section が sections.tsx に存在する', () => {
    const validSections = new Set(sections.map(s => s.key));
    for (const entry of searchIndex) {
      expect(validSections.has(entry.section), `unknown section: ${entry.section}`).toBe(true);
    }
  });

  test('すべての索引項目の setting / label が実画面の .tsx ソースに存在する', () => {
    const allSource =
      collectTsxSource(settingsDir) +
      '\n' +
      collectTsxSource(integrationsDir) +
      '\n' +
      collectTsxSource(petsDir);
    for (const entry of searchIndex) {
      const target = entry.setting ?? entry.label;
      expect(
        allSource.includes(target),
        `searchIndex entry "${entry.label}" (section="${entry.section}", target="${target}") was not found in settings/personal-integrations .tsx sources`,
      ).toBe(true);
    }
  });

  test('権限で見えないセクションの項目は検索結果に出ない', () => {
    const personalOnly = new Set(['account', 'notifications']);
    expect(searchSettings('ユーザー管理', personalOnly)).toEqual([]);
    expect(searchSettings('外観', personalOnly).map(item => item.label)).toContain('外観');
  });

  test('全角・大文字小文字を正規化して項目名とページ名を返す', () => {
    const allKeys = new Set(sections.map(s => s.key));
    const hits = searchSettings('ＷＡＳＭ', allKeys);
    expect(hits.length).toBeGreaterThan(0);
    expect(hits[0]!.pageTitle).toBe('音声');
  });

  test('変える前のページ名でも、今のページの設定が見つかる', () => {
    const allKeys = new Set(sections.map(s => s.key));
    const renamed: Record<string, string> = {
      'アカウントと外観': 'アカウント', 'モデルの接続': '提供元', '利用枠と料金': '使用量', '機密情報の保護': '機密保護',
      'AIの記憶': '記憶', '記憶とスキル': '記憶', '声と読み上げ': '音声', '画面のペット': 'ペット',
      '取り込み先と参照資料': 'クリップと資料', 'パソコンとブラウザ': 'PCとブラウザ',
      'マイク・スピーカー・Discord': '入出力', 'ツールと外部サーバー': 'サーバー',
    };
    for (const [before, after] of Object.entries(renamed)) {
      expect(searchSettings(before, allKeys).map(item => item.pageTitle), before).toContain(after);
    }
  });

  test('一致しない語句は空配列を返す', () => {
    const allKeys = new Set(sections.map(s => s.key));
    expect(searchSettings('存在しない設定項目xyz', allKeys)).toEqual([]);
  });
});
