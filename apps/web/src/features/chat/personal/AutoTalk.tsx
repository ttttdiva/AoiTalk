import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { api, ApiError, json, message } from '../../../platform';
import { path, type ChatMessage } from '../conversation';
import type { ToolContext } from '../tools';
import { Icon } from '../../../Icon';
import style from './roleplay.module.css';

interface Speaker { slug: string; name: string }

const TURNS = [1, 50, 5] as const;
const DELAY = [0, 10, 0.5] as const;
const KEY = 'aoitalk-auto-conversation';

function stored() {
  try {
    const value = JSON.parse(localStorage.getItem(KEY) ?? '{}') as { turns?: number; delay?: number };
    return { turns: within(value.turns, TURNS), delay: within(value.delay, DELAY) };
  } catch { return { turns: TURNS[2] as number, delay: DELAY[2] as number }; }
}
function within(value: unknown, [low, high, fallback]: readonly [number, number, number]) {
  return typeof value === 'number' && Number.isFinite(value) ? Math.max(low, Math.min(high, value)) : fallback;
}
const wait = (ms: number, signal: AbortSignal) => new Promise<void>((resolve, reject) => {
  const timer = setTimeout(resolve, ms);
  signal.addEventListener('abort', () => { clearTimeout(timer); reject(signal.reason as Error); }, { once: true });
});

/** Vellium の nextCharacterTurn と自動会話（AutoConversationControl.tsx）。利用者の発言なしで話者を進める。 */
export function createAutoTalk(host: ToolContext, active: () => boolean) {
  const [speakers, setSpeakers] = createSignal<Speaker[]>([]);
  const [turns, setTurns] = createSignal(stored().turns);
  const [delay, setDelay] = createSignal(stored().delay);
  const [now, setNow] = createSignal<{ name: string; done: number; total: number }>();
  const [stopping, setStopping] = createSignal(false);
  const [error, setError] = createSignal('');
  let run: AbortController | undefined;
  let ending = false;
  const group = createMemo(() => active() && host.online() && !!host.session()?.is_group_chat && host.session()?.id === host.id());

  const order = async (id: string, signal: AbortSignal) =>
    (await api<{ characters: Speaker[] }>(path(id) + '/next-turn', { signal })).characters;

  createEffect(() => group() ? host.id() + '/' + (host.last()?.id ?? '') : '', key => {
    if (!key) { setSpeakers([]); return; }
    const request = new AbortController();
    void order(host.id(), request.signal).then(setSpeakers).catch(() => { /* The buttons appear with the next message. */ });
    return () => request.abort();
  });

  async function talk(id: string, speaker: Speaker, auto: boolean, signal: AbortSignal) {
    const before = host.last()?.id;
    try {
      await api<{ message: ChatMessage }>(path(id) + '/next-turn', {
        ...json('POST', { character: speaker.slug, auto }), signal, timeoutMs: 420_000,
      });
    } catch (reason) {
      // A proxy may give up on a long answer that the server still finishes.
      if (!(reason instanceof ApiError) || ![0, 502, 504, 524].includes(reason.status) || reason.message.includes('応答')) throw reason;
      for (let i = 0; i < 30 && host.last()?.id === before; i++) {
        await wait(5_000, signal);
        await host.reloadMessages();
      }
      if (host.last()?.id === before) throw reason;
    }
    await host.reloadMessages();
  }

  async function begin(total: number, chosen?: Speaker) {
    const id = host.id();
    if (run || host.disabled() || !id) return;
    const controller = run = new AbortController();
    const { signal } = controller;
    ending = false;
    setStopping(false);
    setError('');
    try {
      for (let done = 0; done < total && !ending; done++) {
        const next = chosen ?? (await order(id, signal))[0];
        if (!next) break;
        setNow({ name: next.name, done, total });
        await talk(id, next, !chosen, signal);
        if (done + 1 < total && !ending) await wait(delay() * 1000, signal);
      }
    } catch (reason) {
      if (!signal.aborted) setError(message(reason));
    } finally {
      if (run === controller) run = undefined;
      setNow(undefined);
      setStopping(false);
    }
  }
  function remember() {
    try { localStorage.setItem(KEY, JSON.stringify({ turns: turns(), delay: delay() })); } catch { /* Storage can be disabled. */ }
  }

  return {
    busy: () => !!now(),
    cancel: () => { ending = true; run?.abort(); },
    panel: () => <Show when={group() && speakers().length}>
      <div class={style.bar} role="group" aria-label="キャラクター同士の会話">
        <Show when={now()} fallback={<>
          <span class={style.name}>次の話者</span>
          <For each={speakers()}>{row =>
            <button type="button" class="outline" disabled={host.disabled()} onClick={() => void begin(1, row)}>{row.name}</button>}</For>
          <Show when={speakers().length > 1}><span class={style.auto}>
            <label>回数<input type="number" min={TURNS[0]} max={TURNS[1]} step="1" value={turns()}
              onChange={e => { setTurns(Math.round(within(e.currentTarget.valueAsNumber, TURNS))); remember(); }} /></label>
            <label>間隔（秒）<input type="number" min={DELAY[0]} max={DELAY[1]} step="0.5" value={delay()}
              onChange={e => { setDelay(within(e.currentTarget.valueAsNumber, DELAY)); remember(); }} /></label>
            <button type="button" class="primary" disabled={host.disabled()} onClick={() => void begin(turns())}>自動会話</button>
          </span></Show>
        </>}>{value => <>
          <span role="status" class={style.grow}>{value().name}が話しています…
            <Show when={value().total > 1}>　{value().done + 1} / {value().total}</Show></span>
          <Show when={value().total > 1}>
            <progress value={value().done} max={value().total} aria-label="自動会話の進み" />
            <button type="button" class="outline" disabled={stopping()} onClick={() => { ending = true; setStopping(true); }}>
              {stopping() ? 'この発言で終了' : '停止'}</button>
          </Show>
        </>}</Show>
        <Show when={error()}><p role="alert" class={style.wide}>{error()}
          <button type="button" class="icon" aria-label="閉じる" title="閉じる" onClick={() => setError('')}><Icon name="close" /></button></p></Show>
      </div>
    </Show>,
  };
}
