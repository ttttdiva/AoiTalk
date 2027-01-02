import { createEffect, createMemo, createSignal, onSettled, Show } from 'solid-js';
import { api, request } from '../../platform';
import type { ToolContext } from '../chat/tools';
import { feelingOf, type CompanionReaction } from '../companion/feeling';
import type { Mood } from '../companion/dialogue';
import type { Rig } from './api';
import { RigStage } from './RigStage';
import { playable, rigPath } from './rig-runtime';
import type { VoicePlayback } from './playback';
import css from './rig.module.css';

/** Expression names a model may carry for each feeling, the closest first. */
const faces: Record<Mood, string[]> = {
  neutral: [], happy: ['happy'], shy: ['shy', 'embarrassed', 'happy'], surprised: ['surprised'],
  annoyed: ['annoyed', 'angry', 'worried'], sad: ['sad', 'worried'],
};
/** The reply is analysed after it is shown, so the feeling is read again a little later. */
const readAgain = [0, 15_000, 40_000, 90_000];

function Still(props: { character: string; name: string }) {
  const [url, setUrl] = createSignal('');
  onSettled(() => {
    const controller = new AbortController();
    let source: string | undefined;
    void request(rigPath(props.character) + '/source.png', { signal: controller.signal })
      .then(response => response.blob()).then(blob => {
        if (controller.signal.aborted || blob.type !== 'image/png') return;
        source = URL.createObjectURL(blob);
        setUrl(source);
      }).catch(() => { /* The conversation remains available without an avatar. */ });
    return () => {
      controller.abort();
      if (source) URL.revokeObjectURL(source);
    };
  });
  return <Show when={url()}>{src =>
    <img class={css.still} src={src()} width="320" height="400" alt={props.name}/>}</Show>;
}

export function ChatRig(props: {
  host: Pick<ToolContext, 'actor' | 'session' | 'settings' | 'assistant' | 'available' | 'live' | 'last' | 'navigate'>;
  playback: VoicePlayback; recording: boolean; hide: () => void;
  /** Display name of the session's character; the slug stands in while it is unknown. */
  name?: string | undefined;
}) {
  const [reload, setReload] = createSignal(0);
  const [emotion, setEmotion] = createSignal<string>();
  const [feeling, setFeeling] = createSignal<{ character: string; mood: Mood }>();
  const slug = createMemo(() => {
    const session = props.host.session();
    const speaker = props.playback.speaker();
    if (session?.is_group_chat) {
      const selected = speaker || props.host.assistant()?.metadata?.character_name;
      return selected && session.group_character_names?.includes(selected) ? selected : '';
    }
    return session?.character_name || props.host.settings().character_name || '';
  });
  const binding = createMemo(() => {
    const actor = props.host.actor();
    const value = slug();
    return actor && value && props.host.available() ? { actor, value, epoch: reload() } : undefined;
  });
  const [loaded, setLoaded] = createSignal<{ source: ReturnType<typeof binding>; rig?: Rig }>(
    () => ({ source: binding() }),
  );
  const read = () => loaded().rig;
  const state = createMemo(() => props.recording || props.playback.hearing() ? 'listening'
    : props.host.live() ? 'thinking' : props.host.last()?.role === 'user' ? 'listening' : 'idle');
  const retry = () => setReload(n => n + 1);
  let lastId: string | undefined;
  let pending = false;

  createEffect(binding, current => {
    // A different account, character, connection, or revalidation drops the prior object first.
    setEmotion(undefined);
    if (!current) return;
    const controller = new AbortController();
    void api<Rig>(rigPath(current.value), { signal: controller.signal }).then(result => {
      if (!controller.signal.aborted && result.character_id && Array.isArray(result.builds)) setLoaded({ source: current, rig: result });
    }).catch(() => { /* 401 expires the shared session. No stale image survives other denials. */ });
    return () => controller.abort();
  });

  createEffect(() => ({ row: props.host.last(), live: props.host.live(), current: slug() }), turn => {
    const row = turn.row;
    if (turn.live) pending = true;
    if (!row || row.id === lastId && !pending) return;
    const first = !lastId;
    lastId = row.id;
    if (row.role === 'user') {
      pending = true;
      setEmotion(undefined);
    } else if (row.role === 'assistant' && pending && !turn.live && !first) {
      pending = false;
      if (row.metadata?.generation_status === 'cancelled' ||
          row.metadata?.character_name && row.metadata.character_name !== turn.current) return;
      setEmotion(row.metadata?.is_error || row.metadata?.generation_status === 'failed'
        ? 'worried' : row.metadata?.character_reaction || 'happy');
    }
  });

  // Vellium's current feeling of the shown character, read when the conversation moves.
  createEffect(() => ({ session: props.host.session()?.id, character: read()?.character_id, live: props.host.live(),
    row: props.host.last()?.id }), current => {
    if (!current.session || !current.character || current.live) return;
    const { session, character } = current;
    const controller = new AbortController();
    const timers = readAgain.map(delay => setTimeout(() => {
      void api<CompanionReaction>(`/api/conversations/${encodeURIComponent(session)}/character-engine/${encodeURIComponent(character)}/companion`,
        { signal: controller.signal }).then(state => {
        const mood = feelingOf(state)?.mood;
        if (!controller.signal.aborted) setFeeling(mood && state.values ? { character, mood } : undefined);
      }).catch(() => { /* A character without a recorded state keeps the reply's own expression. */ });
    }, delay));
    return () => { controller.abort(); timers.forEach(clearTimeout); };
  });
  const face = createMemo(() => {
    const own = feeling();
    return emotion() !== 'worried' && own && own.character === read()?.character_id ? faces[own.mood] : emotion();
  });

  onSettled(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    // Returning to the tab must not remount a loaded avatar: the reload epoch
    // would refetch and re-verify every package asset while nothing is shown.
    // Only retry when the current binding has no rig yet (failed first load).
    const revalidate = () => { if (binding() && loaded().source !== binding()) retry(); };
    window.addEventListener('focus', revalidate, options);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) revalidate(); }, options);
    return () => controller.abort();
  });

  const active = createMemo(() => {
    const current = read();
    return current?.builds.find(item => item.id === current.active_revision);
  });
  const display = createMemo(() => {
    const effective = read();
    const source = loaded().source;
    const model = active();
    if (!effective || !source || !effective.has_source && !model) return;
    return { character: effective.character_id, slug: source.value, model, still: effective.has_source };
  }, { equals: (a, b) => a?.character === b?.character && a?.slug === b?.slug &&
    a?.model?.id === b?.model?.id && a?.still === b?.still });
  return <Show keyed when={display()}>{item =>
    <section class={css.companion} aria-label="会話アバター">
      <div class={css.bar}>
        <button title="アバターを設定" class={css.manage}
          onClick={() => props.host.navigate('characters', item.character, 'avatar')}>{props.name || item.slug}</button>
        <button title="アバターを隠す" aria-label="アバターを隠す" onClick={() => props.hide()}>×</button>
      </div>
      <Show when={item.model && playable(item.model) && item.model} fallback={
        <Show when={item.still} fallback={<small>この版を再生できません。</small>}>
          <Still character={item.character} name={props.name || item.slug}/>
        </Show>
      }>{model =>
        <RigStage character={item.character} slug={item.slug} build={model().id} mode="conversation-v1"
          state={state()} expression={face()} playback={props.playback} retry={retry}/>}
      </Show>
    </section>}
  </Show>;
}
