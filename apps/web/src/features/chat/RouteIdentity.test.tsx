import { fireEvent, render, screen } from '@solidjs/testing-library';
import { createSignal, flush, For } from 'solid-js';
import { expect, test } from 'vitest';
import { ImageList, type ImageRow } from './ImageList';
import { logoPaths } from './providerLogoPaths';
import { CharacterFace, faceUrl, ProviderLogo, providerBrand } from './RouteIdentity';

// Every provider id the chat catalogue can offer (PROVIDER_ORDER in src/services/llm_model_catalog.py and the free cloud list).
const catalogue = [
  'openai', 'gemini', 'openrouter', 'deepseek', 'deepinfra', 'hiapi', 'opencode-go', 'mistral', 'kimi',
  'kilo', 'blockrun', 'ovh', 'groq', 'zai', 'cloudflare', 'nvidia-nim', 'vercel-gateway', 'vercel-credits', 'cohere',
  'ollama', 'sglang', 'openai_compatible_local', 'codex-cli', 'claude-cli', 'antigravity-cli', 'grok-cli',
  'mistral-vibe-cli', 'opencode-free-cli', 'routing-profile', 'muse-remote', 'grok-bot',
];

test('チャットで選べる全プロバイダーに公式ロゴが対応し、未知のIDや継承プロパティには対応させない', () => {
  for (const id of catalogue) {
    const brand = providerBrand(id);
    expect(brand, id).toBeTruthy();
    // A vector brand has path data; the image-only brands (sglang, aoitalk) are bundled images.
    expect(logoPaths[brand!]?.length || ['sglang', 'aoitalk'].includes(brand!), id).toBeTruthy();
  }
  expect(providerBrand(' OpenAI ')).toBe('openai');
  expect(providerBrand('codex-cli')).toBe('codex');
  expect(providerBrand('claude-cli')).toBe('claudecode');
  expect(providerBrand('antigravity-cli')).toBe('antigravity');
  for (const [id,brand] of Object.entries({
    gemini_web:'gemini','gemini-web':'gemini',gpt_dots:'openai',openai:'openai',vercel_gateway:'vercel',
    'nvidia-nim':'nvidia',claude_code:'claudecode',antigravity:'antigravity',codex:'codex',local_llm:'local',
  })) expect(providerBrand(id),id).toBe(brand);
  expect(providerBrand('constructor')).toBeUndefined();
  expect(providerBrand('__proto__')).toBeUndefined();
  expect(providerBrand('no-such-provider')).toBeUndefined();
});

test('ロゴのpathは描画命令と数値だけで構成される', () => {
  for (const [brand, paths] of Object.entries(logoPaths)) {
    for (const d of paths) expect(d, brand).toMatch(/^M[MmLlHhVvCcSsQqTtAaZz0-9.,\s-]+$/u);
  }
});

test('ProviderLogoは全プロバイダーでブランドを示す属性付きのロゴを描き、未知のIDだけを区別する', () => {
  const { container } = render(() => <><For each={catalogue}>{id => <ProviderLogo id={id} />}</For><ProviderLogo id="no-such-provider" /></>);
  const drawn = [...container.querySelectorAll('[data-provider-brand]')];
  expect(drawn).toHaveLength(catalogue.length + 1);
  catalogue.forEach((id, index) => {
    const logo = drawn[index]!;
    expect(logo, id).toHaveAttribute('data-provider-brand', providerBrand(id));
    if (logo.tagName === 'svg') expect(logo.querySelectorAll('path').length, id).toBeGreaterThan(0);
    else expect(logo.getAttribute('src'), id).toBeTruthy();
  });
  expect(drawn.at(-1)).toHaveAttribute('data-provider-brand', 'unknown');
  expect(container.querySelector('[data-provider-brand="sglang"]')!.tagName).toBe('IMG');
  expect(container.querySelector('[data-provider-brand="aoitalk"]')!.tagName).toBe('IMG');
  expect(providerBrand('muse-remote')).toBe('muse');
  expect(container.querySelector('[data-provider-brand="hiapi"]')).toHaveAttribute('viewBox', '0 0 512 512');
  expect(container.querySelector('[data-provider-brand="deepseek"]')).toHaveAttribute('aria-hidden', 'true');
});

test('顔画像は同一オリジンのAPI画像だけを読み込み、失敗したら頭文字へ切り替える', async () => {
  expect(faceUrl('/api/characters/picker-icons/a.png')).toBe('/api/characters/picker-icons/a.png');
  expect(faceUrl('https://example.com/a.png')).toBeUndefined();
  expect(faceUrl('/api/../a.png')).toBeUndefined();
  expect(faceUrl(undefined)).toBeUndefined();
  const [src, setSrc] = createSignal<string | undefined>('/api/characters/picker-icons/a.png');
  const { container } = render(() => <CharacterFace name="東北きりたん" src={src()} />);
  const image = container.querySelector('img')!;
  expect(image).toHaveAttribute('src', '/api/characters/picker-icons/a.png');
  expect(image).toHaveAttribute('alt', '');
  fireEvent.error(image);
  flush();
  expect(container.querySelector('img')).toBeNull();
  expect(container).toHaveTextContent('東');
  // A new image for the same character is tried again.
  setSrc('/api/characters/picker-icons/b.png');
  flush();
  expect(container.querySelector('img')).toHaveAttribute('src', '/api/characters/picker-icons/b.png');
});

test('画像付きリストは矢印・Home・End・クリックで選択を移し、無効な行へは移さない', () => {
  const rows: ImageRow[] = [
    { value: '', label: 'すべて' },
    { value: 'a', label: '葵', face: { name: '葵', src: '/api/characters/picker-icons/a.png' } },
    { value: 'x', label: '停止中', face: { name: '停止中' }, disabled: true },
    { value: 'b', label: 'DeepSeek', logo: 'deepseek' },
  ];
  const [value, setValue] = createSignal('');
  let latest = '';
  render(() => <ImageList label="候補" rows={rows} value={value()} change={next => { latest = next; setValue(next); }} />);
  const list = screen.getByRole('listbox', { name: '候補' });
  const chosen = () => list.querySelector('[aria-selected="true"]')?.id;
  const key = (name: string) => { fireEvent.keyDown(list, { key: name }); flush(); };
  expect(list).toHaveAttribute('tabindex', '0');
  expect(list).toHaveAttribute('aria-activedescendant', chosen());
  key('ArrowDown');
  expect(latest).toBe('a');
  key('ArrowDown');
  expect(latest).toBe('b');
  key('ArrowDown');
  expect(latest).toBe('b');
  key('Home');
  expect(latest).toBe('');
  key('End');
  expect(latest).toBe('b');
  fireEvent.click(screen.getByRole('option', { name: '停止中' }));
  flush();
  expect(latest).toBe('b');
  fireEvent.click(screen.getByRole('option', { name: '葵' }));
  flush();
  expect(latest).toBe('a');
  expect(chosen()).toBe(screen.getByRole('option', { name: '葵' }).id);
  expect(list).toHaveFocus();
  expect(screen.getByRole('option', { name: '停止中' })).toHaveAttribute('aria-disabled', 'true');
  expect(screen.getByRole('option', { name: 'DeepSeek' }).querySelector('[data-provider-brand="deepseek"]')).not.toBeNull();
});

test('無効な画像付きリストは矢印キーでも選択を変えない', () => {
  const changed: string[] = [];
  render(() => <ImageList label="候補" rows={[{ value: 'a', label: 'A' }, { value: 'b', label: 'B' }]} value="a"
    disabled change={next => { changed.push(next); }} />);
  const list = screen.getByRole('listbox', { name: '候補' });
  expect(list).toHaveAttribute('aria-disabled', 'true');
  fireEvent.keyDown(list, { key: 'ArrowDown' });
  fireEvent.click(screen.getByRole('option', { name: 'B' }));
  flush();
  expect(changed).toEqual([]);
});
