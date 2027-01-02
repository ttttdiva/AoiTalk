import { expect, test } from 'vitest';
import { join, read } from './words';

test('前の語につながる語は空白を入れず、二重の句点は1つにする', () => {
  expect(join([{ text: 'AoiTalk' }, { text: 'server' }, { text: 'です。.', join: true }])).toBe('AoiTalk serverです。');
  expect(join([{ text: 'v1.2' }])).toBe('v1.2');
});

test('確定した文があれば終了、途中の言葉だけなら継続とする', () => {
  expect(read([])).toBeUndefined();
  expect(read([{ type: 'partial', open: [{ text: '明日' }], tail: [{ text: 'は', join: true }] }]))
    .toEqual({ text: '明日は', ended: false });
  expect(read([{ type: 'commit', words: [{ text: '明日は晴れ。' }] }, { type: 'partial', open: [], tail: [] }]))
    .toEqual({ text: '明日は晴れ。', ended: true });
});
