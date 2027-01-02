import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { api, ApiError, json, message } from '../../../platform';
import { path } from '../conversation';
import type { ToolContext, ToolDialog } from '../tools';
import chat from '../chat.module.css';
import style from './roleplay.module.css';

interface Config {
  contextWindowSize?: number; maxOutputTokens?: number; maxMessages?: number; includeReasoning?: boolean;
  summary?: string; excludedMessageIds?: string[];
}
interface Stats { inputTokens?: number; outputTokens: number; reasoningTokens?: number; totalMs: number; tokensPerSecond?: number }
interface Row { id: string; role: string; content: string; characterName?: string; tokens: number; included: boolean; reason?: string }
interface Preview {
  characterName: string; config: Config; inputTokens: number; reservedOutputTokens: number; availableTokens: number;
  overBudget: boolean; countSource: 'estimate' | 'tokenizer'; hasImages: boolean;
  effective: { contextWindowSize: number; maxMessages: number; includeReasoning: boolean; summary: string };
  sections: { source: string; tokens: number; text?: string }[];
  history: Row[]; messages: { role: string; content: unknown }[]; lastGeneration?: Stats;
}

const DRAFT = '__draft__';
const sources: Record<string, string> = {
  instructions: '指示', character: 'キャラクター', persona: 'ペルソナ', scene: 'シーン状態', lore: 'LoreBook', rag: '参照資料',
  summary: '要約', authorNote: '作者ノート', history: '会話', attachments: '添付', reasoning: '推論',
  characterState: '記憶と状態', formatting: '書式',
};
const tabs = { budget: '内訳', history: '会話', prompt: '送る内容' } as const;
const roles: Record<string, string> = { system: '指示', user: '利用者', assistant: '応答' };
const reasons: Record<string, string> = { manual: '除外中', limit: '件数の上限で除外', budget: 'トークンの上限で除外' };
const limits = { contextWindowSize: [512, 2_097_152], maxOutputTokens: [1, 131_072], maxMessages: [0, 10_000] } as const;
const number = (value: number) => Math.round(value).toLocaleString('ja-JP');

/** 話者の指示が共有の要約を外していても、保存済みの要約は残す（ContextManagerModal.tsx editableConfig）。 */
function editable(view: Preview): Config {
  return { ...view.config, contextWindowSize: view.effective.contextWindowSize, maxOutputTokens: view.reservedOutputTokens,
    maxMessages: view.effective.maxMessages, includeReasoning: view.effective.includeReasoning,
    summary: view.config.summary ?? view.effective.summary, excludedMessageIds: view.config.excludedMessageIds ?? [] };
}

/** Vellium の文脈の管理。次の応答へ送る内容を見て、窓・上限・要約・発言の除外をこの会話だけに設定する。 */
export function createContextManager(host: ToolContext, active: () => boolean) {
  const [view, setView] = createSignal<Preview>();
  const [config, setConfig] = createSignal<Config>({});
  const [tab, setTab] = createSignal<keyof typeof tabs>('budget');
  const [busy, setBusy] = createSignal('');
  const [error, setError] = createSignal('');
  const [budget, setBudget] = createSignal<{ contextWindowSize: number; reservedOutputTokens: number }>();
  const [saves, setSaves] = createSignal(0);
  let closed = new AbortController();

  createEffect(() => active() && host.online() && host.id() ? { id: host.id(), saves: saves() } : undefined, current => {
    setBudget(undefined);
    if (!current) return;
    const request = new AbortController();
    void api<{ contextWindowSize: number; reservedOutputTokens: number }>(path(current.id) + '/context/budget', { signal: request.signal })
      .then(setBudget).catch(() => { /* The meter stays hidden. */ });
    return () => request.abort();
  });
  /** 直前の応答が使ったトークンの割合（ContextMeter.tsx）。 */
  const used = createMemo(() => {
    const stats = host.assistant()?.metadata?.generation_stats;
    const limit = budget()?.contextWindowSize;
    if (!limit || !stats?.inputTokens) return;
    return { percent: Math.round(stats.inputTokens / limit * 100), tokens: stats.inputTokens, limit,
      over: stats.inputTokens + (budget()?.reservedOutputTokens ?? 0) > limit * .85 };
  });

  async function read(signal: AbortSignal) {
    const next = await api<Preview>(path(host.id()) + '/context/preview', { ...json('POST', { draft: host.draft() }), signal });
    if (signal.aborted) return;
    setView(next);
    setConfig(editable(next));
  }
  async function act(status: string, work: (signal: AbortSignal) => Promise<unknown>) {
    if (busy()) return;
    const { signal } = closed;
    setBusy(status);
    setError('');
    try {
      await work(signal);
      await read(signal);
      setSaves(n => n + 1);
    } catch (reason) {
      if (!signal.aborted) setError(message(reason));
    } finally { setBusy(''); }
  }
  const invalid = () => (Object.keys(limits) as (keyof typeof limits)[]).some(key => {
    const value = config()[key];
    return typeof value !== 'number' || !Number.isFinite(value) || value < limits[key][0] || value > limits[key][1];
  });
  const changed = () => !!view() && JSON.stringify(config()) !== JSON.stringify(editable(view()!));
  const patch = (fields: Config) => setConfig(previous => ({ ...previous, ...fields }));
  const excluded = () => new Set(config().excludedMessageIds ?? []);
  function toggle(id: string) {
    const rows = excluded();
    if (!rows.delete(id)) rows.add(id);
    patch({ excludedMessageIds: [...rows] });
  }
  const apply = (body: object) => (signal: AbortSignal) =>
    api(path(host.id()) + '/context', { ...json('PATCH', body), signal });
  const compress = async (signal: AbortSignal) => {
    const result = await api<{ summary?: string }>(path(host.id()) + '/compress', { ...json('POST', {}), signal, timeoutMs: 260_000 });
    if (!result.summary) throw new ApiError(502, '要約を作れませんでした。');
  };

  const dialog: ToolDialog = {
    title: '文脈の管理',
    closeLabel: '閉じる',
    wide: true,
    async load(signal) {
      closed = new AbortController();
      signal.addEventListener('abort', () => closed.abort(), { once: true });
      setView(undefined);
      setError('');
      setTab('budget');
      await read(signal);
    },
    body: () => <Show when={view()}>{value => <>
      <div class={style.meter}>
        <strong>{value().countSource === 'estimate' ? '約' : ''}{number(value().inputTokens)} / {number(value().effective.contextWindowSize)} トークン</strong>
        <span class="muted">返答用 {number(value().reservedOutputTokens)}　空き {number(value().availableTokens)}　発言 {value().history.filter(row => row.included).length} / {value().history.length}件</span>
        <meter min="0" max={value().effective.contextWindowSize} high={value().effective.contextWindowSize * .85} aria-label="文脈の使用量"
          value={Math.min(value().effective.contextWindowSize, value().inputTokens + value().reservedOutputTokens)} />
        <Show when={value().overBudget}><p role="alert">上限を超えています。</p></Show>
      </div>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <div class={style.columns}>
        <section class={style.detail}>
          <div class={style.tabs} role="tablist" aria-label="文脈の表示">
            <For each={Object.keys(tabs) as (keyof typeof tabs)[]}>{key =>
              <button type="button" role="tab" aria-selected={tab() === key ? 'true' : 'false'} onClick={() => setTab(key)}>{tabs[key]}</button>}</For>
          </div>
          <div role="tabpanel" class={style.scroll}>
            <Show when={tab() === 'budget'}>
              <For each={value().sections.filter(row => row.tokens > 0).toSorted((a, b) => b.tokens - a.tokens)}>{row =>
                <details>
                  <summary><span>{sources[row.source] ?? row.source}</span><b>{number(row.tokens)}</b></summary>
                  <Show when={row.text}><pre>{row.text}</pre></Show>
                </details>}</For>
              <Show when={value().lastGeneration}>{last => <p class="muted">直前の応答　入力 {last().inputTokens === undefined ? '—' : number(last().inputTokens!)}　出力 {number(last().outputTokens)}　{(last().totalMs / 1000).toFixed(1)}秒
                {last().tokensPerSecond === undefined ? '' : `　${last().tokensPerSecond!.toFixed(1)} トークン/秒`}</p>}</Show>
            </Show>
            <Show when={tab() === 'history'}>
              <For each={value().history} fallback={<p class="muted">発言はまだありません。</p>}>{row =>
                <label class={[style.row, !row.included && style.out]}>
                  <input type="checkbox" checked={!excluded().has(row.id)} disabled={!!busy() || row.id === DRAFT} onChange={() => toggle(row.id)} />
                  <span><b>{row.id === DRAFT ? '入力中の発言' : row.characterName || roles[row.role] || row.role}</b>
                    <Show when={!row.included}><small>{reasons[row.reason ?? 'budget'] ?? '除外'}</small></Show>
                    <span class={style.text}>{row.content || '添付'}</span></span>
                  <small>{number(row.tokens)}</small>
                </label>}</For>
            </Show>
            <Show when={tab() === 'prompt'}>
              <For each={value().messages}>{(row, index) =>
                <details open={value().messages.length < 4}>
                  <summary><span>{index() + 1}　{roles[row.role] ?? row.role}</span></summary>
                  <pre>{typeof row.content === 'string' ? row.content : JSON.stringify(row.content, null, 2)}</pre>
                </details>}</For>
            </Show>
          </div>
        </section>
        <fieldset class={chat.scene} disabled={!!busy() || host.disabled()} aria-label="この会話の文脈の設定">
          <label>文脈の上限（トークン）<input type="number" min={limits.contextWindowSize[0]} max={limits.contextWindowSize[1]}
            value={config().contextWindowSize ?? ''} onInput={e => patch({ contextWindowSize: e.currentTarget.valueAsNumber })} /></label>
          <label>返答用に空ける量（トークン）<input type="number" min={limits.maxOutputTokens[0]} max={limits.maxOutputTokens[1]}
            value={config().maxOutputTokens ?? ''} onInput={e => patch({ maxOutputTokens: e.currentTarget.valueAsNumber })} /></label>
          <label>送る発言の上限（0 で制限なし）<input type="number" min={limits.maxMessages[0]} max={limits.maxMessages[1]}
            value={config().maxMessages ?? ''} onInput={e => patch({ maxMessages: e.currentTarget.valueAsNumber })} /></label>
          <label class={style.check}><input type="checkbox" checked={config().includeReasoning !== false}
            onChange={e => patch({ includeReasoning: e.currentTarget.checked })} />過去の推論も送る</label>
          <label>要約<textarea rows="5" maxlength="100000" value={config().summary ?? ''}
            onInput={e => patch({ summary: e.currentTarget.value })} /></label>
          <Show when={invalid()}><p role="alert">上限の範囲を確認してください。</p></Show>
          <div class={style.actions}>
            <button type="button" class="outline" disabled={changed() || value().history.filter(row => row.id !== DRAFT).length < 2}
              onClick={() => void act('圧縮中…', compress)}>会話を圧縮</button>
            <button type="button" class="outline" onClick={() => void act('保存中…', apply({ reset: true }))}>既定に戻す</button>
            <button type="button" class="primary" disabled={!changed() || invalid()}
              onClick={() => void act('保存中…', apply({ config: config() }))}>適用</button>
          </div>
          <p class={chat.statusText} role="status">{busy()}</p>
        </fieldset>
      </div>
    </>}</Show>,
  };

  return {
    dialog,
    meter: () => <Show when={used()}>{value =>
      <button type="button" class={[style.usage, value().over && style.near]} disabled={host.disabled()} onClick={() => host.open(dialog)}
        title={`文脈の使用量　${number(value().tokens)} / ${number(value().limit)} トークン`}
        aria-label={`文脈の使用量 ${value().percent}%`}>文脈 {value().percent}%</button>}
    </Show>,
  };
}
