import { expect, test } from 'vitest';
import { readFileSync } from 'node:fs';
import { followRowIndex, followScrollTop, rowInFollowZone } from './uploadFollow';

const css = readFileSync('src/features/files/files.module.css', 'utf8').replace(/\r/g, '');

test('追尾対象は送信中の行で、全部終わったら最後の行を見る', () => {
  expect(followRowIndex(['完了', '送信中', '待機中'])).toBe(1);
  expect(followRowIndex(['完了', '完了', '完了'])).toBe(2);
  expect(followRowIndex(['完了', '失敗'])).toBe(1);
  expect(followRowIndex(['待機中', '待機中'])).toBe(-1);
  expect(followRowIndex([])).toBe(-1);
});

test('送信中の行は少し上寄りに置き、完了済みと待機中が前後に見える', () => {
  // Row 10 of 58px rows in a 400px viewport over 1160px of list.
  expect(followScrollTop(580, 400, 1160)).toBeCloseTo(580 - 152);
  // Early rows stay at the top instead of scrolling past the start.
  expect(followScrollTop(58, 400, 1160)).toBe(0);
  // The last rows clamp to the bottom instead of overscrolling.
  expect(followScrollTop(1102, 400, 1160)).toBe(760);
  // A list that fits never scrolls.
  expect(followScrollTop(116, 400, 232)).toBe(0);
});

test('手動スクロールで離れたら追尾を止め、送信中の行へ戻れば再開できる', () => {
  // Row at 580..638, viewport 400 tall.
  expect(rowInFollowZone(580, 58, 428, 400)).toBe(true);
  expect(rowInFollowZone(580, 58, 0, 400)).toBe(false);
  expect(rowInFollowZone(580, 58, 760, 400)).toBe(false);
  // Just peeking at the edge still counts as following.
  expect(rowInFollowZone(580, 58, 180, 400)).toBe(true);
});

test('アップロード一覧だけが内部スクロールし、要約とボタンは残る', () => {
  expect(css).toMatch(/\.uploads \{[^}]*overflow-y: auto/);
  expect(css).toMatch(/\.uploads \{[^}]*min-height: 0/);
  expect(css).toMatch(/\.uploadSummary \{[^}]*flex: none/);
});
