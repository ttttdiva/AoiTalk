import { fireEvent, render, screen } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { expect, test } from 'vitest';
import { hasPendingSceneImage, MessageBody, parseBlocks } from './MessageBody';

test('only complete matching Mermaid fences are diagrams, even during streaming', () => {
  const start = '前文\r\n````Mermaid\r\ngraph LR\r\n A --> B';
  for (const end of ['', '~', '~~~', '```', '````suffix']) {
    expect(parseBlocks(start + '\n' + end)[1]?.kind).toBe('code');
  }
  expect(parseBlocks(start + '\n  `````  \n後文').map(b => b.kind)).toEqual(['text', 'diagram', 'text']);
  expect(parseBlocks('~~~mermaid\nsequenceDiagram\n~~~')[0]?.kind).toBe('diagram');
  expect(parseBlocks('```ts\nlet a = 1;\n```')[0]).toEqual({kind:'code', language:'ts', text:'let a = 1;'});
});

test('untrusted directives, resource references and incomplete diagrams stay copyable text', () => {
  const sources = [
    '%%{init: {}}%%', '---\nconfig: {}\n---', 'graph TD\nA[<script>alert(1)</script>]',
    'graph TD\nA@{ img: "https://example.invalid/image" }', 'graph TD\nclick A callback',
  ];
  render(() => <MessageBody text={sources.map(text => '~~~mermaid\n' + text + '\n~~~\n').join('') +
    '~~~mermaid\ngraph LR\n開始 --> 完了'} />);
  expect(Array.from(document.querySelectorAll('pre code'), el => el.textContent))
    .toEqual([...sources, 'graph LR\n開始 --> 完了']);
  expect(screen.getAllByRole('button', {name:'コードをコピー'})).toHaveLength(sources.length + 1);
  expect(document.querySelector('iframe,script,img')).toBeNull();
});

test('GENERATED_IMAGE UUID renders fixed-frame image with loading and error states, while non-UUIDs are dropped', () => {
  const validId = '123e4567-e89b-42d3-a456-426614174000';
  const text = [
    '前文',
    `[GENERATED_IMAGE:${validId}]`,
    '[GENERATED_IMAGE:../secret.png]',
    '[GENERATED_IMAGE:https://example.invalid/x.png]',
    '[GENERATED_IMAGE:/api/generated-media/not-a-uuid]',
    '[GENERATED_IMAGE:plain-text-id]',
    '後文',
  ].join('\n');
  expect(parseBlocks(text)).toEqual([
    { kind: 'text', text: '前文' },
    { kind: 'image', text: validId },
    { kind: 'text', text: '後文' },
  ]);

  render(() => <MessageBody text={text} />);
  expect(screen.getByText('前文')).toBeInTheDocument();
  expect(screen.getByText('後文')).toBeInTheDocument();
  expect(screen.queryByText(/secret\.png|example\.invalid|not-a-uuid|plain-text-id/)).toBeNull();

  const img = screen.getByRole('img', { name: '生成画像' });
  expect(img).toHaveAttribute('src', `/api/generated-media/${validId}`);
  expect(img).toHaveAttribute('loading', 'lazy');
  expect(img).toHaveAttribute('decoding', 'async');
  const figure = img.closest('figure')!;
  expect(figure).toHaveAttribute('aria-busy', 'true');
  expect(screen.getByText('画像を読み込み中…')).toBeInTheDocument();

  fireEvent.load(img);
  flush();
  expect(figure).not.toHaveAttribute('aria-busy', 'true');
  expect(screen.queryByText('画像を読み込み中…')).toBeNull();

  fireEvent.error(img);
  flush();
  expect(screen.getByText('画像を表示できません')).toBeInTheDocument();
  expect(document.querySelector('img')).toBeNull();
});

test('an image that finished before the effect ran is not left in the loading state', () => {
  const validId = '423e4567-e89b-42d3-a456-426614174003';
  const proto = HTMLImageElement.prototype;
  const complete = Object.getOwnPropertyDescriptor(proto, 'complete');
  const naturalWidth = Object.getOwnPropertyDescriptor(proto, 'naturalWidth');
  Object.defineProperty(proto, 'complete', { configurable: true, get: () => true });
  Object.defineProperty(proto, 'naturalWidth', { configurable: true, get: () => 640 });
  try {
    render(() => <MessageBody text={`[GENERATED_IMAGE:${validId}]`} />);
    flush();
    expect(screen.queryByText('画像を読み込み中…')).toBeNull();
    expect(screen.getByRole('img', { name: '生成画像' })).toHaveAttribute('data-state', 'loaded');
  } finally {
    if (complete) Object.defineProperty(proto, 'complete', complete); else delete (proto as { complete?: boolean }).complete;
    if (naturalWidth) Object.defineProperty(proto, 'naturalWidth', naturalWidth);
    else delete (proto as { naturalWidth?: number }).naturalWidth;
  }
});

test('SCENE_DESCRIPTION and IMAGE_TRIGGER are stripped and streaming placeholder swaps to image', () => {
  const validId = 'abcdef01-2345-4678-9abc-def012345678';
  expect(parseBlocks('本文\n[SCENE_DESCRIPTION:夕焼けの\n海辺]\n[IMAGE_TRIGGER:sunset]\n```txt\n[SCENE_DESCRIPTION:keep]\n```')).toEqual([
    { kind: 'text', text: '本文' },
    { kind: 'code', language: 'txt', text: '[SCENE_DESCRIPTION:keep]' },
  ]);
  expect(hasPendingSceneImage('本文\n[SCENE_DESCRIPTION:途中')).toBe(true);
  expect(hasPendingSceneImage('本文\n[SCENE_DESCRIPTION:完了]')).toBe(true);
  expect(hasPendingSceneImage(`本文\n[SCENE_DESCRIPTION:完了]\n[GENERATED_IMAGE:${validId}]`)).toBe(false);
  expect(hasPendingSceneImage('```txt\n[SCENE_DESCRIPTION:code]\n```')).toBe(false);

  const [text, setText] = createSignal('情景を描きます。\n[SCENE_DESCRIPTION:cherry blossom');
  render(() => <MessageBody text={text()} imagePending={hasPendingSceneImage(text())} />);
  expect(screen.getByText('情景を描きます。')).toBeInTheDocument();
  expect(screen.queryByText(/SCENE_DESCRIPTION|cherry blossom/)).toBeNull();
  const placeholder = screen.getByText('画像を生成中…');
  expect(placeholder.closest('figure')).toHaveAttribute('aria-busy', 'true');

  setText(`情景を描きます。\n[SCENE_DESCRIPTION:cherry blossom]\n\n[GENERATED_IMAGE:${validId}]`);
  flush();
  expect(screen.queryByText('画像を生成中…')).toBeNull();
  expect(document.querySelectorAll('figure')).toHaveLength(1);
  expect(screen.getByRole('img', { name: '生成画像' })).toHaveAttribute('src', `/api/generated-media/${validId}`);
});

test('hasPendingSceneImage stays true and keeps placeholder until all scene images arrive', () => {
  const firstId = '11111111-2222-4333-8444-555555555555';
  const secondId = '22222222-3333-4444-8555-666666666666';
  const partial = [
    '1枚目',
    '[SCENE_DESCRIPTION:夕焼けの海辺]',
    `[GENERATED_IMAGE:${firstId}]`,
    '2枚目',
    '[SCENE_DESCRIPTION:夜空の星]',
  ].join('\n');
  const complete = `${partial}\n[GENERATED_IMAGE:${secondId}]`;

  expect(hasPendingSceneImage(partial)).toBe(true);
  expect(hasPendingSceneImage(complete)).toBe(false);

  const [text, setText] = createSignal(partial);
  render(() => <MessageBody text={text()} imagePending={hasPendingSceneImage(text())} />);
  expect(screen.getAllByRole('img', { name: '生成画像' })).toHaveLength(1);
  expect(screen.getByText('画像を生成中…').closest('figure')).toHaveAttribute('aria-busy', 'true');

  setText(complete);
  flush();
  expect(screen.queryByText('画像を生成中…')).toBeNull();
  const images = screen.getAllByRole('img', { name: '生成画像' });
  expect(images).toHaveLength(2);
  expect(images[0]).toHaveAttribute('src', `/api/generated-media/${firstId}`);
  expect(images[1]).toHaveAttribute('src', `/api/generated-media/${secondId}`);
});

test('imageError はテキスト本文を壊さず最小表示に留め、imagePending 中は生成中表示を優先する', () => {
  const [pending, setPending] = createSignal(true);
  const [error, setError] = createSignal<string | undefined>('画像を生成できませんでした');
  render(() => <MessageBody text="テキスト応答はそのまま残ります。" imagePending={pending()} imageError={error()} />);

  expect(screen.getByText('テキスト応答はそのまま残ります。')).toBeInTheDocument();
  expect(screen.getByText('画像を生成中…')).toBeInTheDocument();
  expect(screen.queryByText('画像を生成できませんでした')).toBeNull();

  setPending(false);
  flush();
  expect(screen.getByText('テキスト応答はそのまま残ります。')).toBeInTheDocument();
  expect(screen.queryByText('画像を生成中…')).toBeNull();
  const status = screen.getByRole('status');
  expect(status).toHaveTextContent('画像を生成できませんでした');
  expect(status.closest('figure')).toBeNull();

  setError(undefined);
  flush();
  expect(screen.queryByText('画像を生成できませんでした')).toBeNull();
});

test('SCENE_STATE is stripped (closed, streaming unclosed, before GENERATED_IMAGE), preserved in code fences, and never sets hasPendingSceneImage', () => {
  const validId = '33333333-4444-4555-8666-777777777777';
  const withClosed = [
    '雨に濡れてしまった。',
    '[SCENE_STATE: {"outfit_stage":"disheveled","condition_tags":["wet"]}]',
    '```json',
    '[SCENE_STATE: {"outfit_stage":"disheveled","condition_tags":["wet"]}]',
    '```',
  ].join('\n');

  expect(parseBlocks(withClosed)).toEqual([
    { kind: 'text', text: '雨に濡れてしまった。' },
    {
      kind: 'code',
      language: 'json',
      text: '[SCENE_STATE: {"outfit_stage":"disheveled","condition_tags":["wet"]}]',
    },
  ]);
  expect(hasPendingSceneImage(withClosed)).toBe(false);

  const streamingUnclosed = '傘を忘れたよ。\n[SCENE_STATE: {"outfit_stage":"disheveled","condition_tags":["wet"';
  expect(hasPendingSceneImage(streamingUnclosed)).toBe(false);
  expect(parseBlocks(streamingUnclosed)).toEqual([{ kind: 'text', text: '傘を忘れたよ。' }]);

  const beforeImage = `びしょ濡れだよ。\n[SCENE_STATE: {"outfit_stage":"disheveled","condition_tags":["wet"]\n[GENERATED_IMAGE:${validId}]`;
  expect(hasPendingSceneImage(beforeImage)).toBe(false);
  expect(parseBlocks(beforeImage)).toEqual([
    { kind: 'text', text: 'びしょ濡れだよ。' },
    { kind: 'image', text: validId },
  ]);

  render(() => <MessageBody text={withClosed} imagePending={hasPendingSceneImage(withClosed)} />);
  expect(screen.getByText('雨に濡れてしまった。')).toBeInTheDocument();
  expect(screen.queryByText('画像を生成中…')).toBeNull();
  expect(document.querySelector('pre code')?.textContent).toBe(
    '[SCENE_STATE: {"outfit_stage":"disheveled","condition_tags":["wet"]}]',
  );
});

