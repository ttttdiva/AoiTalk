import { expect, test, vi } from 'vitest';
import { createDialogue, replyTo, type DialogueInput, type Reply } from './dialogue';

const input: DialogueInput = { activity: 'music', progress: .9, text: '今、何してる？' };

test('活動と進捗を読み、完成前の作品を見せない', () => {
  expect(replyTo(input).text).toContain('あと少し');
  expect(replyTo({ ...input, text: '作品を見せて' }).text).toContain('まだ完成');
  const latest = { kind: 'music' as const, createdAt: 20, id: '2', title: '春風', seed: 20 };
  const older = { ...latest, createdAt: 0, title: '朝焼け', id: '1' };
  expect(replyTo({ ...input, text: '聴かせて', works: [latest, older] }).text).toContain('春風');
});

test('無言で過ごす、ハイタッチ、活動を変える依頼は区別する', () => {
  const reply = (text: string) => replyTo({ ...input, text });
  expect(reply('話しかけないで')).toMatchObject({ text: '', gesture: 'nod' });
  expect(reply('ハイタッチ！').gesture).toBe('highfive');
  expect(reply('絵を描いて').activity).toBe('draw');
  expect(reply('絵を描いてるの？').activity).toBeUndefined();
  expect(reply('曲を作ってください！').activity).toBe('music');
  expect(reply('絵を描いてほしくない').activity).toBeUndefined();
  expect(reply('疲れた').activity).toBeUndefined();
});

test('接続時の返信をプレビューで上書きせず、割り込み後の応答を破棄する', async () => {
  const result: Reply = { text: 'ここまでだよ。', mood: 'happy', hints: { goal: 'rest' } };
  const binding = vi.fn(async () => result);
  const generate = createDialogue(binding);
  const controller = new AbortController();
  expect(await generate(input, controller.signal)).toBe(result);
  const late = generate(input, controller.signal);
  controller.abort();
  await expect(late).rejects.toMatchObject({ name: 'AbortError' });
  await expect(generate(input, controller.signal)).rejects.toMatchObject({ name: 'AbortError' });
  expect(binding).toHaveBeenCalledTimes(2);
});

test('接続に失敗した場合に仮応答を本番応答として返さない', async () => {
  const generate = createDialogue(async () => { throw Error('offline'); });
  await expect(generate(input, new AbortController().signal)).rejects.toThrow('offline');
});
