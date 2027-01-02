import { expect, test } from 'vitest';
import { expressionFor, finishedSentences, splitSentences } from './speech';
import { spoken } from './talk';

test('splitSentences splits by Japanese and ASCII sentence endings', () => {
  expect(splitSentences('えへへ。わーい！またね？\nうん')).toEqual([
    'えへへ。',
    'わーい！',
    'またね？',
    'うん',
  ]);
  expect(splitSentences('  ')).toEqual([]);
  expect(splitSentences('えっ！？ほんと？')).toEqual(['えっ！？', 'ほんと？']);
});

test('expressionFor maps key phrases to expressions and motions', () => {
  expect(expressionFor('えへへ、うれしいな').expression).toBe('smile');
  expect(expressionFor('わーい！').expression).toBe('sparkle');
  expect(expressionFor('えっ！？ほんとに？')).toMatchObject({ expression: 'surprise', motion: 'surprise' });
  expect(expressionFor('ごめんね').expression).toBe('sad');
  expect(expressionFor('むー、やだー').expression).toBe('pout');
  expect(expressionFor('うーん、どうしようかな').expression).toBe('think');
  expect(expressionFor('ふふーん、まかせて！').expression).toBe('smirk');
  expect(expressionFor('またね！')).toMatchObject({ expression: 'smile', motion: 'wave', gesture: 'wave' });
  expect(expressionFor('うん、わかったよ')).toMatchObject({ expression: 'soft', motion: 'nod', gesture: 'nod' });
  expect(expressionFor('そうです。', 'shy').expression).toBe('shy');
});

test('finishedSentences は書いている途中の返事から、終わりが決まった文だけを出す', () => {
  expect(finishedSentences('やっほ', spoken)).toEqual([]);
  expect(finishedSentences('えっ！', spoken)).toEqual([]);
  expect(finishedSentences('えっ！？ほん', spoken)).toEqual(['えっ！？']);
  expect(finishedSentences('やっほー！', spoken, true)).toEqual(['やっほー！']);
  expect(finishedSentences('やっほー！ *手を振', spoken)).toEqual(['やっほー！']);
  expect(finishedSentences('やっほー！ *手を振る* 今日は', spoken, true)).toEqual(['やっほー！']);
  expect(finishedSentences('*手を振る', spoken, true)).toEqual([]);
  expect(finishedSentences('*手を振る！*', spoken, true)).toEqual([]);
});
