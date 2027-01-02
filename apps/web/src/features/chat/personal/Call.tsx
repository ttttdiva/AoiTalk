import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { Icon } from '../../../Icon';
import { ApiError, sessionSignal } from '../../../platform';
import { createConversation, displayTime, stableId } from '../conversation';
import type { ToolContext } from '../tools';
import type { VoicePlayback } from './voice';
import {
  checkVoice, endVoice, listActive, modes, startVoice,
  type CallUpdate, type Channel, type Mode, type Transport,
} from './CallProtocol';
import styles from './Call.module.css';

type View = 'closed' | 'setup' | 'history' | 'starting' | 'active' | 'ending' | 'ended';
type Call = {
  controller: AbortController;
  actor: string;
  creation?: Promise<Channel>;
  stream?: MediaStream;
  transport?: Transport;
  listening: boolean;
  muted: boolean;
  interrupting: boolean;
};

// Carry only the setup panel to a newly created chat. No permission, media,
// automatic start, or identifying data is retained across a login boundary.
let setup: {id:string; scope:AbortSignal; mode:Mode; until:number; include:boolean} | undefined;
const description = (reason: unknown) => {
  if (reason instanceof ApiError) {
    if (reason.code.startsWith('voice_')) return reason.message;
    if ([401,403].includes(reason.status)) return '通話の権限を確認できませんでした。';
    if ([404,410].includes(reason.status)) return '通話は終了しました。';
    if (reason.status === 409) return '接続中の通話や、会話の設定を確認してください。';
    if (reason.status === 429) return '音声の利用上限に達しました。';
    if (reason.status === 0) return 'サーバーに接続できません。通信状態を確認してください。';
  }
  if (reason instanceof DOMException && ['NotAllowedError','NotFoundError','NotReadableError'].includes(reason.name)) {
    return 'マイクの接続とブラウザーの使用許可を確認してください。';
  }
  return '通話を続けられませんでした。会話履歴を確認してください。';
};
const stopTracks = (stream: MediaStream) => stream.getTracks().forEach(track => track.stop());

export function createCall(host: ToolContext, playback: VoicePlayback) {
  const allowed = createMemo(() => {
    const caps = host.capabilities();
    return !!host.actor() && caps?.profile === 'personal' &&
      caps.features.voice_input === true && caps.features.tts_output === true;
  });
  const [view, setView] = createSignal<View>('closed');
  const [mode,setMode] = createSignal<Mode>('pipeline');
  const [notice,setNotice] = createSignal('');
  const [error,setError] = createSignal('');
  const [muted,setMuted] = createSignal(false);
  const [canSend,setCanSend] = createSignal(false);
  const [interrupting,setInterrupting] = createSignal(false);
  const [user,setUser] = createSignal('');
  const [answer,setAnswer] = createSignal('');
  const [active,setActive] = createSignal<Channel[]>([]);
  const [loading,setLoading] = createSignal(false);
  const [recovering,setRecovering] = createSignal(false);
  const busy = () => ['starting','active','ending'].includes(view()) || recovering();
  const scope = sessionSignal();
  let run: Call | undefined;
  let reading: AbortController | undefined;
  let recovery: AbortController | undefined;
  let preparing: {key:string;id:string} | undefined;
  let closing = false;
  let disposed = false;
  let panel: HTMLElement | undefined;
  let trigger: HTMLElement | undefined;

  const current = (call:Call) => run === call && !call.controller.signal.aborted && !scope.aborted && !disposed;
  const focus = () => queueMicrotask(() => panel?.focus({ preventScroll:false }));
  const resetLines = () => { setUser(''); setAnswer(''); setCanSend(false); setMuted(false); setInterrupting(false); };
  const reset = () => {
    reading?.abort();
    reading = undefined;
    if (recovery) {
      recovery.abort();
      recovery = undefined;
      host.lock(false);
    }
    setActive([]);
    setLoading(false);
    setRecovering(false);
    setError('');
    setNotice('');
    resetLines();
  };

  async function finish(call:Call, reason?:unknown, dismiss = false) {
    if (run !== call) return;
    run = undefined;
    closing = true;
    call.controller.abort();
    playback.listening(false);
    resetLines();
    setView(dismiss ? 'closed' : 'ending');
    setNotice('通話を終了中…');
    let status = reason ? '接続していません' : '通話を終了しました。';
    let message = reason ? description(reason) : '';
    try {
      if (call.creation && !scope.aborted) {
        // Cancelling while POST is in flight still needs exactly one end.
        const channel = await call.creation.catch(() => undefined);
        if (channel && !scope.aborted && call.actor === host.actor()) {
          if (await endVoice(channel)) status = '通話を終了しました。履歴の反映を待っています。';
        }
      }
    } catch {
      message = 'マイクを停止しました。サーバー側の終了を確認できないため、接続中の通話を確認してください。';
    } finally {
      closing = false;
      if (!disposed && !scope.aborted) {
        host.lock(false);
        if (!dismiss) {
          setNotice(status);
          setError(message);
          setView('ended');
          if (host.available()) host.refreshHistory();
        }
      }
    }
  }

  function cancel() {
    reset();
    setView('closed');
    if (run) void finish(run, undefined, true);
  }
  function close() {
    if (run || closing || recovering()) return;
    cancel();
    trigger?.focus();
  }

  function open(button: HTMLElement, history = false) {
    if (run || closing || !allowed() || host.disabled() || recovering()) return;
    trigger = button;
    reset();
    if (history) void loadHistory();
    else setView('setup');
    focus();
  }

  async function loadHistory() {
    if (run || closing || !allowed() || recovering()) return;
    reset();
    const read = reading = new AbortController();
    setView('history');
    setLoading(true);
    try {
      const rows = await listActive(host.actor(),read.signal);
      if (!read.signal.aborted) setActive(rows);
    } catch (reason) {
      if (!read.signal.aborted) setError(description(reason));
    } finally {
      if (reading === read) { reading = undefined; setLoading(false); }
    }
  }

  async function recover(channel:Channel) {
    if (run || closing || reading || recovery || !allowed() || channel.actor !== host.actor()) return;
    if (!window.confirm('他のタブや端末で利用中の場合も、この通話は終了します。終了しますか？')) return;
    const read = recovery = new AbortController();
    setError('');
    setRecovering(true);
    host.lock(true);
    try {
      await checkVoice(channel, read.signal, true);
      read.signal.throwIfAborted();
      const pending = await endVoice(channel);
      if (read.signal.aborted) return;
      setActive(rows => rows.filter(item => item.id !== channel.id));
      setMode(channel.mode);
      setNotice(pending ? '通話を終了しました。履歴を反映中です。' : '通話を終了しました。');
      if (channel.conversationId === host.id()) setView('ended');
      host.refreshHistory();
    } catch (reason) {
      if (!read.signal.aborted) setError(description(reason));
    } finally {
      if (recovery === read) {
        recovery = undefined;
        setRecovering(false);
        host.lock(false);
      }
    }
  }

  async function prepare(call:Call) {
    const key = JSON.stringify(host.settings());
    const include = host.projectContext();
    if (preparing?.key !== key) preparing = { key,id:stableId() };
    const created = await createConversation(preparing.id,host.settings(),call.controller.signal,true);
    if (!current(call)) return;
    setup = { id:created.id, mode:mode(), scope, until:Date.now() + 15_000, include };
    run = undefined;
    host.lock(false);
    setView('closed');
    host.openSession(created.id);
  }

  function watch(call:Call, channel:Channel) {
    const {signal} = call.controller;
    let timer: number;
    let failures = 0;
    async function poll() {
      if (!current(call)) return;
      try {
        await checkVoice(channel,signal);
        failures = 0;
      } catch (reason) {
        if (!current(call)) return;
        if (!(reason instanceof ApiError) || [401,403,404,409,410].includes(reason.status) || ++failures >= 3) {
          void finish(call,reason);
          return;
        }
      }
      if (current(call)) timer = window.setTimeout(poll,1500);
    }
    timer = window.setTimeout(poll,1500);
    signal.addEventListener('abort',() => clearTimeout(timer),{once:true});
  }

  async function begin() {
    if (run || closing || !allowed() || host.disabled() || !host.available() || host.session()?.is_group_chat || recovering()) return;
    reset();
    const call:Call = {controller:new AbortController(), actor:host.actor(), muted:false, listening:false, interrupting:false};
    run = call;
    host.lock(true);
    const {signal} = call.controller;
    const which = mode();
    const session = host.session();
    const include = host.projectContext();
    setView('starting');
    setNotice('会話を準備中…');
    try {
      if (!host.id()) { await prepare(call); return; }
      if (!session || session.id !== host.id()) throw new ApiError(409,'');
      if (!navigator.mediaDevices?.getUserMedia || (which === 'pipeline' ? !globalThis.MediaRecorder : !globalThis.RTCPeerConnection)) {
        throw new ApiError(400, 'このブラウザーでは通話できません。HTTPS接続と対応機能を確認してください。','voice_device');
      }
      let context:AudioContext | undefined;
      if (which === 'realtime_character_tts') {
        const audio = context = new AudioContext();
        signal.addEventListener('abort', () => { void audio.close().catch(() => undefined); }, {once:true});
        await audio.resume();
        signal.throwIfAborted();
      }
      setNotice('マイクの使用許可を待っています…');
      const stream = await navigator.mediaDevices.getUserMedia({ audio:true });
      if (!current(call)) { stopTracks(stream); return; }
      call.stream = stream;
      signal.addEventListener('abort', () => stopTracks(stream), {once:true});
      const tracks = stream.getAudioTracks();
      if (!tracks.length) throw new ApiError(400, 'マイクが見つかりません。', 'voice_device');
      for (const track of tracks) track.onended = () => { if (current(call)) void finish(call,new ApiError(400,'マイクの接続が切れました。','voice_device')); };
      setNotice('通話を接続中…');
      call.creation = startVoice(which,call.actor,session,include);
      const channel = await call.creation;
      if (!current(call)) return;
      watch(call,channel);
      let connected = false;
      let ready = false;
      const deadline = window.setTimeout(() => {
        if (current(call)) void finish(call,new ApiError(0,'通話の接続がタイムアウトしました。','voice_timeout'));
      }, 30_000);
      signal.addEventListener('abort', () => clearTimeout(deadline),{once:true});
      const update:CallUpdate = {
        ready() {
          connected = true;
          if (!current(call) || ready || !call.transport) return;
          ready = true;
          clearTimeout(deadline);
          setView('active');
          if (which !== 'pipeline') update.state('聞き取り中',true);
        },
        state(text,listening) {
          if (!current(call)) return;
          setNotice(text);
          call.listening = listening;
          playback.listening(listening && !call.muted);
        },
        line(who,text) { if (current(call)) (who === 'user' ? setUser : setAnswer)(text.slice(-4096)); },
        history() { if (current(call)) host.refreshHistory(); },
        fail(reason) { if (current(call)) void finish(call,reason); },
        canSend(value) { if (current(call)) setCanSend(value); },
      };
      if (which === 'pipeline') {
        const {connectPipeline} = await import('./CallPipeline');
        signal.throwIfAborted();
        call.transport = connectPipeline(channel,stream,session,host,include,playback,update,signal);
      } else {
        const {connectRtc} = await import('./CallRtc');
        signal.throwIfAborted();
        call.transport = await connectRtc(channel,stream,session.character_name,playback,update,signal,context);
      }
      if (connected) update.ready();
    } catch (reason) {
      if (current(call)) void finish(call,reason);
    }
  }

  function mute() {
    const call = run;
    if (!call?.stream) return;
    call.muted = !call.muted;
    for (const track of call.stream.getAudioTracks()) track.enabled = !call.muted;
    playback.listening(call.listening && !call.muted);
    setMuted(call.muted);
  }
  async function interrupt() {
    const call = run;
    if (!call?.transport || call.interrupting) return;
    call.interrupting = true;
    setInterrupting(true);
    try {
      await call.transport.interrupt();
    } catch (reason) {
      if (current(call)) void finish(call,reason);
    } finally {
      call.interrupting = false;
      if (current(call)) setInterrupting(false);
    }
  }

  createEffect(() => view() === 'active' && mode() === 'pipeline' ?
    { live:host.live(), assistant:host.assistant() } : undefined,
    value => { if (value) run?.transport?.observe?.(value.live,value.assistant); });
  createEffect(() => [allowed(), host.online()], ([enabled,online]) => {
    if (!enabled) cancel();
    else if (!online && run) void finish(run,new ApiError(0,''));
  });
  onSettled(() => {
    if (setup && (setup.scope !== scope || setup.until < Date.now())) setup = undefined;
    if (setup?.id === host.id() && allowed()) {
      setMode(setup.mode);
      host.restoreProjectContext(setup.include);
      setup = undefined;
      setView('setup');
      focus();
    }
    const expire = () => { if (setup?.scope === scope) setup = undefined; cancel(); };
    scope.addEventListener('abort',expire,{once:true});
    window.addEventListener('pagehide',cancel);
    return () => {
      disposed = true;
      scope.removeEventListener('abort',expire);
      window.removeEventListener('pagehide',cancel);
      cancel();
    };
  });

  return {
    busy,
    cancel,
    menu: () => <Show when={allowed()}>
      <button type="button" disabled={host.disabled()} onClick={e => open(e.currentTarget,true)}>通話と会話履歴</button>
    </Show>,
    action: () => <Show when={allowed() && !host.session()?.is_group_chat}>
      <button type="button" class="icon" aria-label="音声通話" title="音声通話"
        aria-expanded={view() !== 'closed' ? 'true' : 'false'} disabled={host.disabled() && view() === 'closed'}
        onClick={e => view() === 'closed' ? open(e.currentTarget) : busy() ? focus() : close()}>
        <svg width="17" height="17" viewBox="0 0 24 24" aria-hidden="true" fill="none"
          stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
          <path d="M7 3H4a2 2 0 0 0-2 2c.5 8.6 8.4 16.5 17 17a2 2 0 0 0 2-2v-3a2 2 0 0 0-1.4-1.9L16 14l-2.4 2.1a16 16 0 0 1-5.7-5.7L10 8 8.9 4.4A2 2 0 0 0 7 3Z" />
        </svg>
      </button>
    </Show>,
    panel: () => <Show when={allowed() && view() !== 'closed'}>
      <section class={styles.call} aria-label="音声通話" tabindex="-1" ref={element => { panel = element; }}
        onKeyDown={e => { if (e.key === 'Escape' && !e.isComposing) close(); }}>
        <header>
          <strong>{view() === 'history' ? '接続中の通話' : '音声通話'}</strong>
          <span class="muted" role="status">{muted() ? 'マイクはミュート中' : notice()}</span>
          <Show when={!busy()}>
            <button type="button" class="icon" aria-label="通話パネルを閉じる" title="通話パネルを閉じる" onClick={close}><Icon name="close" /></button>
          </Show>
        </header>
        <Show when={error()}><p class={styles.failure} role="alert">{error()}</p></Show>
        <Show when={view() === 'setup' || view() === 'ended'}>
          <div class={styles.actions}>
            <select aria-label="通話方式" value={mode()} onChange={e => setMode(e.currentTarget.value as Mode)}>
              <For each={Object.entries(modes)}>{([key, label]) => <option value={key}>{label}</option>}</For>
            </select>
            <button type="button" class="primary" disabled={host.disabled() || !host.available() || !!host.session()?.is_group_chat}
              onClick={() => void begin()}>
              {!host.id() ? '会話を作成して続ける' : view() === 'ended' ? '再接続' : '通話を開始'}
            </button>
            <button type="button" disabled={!host.online()} onClick={() => void loadHistory()}>接続中の通話</button>
            <Show when={host.id()}>
              <button type="button" onClick={() => { close(); host.refreshHistory(); }}>会話履歴に戻る</button>
            </Show>
          </div>
          <Show when={host.session()?.project_id}><p class="muted">プロジェクトの文脈　{host.projectContext() ? 'オン' : 'オフ'}</p></Show>
        </Show>
        <Show when={view() === 'history'}>
          <Show when={!loading()} fallback={<span role="status">通話を確認中…</span>}>
            <For each={active()} fallback={<Show when={!error()}><p class="muted">接続中の通話はありません。</p></Show>}>
              {row => <div class={styles.actions}>
                <span>{modes[row.mode]} · {displayTime(row.created,true)}</span>
                <button type="button" class="outline" disabled={recovering()}
                  onClick={() => { close(); host.openSession(row.conversationId); }}>会話履歴を開く</button>
                <button type="button" class={styles.failure} disabled={recovering()} onClick={() => void recover(row)}>この通話を終了</button>
              </div>}
            </For>
          </Show>
          <div class={styles.actions}>
            <RefreshOnReturn blocked={recovering() || loading()} run={() => void loadHistory()}/>
            <button type="button" disabled={recovering()} onClick={() => { reset(); setView('setup'); }}>通話設定へ</button>
            <Show when={host.id()}><button type="button" disabled={recovering()} onClick={() => {close(); host.refreshHistory();}}>会話履歴に戻る</button></Show>
          </div>
        </Show>
        <Show when={view() === 'starting' || view() === 'active'}>
          <div class={styles.actions}>
            <Show when={view() === 'active'}>
              <button type="button" class="outline" aria-pressed={muted() ? 'true' : 'false'} onClick={mute}>
                {muted() ? 'ミュートを解除' : 'ミュート'}
              </button>
              <Show when={mode() === 'pipeline'}>
                <button type="button" class="primary" disabled={!canSend() || interrupting()} onClick={() => run?.transport?.send?.()}>録音を送る</button>
              </Show>
              <button type="button" disabled={interrupting()} onClick={() => void interrupt()}>
                {canSend() ? '録り直す' : '応答を中断'}
              </button>
            </Show>
            <button type="button" class={styles.end} onClick={() => { if (run) void finish(run); }}>
              {view() === 'starting' ? '接続をキャンセル' : '通話を終了'}
            </button>
          </div>
          <Show when={user()}><p class={styles.caption}>自分　{user()}</p></Show>
          <Show when={answer()}><p class={styles.caption}>{host.session()?.character_name}　{answer()}</p></Show>
        </Show>
      </section>
    </Show>,
  };
}
