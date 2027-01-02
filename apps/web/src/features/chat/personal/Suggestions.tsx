import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { api, json, message } from '../../../platform';
import { path } from '../conversation';
import type { CharacterEntry, ToolContext } from '../tools';
import { Icon } from '../../../Icon';
import style from './roleplay.module.css';

interface Preferences { homeCharacterSuggestionsEnabled: boolean; replySuggestionsEnabled: boolean }
type Toggle = keyof Preferences;
const route = '/api/character-chat/preferences';
const labels: Record<Toggle, string> = { replySuggestionsEnabled: '返信の候補', homeCharacterSuggestionsEnabled: '新しい会話のキャラクター候補' };

/**
 * Vellium の返信候補（useReplySuggestions.ts）と、始めの画面のキャラクター候補。
 * 候補は返答ごとに 1 回だけ作り、作り直しは利用者が押したときだけ行う。
 */
export function createSuggestions(host: ToolContext, active: () => boolean, options: () => CharacterEntry[]) {
  const [settings, setSettings] = createSignal<Preferences>();
  const [state, setState] = createSignal<{ key: string; rows: string[]; loading: boolean; error: string }>();
  const [round, setRound] = createSignal(0);
  const cache = new Map<string, string[]>();
  const dismissed = new Set<string>();

  createEffect(() => active() && host.online(), on => {
    if (!on) return;
    const request = new AbortController();
    void api<Preferences>(route, { signal: request.signal }).then(setSettings).catch(() => { /* Both stay off. */ });
    return () => request.abort();
  });

  const key = createMemo(() => {
    const last = host.last();
    round();
    return active() && host.online() && settings()?.replySuggestionsEnabled && !host.disabled() && last?.role === 'assistant' &&
      !dismissed.has(last.id) ? host.id() + '/' + last.id : '';
  });
  createEffect(() => ({ key: key(), round: round() }), current => {
    if (!current.key) return;
    const kept = cache.get(current.key);
    if (kept) { setState({ key: current.key, rows: kept, loading: false, error: '' }); return; }
    const request = new AbortController();
    setState({ key: current.key, rows: [], loading: true, error: '' });
    void api<{ suggestions: string[] }>(path(host.id()) + '/reply-suggestions',
      { ...json('POST', {}), signal: request.signal, timeoutMs: 260_000 }).then(result => {
      cache.set(current.key, result.suggestions);
      if (!request.signal.aborted) setState({ key: current.key, rows: result.suggestions, loading: false, error: '' });
    }).catch(reason => {
      if (!request.signal.aborted) setState({ key: current.key, rows: [], loading: false, error: message(reason) });
    });
    return () => request.abort();
  });
  const shown = createMemo(() => state()?.key === key() ? state() : undefined);

  function toggle(name: Toggle) {
    const next = !settings()?.[name];
    void host.manage('保存中…', async (_, signal) => {
      setSettings(await api<Preferences>(route, { ...json('PATCH', { [name]: next }), signal }));
    });
  }

  return {
    menu: () => <Show when={active() && settings()}>{value =>
      <For each={Object.keys(labels) as Toggle[]}>{name =>
        <button aria-pressed={value()[name] ? 'true' : 'false'} onClick={() => toggle(name)}>
          {labels[name]}　{value()[name] ? 'オン' : 'オフ'}</button>}</For>}
    </Show>,
    panel: () => <>
      <Show when={shown()}>{value =>
        <div class={style.bar} role="group" aria-label="返信の候補" aria-busy={value().loading ? 'true' : 'false'}>
          <Show when={value().loading}><span role="status" class={style.grow}>返信の候補を考えています…</span></Show>
          <Show when={value().error}><span role="alert" class={style.grow}>{value().error}</span></Show>
          <For each={value().rows}>{row =>
            <button type="button" class={['outline', style.chip]} title="入力欄に入れる" onClick={() => host.append(row)}>{row}</button>}</For>
          <span class={style.gap} />
          <button type="button" class="icon" title="候補を作り直す" aria-label="候補を作り直す" disabled={value().loading}
            onClick={() => { cache.delete(value().key); setRound(n => n + 1); }}><Icon name="reload" /></button>
          <button type="button" class="icon" title="候補を閉じる" aria-label="候補を閉じる"
            onClick={() => { const id = host.last()?.id; if (id) dismissed.add(id); setRound(n => n + 1); }}><Icon name="close" /></button>
        </div>}
      </Show>
      <Show when={active() && !host.id() && settings()?.homeCharacterSuggestionsEnabled && options().length}>
        <div class={style.bar} role="group" aria-label="キャラクターの候補">
          <For each={options().slice(0, 6)}>{row =>
            <button type="button" class={['outline', style.face]} aria-pressed={host.settings().character_name === row.slug ? 'true' : 'false'}
              onClick={() => host.setSettings({ ...host.settings(), character_name: row.slug })}>
              <Show when={row.avatar_url}>{src => <img src={src()} alt="" width="28" height="28" />}</Show>{row.name}</button>}</For>
        </div>
      </Show>
    </>,
  };
}
