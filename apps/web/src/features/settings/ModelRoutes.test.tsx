import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { History, createHistory } from './settingHistory';
import ModelRoutes from './ModelRoutes';
import type { ScreenProps } from '../../platform';

const profile = (role = 'admin', online = true): ScreenProps => ({
  route: { section: 'settings', id: 'routes' },
  user: { id: 'one', role, username: 'one', display_name: 'テスト', auth_source: 'local' },
  navigate: vi.fn(),
  registerGuard: () => () => {},
  online,
});
const first = { kind: 'llm', provider: 'openrouter', model: 'first:free', effort: 'high' };
const pool = { kind: 'pool', pool_id: 'coordinator' };
const local = { provider: 'openai_compatible_local', model: 'local-only', billing: 'local' };
const next = { provider: 'openrouter', model: 'second:free', billing: 'free' };
const old = {
  version: 12,
  billing_classes: { 'pool/coordinator': 'free', 'openrouter/first:free': 'free' },
  roles: {
    code: { routes: [first, pool] },
    title: { routes: [first] },
    image_generation: { primary: { provider: 'gemini', model: 'illustration', kind: 'llm', effort: null } },
  },
};
const selection = {
  revision: 'a'.repeat(64),
  project_automation: { provider: 'openrouter', model: 'retired', billing: 'free', mode: 'dedicated', provider_locked: false },
  inherited: { provider: 'openrouter', model: 'openrouter/free', billing: 'free' },
  options: [
    { ...local, server_label: 'llama.cpp', label: 'ローカル検証', route: true, automation: true, character: true, clip: true, vision: false },
    { ...next, label: '文書要約', route: true, automation: true, character: false, clip: true, vision: false },
    { ...first, label: '設定済み', billing: 'free', route: true, automation: true, character: false, clip: true, vision: false },
    { ...next, label: '従量用', model: 'paid', billing: 'paid', route: true, automation: false, character: false, clip: true, vision: false },
  ],
};
const button = (name: string | RegExp) => screen.getAllByRole('button', { name })[0]!;
const click = (name: string | RegExp) => { fireEvent.click(button(name)); flush(); };
const openCode = 'コードのモデルを変更';
const openSummarize = '要約のモデルを変更';
const save = '候補と順序を保存';
const requestBody = (init: RequestInit | undefined) => JSON.parse(String(init?.body));
const routing = {settings:{model_routing:{classes:{
  vision:{inherit:false,provider:'openrouter',model:'eye:free'},clip_ingest:{inherit:false,provider:'openrouter',model:'second:free'},
}}}};
/** 画像認識とクリップ取り込みの今の値だけは、順番に関係なく返す。 */
const serve = (request: typeof fetch) => vi.stubGlobal('fetch',((url,init) =>
  String(url)==='/api/llm/models'? Promise.resolve(Response.json({ providers: [
    { id: local.provider, chat_models: [{ id: local.model, reasoning_effort_options: ['off', 'high'] }] },
    { id: next.provider, models: [{ id: next.model }] },
    { id: 'gemini', label: 'Gemini API', models: [], settings: {} },
    { id: 'kimi', label: 'Kimi API', models: [], settings: { api_key_configured: false } },
    { id: 'deepseek', label: 'DeepSeek API', models: [], settings: { api_key_configured: true } },
    { id: 'mistral', label: 'Mistral API', models: [], settings: { api_key_configured: true } },
  ], provider_visibility: { hidden_provider_ids: ['mistral'] } })):
  String(url).startsWith('/api/settings?')
  ? Promise.resolve(Response.json(routing)) : request(url,init)) satisfies typeof fetch);
const prepare = async (catalog = selection) => {
  const request = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(old))
    .mockResolvedValueOnce(Response.json(catalog));
  serve(request);
  render(() => <ModelRoutes screen={profile()} />);
  await waitFor(() => expect(button(openCode)).toBeEnabled());
  return request;
};
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test('一般利用者は切替順だけを読み、専用設定や編集操作を要求しない', async () => {
  const request = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json(old));
  serve(request);
  render(() => <ModelRoutes screen={profile('user')} />);
  await waitFor(()=>expect(screen.getAllByText('first:free').length).toBeGreaterThanOrEqual(2));
  expect(screen.getAllByText('high')[0]).toBeInTheDocument();
  for (const name of [openCode, openSummarize, '追加', save, /を外す$/]) {
    expect(screen.queryByRole('button', { name })).toBeNull();
  }
  // 予備がある場合は閲覧専用で優先順位を確認でき、編集ボタンは出ない
  click('コードの優先順位を見る');
  expect(screen.getByText('自動振り分けプール')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '追加' })).toBeNull();
  expect(screen.queryByRole('button', { name: /を外す$/ })).toBeNull();
  expect(request.mock.calls.map(call => call[0])).toEqual(['/api/model-roles']);
});

test('一覧の候補を絞り、要約のローカルモデルだけを加え、画像とほかの用途の順序を保つ', async () => {
  const request = await prepare();
  request.mockImplementationOnce(async (_url, init) => Response.json({ ...old, version: 13, roles: requestBody(init).roles }));
  const { artifact } = await captureArtifact(async () => {
    expect(screen.getByText('状態分析に使うモデルが未設定')).toBeInTheDocument();
    expect(screen.getByText('タイトル').closest('[data-setting]')).toHaveTextContent('設定済みhigh');
    expect(screen.getByText('illustration')).toBeVisible();
    // 用途は行の名前で分かるので、見えるボタンの文字は「変更」だけにする
    expect(button(openSummarize)).toHaveTextContent(/^変更$/);
    click(openSummarize);
    // ボタンの位置に追従するメニューではなく、画面中央のモーダルとして開く
    expect(screen.getByRole('dialog', { name: '要約のモデル' })).toHaveAttribute('data-layer', 'modal');
    await waitFor(() => expect(screen.getByRole('searchbox')).toHaveFocus());
    expect(within(screen.getByRole('toolbar', { name: 'モデル候補' })).queryByText('文書要約')).toBeNull();
    click(/ローカル検証 \(llama\.cpp\) ローカルLLM/);
    await screen.findByLabelText('推論の強さ');
    click('変更');
    expect(screen.getByText(/キャラクターの状態分析に使用/)).toBeInTheDocument();
    expect(request).toHaveBeenCalledTimes(2);

    await screen.findByText('要約モデルを保存しました。');
  });
  expectNoDiagnostics(artifact);
  expect(request.mock.calls[2]?.[0]).toBe('/api/model-roles');
  expect(requestBody(request.mock.calls[2]?.[1])).toEqual({
    expected_version: 12,
    roles: {
      ...old.roles,
      summarize: { routes: [{ kind: 'llm', provider: local.provider, model: local.model, effort: null }] },
    },
  });
  expect(screen.queryByRole('button', { name: save })).toBeNull();
});

test('コードでは既存の組み合わせを候補から除き、強さを選んで追加できる', async () => {
  const request = await prepare();
  request.mockImplementationOnce(async (_url, init) => Response.json({ ...old, version: 13, roles: requestBody(init).roles }));
  click(openCode);
  const candidateList = screen.getByRole('toolbar', { name: 'モデル候補' });
  expect(candidateList.textContent).not.toContain('設定済み');
  expect(within(candidateList).getByText('従量用')).toBeVisible();
  click(/文書要約/);
  const search = screen.getByRole('searchbox');
  fireEvent.input(search, { target: { value: '存在しない候補' } });
  flush();
  expect(button('追加')).toBeDisabled();
  // 入力が残っている間の Escape は検索だけを消し、選択画面は閉じない
  fireEvent.keyDown(search, { key: 'Escape' });
  flush();
  expect(search).toHaveValue('');
  expect(screen.getByRole('dialog', { name: 'コードのモデル' })).toBeVisible();
  const providers = within(screen.getByRole('radiogroup', { name: '提供元' }));
  fireEvent.click(providers.getByRole('radio', { name: /OpenRouter/ }));
  flush();
  expect(providers.getByRole('radio', { name: /OpenRouter/ })).toHaveAttribute('aria-checked', 'true');
  expect(within(candidateList).queryByText(/ローカル検証/)).toBeNull();
  click(/文書要約/);
  fireEvent.change(screen.getByLabelText('推論の強さ'), { target: { value: 'xhigh' } });
  flush();
  click('追加');
  await screen.findByText('コードの候補と順序を保存しました。');
  expect(requestBody(request.mock.calls[2]?.[1]).roles.code.routes.at(-1)).toEqual({
    kind: 'llm',
    provider: next.provider,
    model: next.model,
    effort: 'xhigh',
  });
  click('閉じる');
  expect(screen.queryByRole('button', { name: save })).toBeNull();
});

test('候補の取得時に管理権限を失ったら既存の現在値を残しつつ編集不可にする', async () => {
  const request = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(old))
    .mockResolvedValueOnce(Response.json({ detail: 'denied' }, { status: 403 }));
  serve(request);
  render(() => <ModelRoutes screen={profile()} />);
  expect(await screen.findByText('denied')).toBeInTheDocument();
  expect(screen.getAllByText('first:free')[0]).toBeInTheDocument();
  expect(button(openCode)).toBeDisabled();
  expect(button(openSummarize)).toBeDisabled();
  expect(screen.getByRole('button', { name: 'モデル候補を再試行' })).toBeEnabled();
  expect(request).toHaveBeenCalledTimes(2);
});

test('読み込み中の本人切り替えでは旧アカウントの候補と編集中の順序を破棄する', async () => {
  const firstUser = profile();
  const second = profile();
  const [active, setActive] = createSignal(firstUser);
  second.user = { ...second.user!, id: 'second' };
  const request = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(old)).mockResolvedValueOnce(Response.json(selection))
    .mockResolvedValueOnce(Response.json(old)).mockResolvedValueOnce(Response.json(selection));
  serve(request);
  render(() => <ModelRoutes screen={active()} />);
  await waitFor(() => expect(button(openCode)).toBeEnabled());
  click(openCode);
  expect(screen.getByRole('searchbox')).toBeVisible();
  setActive(second);
  flush();
  await waitFor(() => expect(request).toHaveBeenCalledTimes(4));
  await waitFor(() => expect(button(openCode)).toBeEnabled());
  expect(screen.queryByRole('searchbox')).toBeNull();
  expect(screen.getAllByText('設定済み')[0]).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: save })).toBeNull();
});

test('候補内のTab停止は一つで、キーボード移動と追加読込後のフォーカスを維持する', async () => {
  const data = {
    ...selection,
    options: Array.from({ length: 43 }, (_, i) => ({
      ...next, label: '追加モデル' + i, model: 'pick-' + i, route: true, automation: true, character: false, clip: true, vision: false,
    })),
  };
  await prepare(data);
  click(openCode);
  const choices = screen.getByRole('toolbar', { name: 'モデル候補' });
  expect(choices.querySelectorAll('button[tabindex="0"]')).toHaveLength(1);
  const selected = button(/追加モデル0 /);
  fireEvent.keyDown(selected, { key: 'End' });
  flush();
  expect(button(/追加モデル39 /)).toHaveFocus();
  click('続きを表示');
  await waitFor(() => expect(button(/追加モデル40 /)).toHaveFocus());
  expect(choices.querySelectorAll('button[tabindex="0"]')).toHaveLength(1);
});

test('同じ役割の移動と削除をパネル内で順に自動保存し、保存後に離脱できる', async () => {
  const request = await prepare();
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  request.mockImplementation(async (_url, init) => {
    const payload = requestBody(init);
    return Response.json({ ...old, version: payload.expected_version + 1, roles: payload.roles });
  });
  click(openCode);
  const order = within(screen.getByRole('list', { name: '優先順位' }));
  fireEvent.keyDown(order.getByText('設定済み').closest('li')!, { key: 'ArrowDown', altKey: true });
  flush();
  await screen.findByText('コードの候補と順序を保存しました。');
  click('自動振り分けプールを外す');
  await waitFor(() => expect(request).toHaveBeenCalledTimes(4));
  expect(requestBody(request.mock.calls[3]?.[1]).roles.code).toEqual({ routes: [first] });
  expect(requestBody(request.mock.calls[3]?.[1]).expected_version).toBe(13);
  expect(confirm).not.toHaveBeenCalled();
});

test.each([403, 409, 503])('更新拒否または結果不明時に別の保存を許さない %i', async status => {
  const request = await prepare();
  request.mockResolvedValueOnce(Response.json({ detail: 'rejected' }, { status }));
  click(openCode);
  click('設定済みを外す');
  // 後ろのページは操作できないので、失敗は開いている選択画面の中に出す
  expect(screen.getByRole('dialog')).toContainElement(await screen.findByRole('alert'));
  expect(screen.getByText('未保存')).toBeInTheDocument();
  expect(button(openCode)).toBeDisabled();
  expect(screen.queryByRole('button', { name: save })).toBeNull();
  expect(request).toHaveBeenCalledTimes(3);
});

test('古い先頭のローカル設定が利用できない間は、後続モデルを分析中と表示しない', async () => {
  const firstLocal = { kind: 'llm', provider: local.provider, model: 'old-local', effort: null };
  const secondLocal = { ...firstLocal, model: local.model };
  const request = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({
    ...old,
    roles: { ...old.roles, summarize: { routes: [firstLocal, secondLocal] } },
    billing_classes: {
      ...old.billing_classes,
      'openai_compatible_local/old-local': 'local',
      'openai_compatible_local/local-only': 'local',
    },
  })).mockResolvedValueOnce(Response.json(selection));
  serve(request);
  render(() => <ModelRoutes screen={profile()} />);
  await waitFor(() => expect(button(openSummarize)).toBeEnabled());
  expect(screen.getByText('状態分析に使えるか確認できません')).toBeInTheDocument();
  expect(screen.queryByText(/キャラクターの状態分析に使用/)).toBeNull();
  click(openSummarize);
  click('old-localを外す');
  expect(screen.getAllByText(/キャラクターの状態分析に使用/).length).toBeGreaterThan(0);
});

test('画像認識は画像を読めるモデルだけから選び、1回で保存する', async () => {
  const eye = {
    provider: 'routing-profile', model: 'gemini-free:gemini-helium', label: 'Gemini Helium', billing: 'free',
    route: true, automation: false, character: false, clip: true, vision: true,
  };
  const request = await prepare({ ...selection, options: [...selection.options, eye] });
  const row = (await screen.findByText('画像認識')).closest('[data-setting]') as HTMLElement;
  const clipRow = screen.getByText('クリップ取り込み').closest('[data-setting]') as HTMLElement;
  expect(row).toHaveTextContent('eye:free');
  expect(clipRow).toHaveTextContent('文書要約');
  request.mockResolvedValueOnce(Response.json({ success: true, results: [] }));
  fireEvent.click(within(row).getByRole('button', { name: /モデルを変更/ }));
  flush();
  expect(within(screen.getByRole('toolbar', { name: 'モデル候補' })).queryByText('文書要約')).toBeNull();
  click(/Gemini Helium/);
  await waitFor(() => expect(button('変更')).toBeEnabled());
  expect(screen.queryByLabelText('推論の強さ')).toBeNull();
  click('変更');
  await screen.findByText('画像認識のモデルを保存しました。');
  expect(request.mock.calls[2]?.[0]).toBe('/api/settings/batch');
  expect(requestBody(request.mock.calls[2]?.[1]).items).toEqual([
    { key: 'model_routing.classes.vision.provider', value: eye.provider },
    { key: 'model_routing.classes.vision.model', value: eye.model },
    { key: 'model_routing.classes.vision.reasoning_effort', value: '' },
    { key: 'model_routing.classes.vision.inherit', value: false },
  ]);
  expect(row).toHaveTextContent('Gemini Helium');
});

test('選べない提供元は理由を出すだけで選択肢に混ぜず、Geminiの無料枠は名前で見つかる', async () => {
  const gemini = {
    provider: 'routing-profile', model: 'gemini-free:gemini-helium', label: 'Gemini Helium', billing: 'free',
    route: true, automation: false, character: false, clip: true, vision: true,
  };
  await prepare({ ...selection, options: [...selection.options, gemini] });
  click(openCode);
  const radios = () => within(screen.getByRole('radiogroup', { name: '提供元' })).getAllByRole('radio').map(item => item.textContent);
  const blocked = async () => (await within(await screen.findByRole('list', { name: '選べない提供元' })).findAllByRole('listitem'))
    .map(item => item.textContent);
  expect(radios()).toEqual(['すべて4', 'ローカルLLM1', 'OpenRouter2', 'Gemini（無料枠）1']);
  await waitFor(async () => expect(await blocked()).toEqual([
    'Gemini APIAPIキーまたは従量課金の許可なし', 'KimiAPIキー未設定', 'DeepSeek従量課金が未許可', 'Mistral非表示に設定',
  ]));
  expect(screen.queryByRole('radio', { name: /Gemini API|Kimi|DeepSeek|Mistral/ })).toBeNull();
  click('閉じる');
  expect(screen.queryByRole('dialog')).toBeNull();

  // 要約は状態分析に使えるモデルだけ。提供元が1つなら絞り込みは出さず、ほかは理由にまとめる
  click(openSummarize);
  expect(screen.queryByRole('radiogroup')).toBeNull();
  await waitFor(async () => expect(await blocked()).toEqual([
    'OpenRouter状態分析に非対応', 'Gemini（無料枠）状態分析に非対応',
    'Gemini API従量課金は対象外', 'Kimi従量課金は対象外', 'DeepSeek従量課金は対象外', 'Mistral非表示に設定',
  ]));
});

test('チャットの設定を取得・表示せず、画像認識と取り込みは保存済みのモデルを使う', async () => {
  const request = await prepare();
  expect(request.mock.calls.map(call => call[0])).toEqual(['/api/model-roles', '/api/settings/model-selection']);
  expect(screen.queryByText(/チャット/)).toBeNull();
  expect(screen.queryByRole('button', { name: /チャット/ })).toBeNull();
  const strong = (await screen.findByText('クリップ取り込み（高精度）')).closest('[data-setting]');
  expect(strong).toHaveTextContent('文書要約');
  expect(strong).toHaveTextContent('クリップ取り込みと同じ');
});

test('要約では保存したモデルを選択済みにして強さだけを変更できる', async () => {
  const request = await prepare();
  request.mockImplementation(async (_url, init) => {
    const payload = requestBody(init);
    return Response.json({ ...old, version: payload.expected_version + 1, roles: payload.roles });
  });
  click(openSummarize);
  click(/ローカル検証/);
  const effort = await screen.findByLabelText('推論の強さ');
  expect(within(effort).getAllByRole('option').map(option => option.textContent)).toEqual(['モデルの既定値', 'off', 'high']);
  fireEvent.change(effort, { target: { value: 'high' } });
  flush();
  click('変更');
  await screen.findByText('要約モデルを保存しました。');
  expect(requestBody(request.mock.calls[2]?.[1]).roles.summarize.routes[0].effort).toBe('high');
  click(openSummarize);
  const updated = await screen.findByLabelText('推論の強さ');
  expect(updated).toHaveValue('high');
  fireEvent.change(updated, { target: { value: 'off' } });
  flush();
  click('変更');
  await waitFor(() => expect(request).toHaveBeenCalledTimes(4));
  expect(requestBody(request.mock.calls[3]?.[1]).roles.summarize.routes[0]).toEqual({
    kind: 'llm', provider: local.provider, model: local.model, effort: 'off',
  });
});

test.each([
  ['画像認識', 'vision'],
  ['クリップ取り込み', 'clip_ingest'],
  ['クリップ取り込み（高精度）', 'clip_ingest_strong'],
])('%sでは強さも同時に保存し、非対応モデルに引き継がない', async (name, key) => {
  const request = await prepare({ ...selection, options: selection.options.map(item => ({ ...item, vision: true })) });
  request.mockImplementation(async () => Response.json({ success: true, results: [] }));
  const open = name + 'のモデルを変更';
  await screen.findByRole('button', { name: open });
  click(open);
  click(/ローカル検証/);
  fireEvent.change(await screen.findByLabelText('推論の強さ'), { target: { value: 'high' } });
  flush();
  click('変更');
  await screen.findByText(name + 'のモデルを保存しました。');
  const path = 'model_routing.classes.' + key + '.reasoning_effort';
  expect(requestBody(request.mock.calls[2]?.[1]).items).toContainEqual({ key: path, value: 'high' });
  click(open);
  expect(await screen.findByLabelText('推論の強さ')).toHaveValue('high');
  click(/文書要約/);
  expect(screen.queryByLabelText('推論の強さ')).toBeNull();
  click('変更');
  await waitFor(() => expect(request).toHaveBeenCalledTimes(4));
  expect(requestBody(request.mock.calls[3]?.[1]).items).toContainEqual({ key: path, value: '' });
});

test('クリップのモデルと強さを一括で元に戻し、やり直す', async () => {
  const request = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(old))
    .mockResolvedValueOnce(Response.json(selection))
    .mockImplementation(async () => Response.json({ success: true }));
  serve(request);
  render(() => <History value={createHistory(() => true)}><ModelRoutes screen={profile()} /></History>);
  const open = 'クリップ取り込みのモデルを変更';
  await waitFor(() => expect(button(open)).toBeEnabled());
  click(open);
  click(/ローカル検証/);
  fireEvent.change(await screen.findByLabelText('推論の強さ'), { target: { value: 'high' } });
  flush();
  click('変更');
  await screen.findByText('元に戻す');
  fireEvent.keyDown(window, { key: 'z', ctrlKey: true });
  await screen.findByText('やり直す');
  expect(requestBody(request.mock.calls[3]?.[1]).items.map((item: {value: unknown}) => item.value)).toEqual([next.provider, next.model, '', false]);
  fireEvent.keyDown(window, { key: 'Z', ctrlKey: true, shiftKey: true });
  await screen.findByText('元に戻す');
  expect(requestBody(request.mock.calls[4]?.[1])).toEqual(requestBody(request.mock.calls[2]?.[1]));
});
