import { createEffect, createMemo, createSignal, onSettled, untrack } from 'solid-js';
import { api, ApiError, json, wsUrl, type ScreenProps } from '../../platform';
import { action, createLiveRefresh, operationKey, createQuery } from './async';
import { awaitingDesk, mergeMessages, residentMessage, segment, type ResidentMessage, type Schema } from './domain';
import { createSessionRequests } from './SessionRequests';
import { nonempty, record } from './protocol';
import type { Action } from '../chat/Commands';
import { fileKey } from './DeskFiles';
import { draftFilesError, upload, type Attachment } from '../chat/conversation';
import { reactionBuffer, reactionEvent, withReactions, type ReactionUpdate } from '../chat/reactionUpdates';

export class Sequence {
  epoch?: string;
  position = 0;

  url(id: string) {
    const url = new URL(wsUrl('/ws'));
    url.searchParams.set('session_id', id);
    if (this.epoch) {
      url.searchParams.set('resume_epoch', this.epoch);
      url.searchParams.set('resume_seq', String(this.position));
    }
    return url.href;
  }

  /** Only complete JSON events advance the replay cursor. Gaps invalidate the view. */
  accept(raw: Record<string, unknown>) {
    const epoch = raw.stream_epoch;
    const pos = raw.session_seq;
    if (!nonempty(epoch) || typeof pos !== 'number' || !Number.isSafeInteger(pos) || pos < 0) return 'event';
    if (raw.type === 'stream_resume') {
      if (raw.status === 'reset' || raw.status === 'fresh' || !this.epoch || this.epoch !== epoch) {
        this.epoch = epoch;
        this.position = pos;
        return 'refresh';
      }
      return 'duplicate';
    }
    if (epoch === this.epoch && pos <= this.position) return 'duplicate';
    const gap = epoch !== this.epoch || pos !== this.position + 1;
    this.epoch = epoch;
    this.position = pos;
    return gap ? 'gap' : 'event';
  }
}

type Thread = Schema['AoidotsThreadOut'];
type ReplyMode = 'desk' | 'dola-basic-chat';
const DOLA_BASIC_PATH = '/api/aoidots/dola-basic-chat';

// 引き出し・全画面・案件からの相談で、同じ本人の書きかけと送り直しの番号を使う。
function createDraft() {
  const [draft, setDraft] = createSignal('');
  const [files, setFiles] = createSignal<File[]>([]);
  const [task, setTask] = createSignal<{ id: string; title: string }>();
  const [selectedCommand, setSelectedCommand] = createSignal<Action>();
  const [projectContext, setProjectContext] = createSignal(false);
  const [research, setResearch] = createSignal(false);
  return {
    draft, setDraft, files, setFiles, task, setTask, selectedCommand, setSelectedCommand,
    projectContext, setProjectContext, research, setResearch,
    saved: new WeakMap<File, Attachment>(),
    key: operationKey(),
  };
}
const drafts = new WeakMap<NonNullable<ScreenProps['work']>, ReturnType<typeof createDraft>>();

export function createResident(props: ScreenProps) {
  const [blocked, setBlocked] = createSignal(false);
  const [threadId, setThreadId] = createSignal('');
  const dolaRoute = createQuery<{ id: string; candidate: boolean }>(
    () => !blocked() && props.online && threadId() ? DOLA_BASIC_PATH : undefined,
    (url, signal) => api<{ id: string; candidate: boolean }>(url, { signal }), false);
  const dolaBasic = createMemo(() => dolaRoute.data()?.id === 'dola-basic-chat' && dolaRoute.data()?.candidate === true);
  const [messages, setMessages] = createSignal<ResidentMessage[]>([]);
  const [loading, setLoading] = createSignal(true);
  const [loadError, setLoadError] = createSignal('');
  const [streams, setStreams] = createSignal<Array<[string, string]>>([]);
  const [connected, setConnected] = createSignal(false);
  const work = untrack(() => props.work);
  const input = (work && drafts.get(work)) ?? createDraft();
  if (work) drafts.set(work, input);
  const { draft, setDraft, files, setFiles, saved, key } = input;
  // いましていること。空なら考えている。
  const [doing, setDoing] = createSignal('');
  const outgoing = action();
  const stopping = action();
  const incomplete = createMemo(() => awaitingDesk(messages()));
  let records: ResidentMessage[] = [];
  let reading: ReturnType<typeof reactionBuffer> | undefined;
  function reactions(update: ReactionUpdate) {
    if (disposed || update.session_id !== threadId()) return;
    reading?.remember(update);
    records = withReactions(records, update);
    setMessages(records);
  }
  const deltas = new Map<string, string>();
  let pending: { id: string; text: string; draftText: string | null; mode: ReplyMode; files: File[] } | undefined;
  let read: AbortController | undefined;
  let socket: WebSocket | undefined;
  let disposed = false;
  let epoch = 0;
  let suspended = '';
  let attempted = false;
  const approvals = createSessionRequests(threadId, payload => {
    if (!socket || socket.readyState !== WebSocket.OPEN) return false;
    socket.send(JSON.stringify(payload));
    return true;
  });

  onSettled(() => {
    const written = () => !!draft().trim() || files().length > 0;
    const remove = props.registerGuard(() => !outgoing.busy() &&
      (!!work || !written() || window.confirm('送っていない文章を破棄して移動しますか？')));
    const before = (e: BeforeUnloadEvent) => { if (written() || outgoing.busy()) e.preventDefault(); };
    window.addEventListener('beforeunload', before);
    return () => { remove(); window.removeEventListener('beforeunload', before); };
  });

  function adopt(list: ResidentMessage[]) {
    records = list;
    setMessages(records);
    for (const m of list) deltas.delete(m.id);
    if (pending && records.some(m => m.role === 'user' && m.client_message_id === pending?.id)) {
      if (pending.draftText !== null && draft() === pending.draftText) setDraft('');
      const sent = pending.files;
      if (sent.length) setFiles(list => list.filter(file => !sent.includes(file)));
      pending = undefined;
      key.clear();
      outgoing.clear();
    }
    setStreams([...deltas]);
  }

  // A policy close cannot be healed by reconnecting with a different session.
  function suspend(id: string) {
    suspended = id;
    setBlocked(true);
    setThreadId('');
    setConnected(false);
    deltas.clear();
    adopt([]);
    approvals.reset();
  }

  async function reload() {
    if (disposed) return;
    read?.abort();
    const ctrl = read = new AbortController();
    const buffer = reading = reactionBuffer();
    const previous = suspended || threadId();
    const generation = epoch;
    setLoading(true);
    setLoadError('');
    try {
      const value = await api<Thread>('/api/aoidots/thread' + (previous ? '?session_id=' + segment(previous) : ''),
        { signal: ctrl.signal });
      if (disposed || ctrl.signal.aborted || generation !== epoch) return;
      if (!nonempty(value?.session_id) || (previous && previous !== value.session_id) ||
          !Array.isArray(value.messages) || !value.messages.every(residentMessage)) {
        throw new ApiError(502, 'AoiDotsとの会話を読み取れませんでした。');
      }
      suspended = '';
      setBlocked(false);
      setThreadId(value.session_id);
      setDoing(value.doing ?? '');
      adopt(buffer.merge(value.messages));
    } catch (err) {
      if (disposed || ctrl.signal.aborted || generation !== epoch) return;
      if (err instanceof ApiError && [401, 403, 404].includes(err.status)) {
        suspend(previous);
      }
      setLoadError('AoiDotsとの会話を取得できません。');
    } finally {
      if (reading === buffer) reading = undefined;
      if (!disposed && !ctrl.signal.aborted && generation === epoch) setLoading(false);
    }
  }

  function received(m: ResidentMessage, target: string) {
    if (threadId() !== target || !residentMessage(m)) return;
    read?.abort();
    setLoading(false);
    setLoadError('');
    adopt(mergeMessages(records, [m]));
  }

  function resync() {
    if (!loading()) void reload();
    if (!dolaRoute.busy()) void dolaRoute.reload();
  }

  function attach(list: readonly File[]) {
    const known = new Set(files().map(fileKey));
    const next = [...files(), ...list.filter(file => !known.has(fileKey(file)))];
    const error = draftFilesError(next);
    if (error) outgoing.setError(error);
    else { outgoing.clear(); setFiles(next); }
  }

  const [uploadPercent, setUploadPercent] = createSignal<number>();
  /** 保存済みのファイルは、送り直しても二度保存しない。 */
  async function store(list: readonly File[], signal = new AbortController().signal) {
    const found = [];
    try {
      for (const file of list) {
        const kept = saved.get(file) ?? await upload(file, undefined, signal, setUploadPercent);
        saved.set(file, kept);
        found.push({ name: kept.name, path: kept.path!, size: kept.size ?? null, mime_type: kept.mime_type ?? null });
      }
    } finally {
      setUploadPercent(undefined);
    }
    return found;
  }

  /** given は、入力欄とは別に渡す文。書きかけの文は残す。 */
  function send(mode: ReplyMode = 'desk', given?: string, clearDraft = false) {
    const text = given ?? draft();
    const session = threadId();
    const attached = given === undefined || clearDraft ? files() : [];
    if (!text.trim() && !attached.length || !session || !props.online || outgoing.busy()) return;
    if (mode === 'dola-basic-chat' && (!dolaBasic() || text.length > 2000 || attached.length)) return;
    if (pending?.text === text && pending.mode !== mode) {
      outgoing.setError('同じ入力の送信結果を確認できていません。会話を更新するか同じ送信先で再試行してください。');
      return;
    }
    const requestId = key.claim([session, text, mode, ...attached.map(fileKey)]);
    const id = mode === 'dola-basic-chat' ? 'dola-basic:' + requestId : requestId;
    pending = { id, text, draftText: given === undefined || clearDraft ? draft() : null, mode, files: attached };
    function accept(result: Schema['AoidotsPostOut']) {
      received(result.user_message, session);
      if (result.reply_message) received(result.reply_message, session);
    }
    void outgoing.run(async () => {
      const body: Schema['AoidotsPostIn'] = { session_id: session, content: text, client_message_id: id,
        ...(attached.length ? { attachments: await store(attached) } : {}) };
      const path = mode === 'dola-basic-chat' ? DOLA_BASIC_PATH : '/api/aoidots/messages';
      const result = await api<Schema['AoidotsPostOut']>(path, json('POST', body));
      if (!result?.accepted || result.session_id !== session || !residentMessage(result.user_message) ||
          result.user_message.client_message_id !== id || result.user_message.role !== 'user') {
        throw new ApiError(502, '送信結果を確認できません。再取得してください。');
      }
      return result;
    }, accept);
  }

  function newThread() {
    if (!props.online || outgoing.busy()) return;
    const generation = epoch;
    function reset(id: string) {
      if (generation !== epoch || blocked()) return;
      epoch++;
      read?.abort();
      deltas.clear();
      approvals.reset();
      pending = undefined;
      key.clear();
      setThreadId(id);
      setDraft('');
      setFiles([]);
      setDoing('');
      setLoadError('');
      setLoading(false);
      adopt([]);
    }
    void outgoing.run(async () => {
      const result = await api<Schema['AoidotsResetOut']>('/api/aoidots/reset', { method: 'POST' });
      if (!nonempty(result?.session_id)) throw new ApiError(502, '新しい会話を確認できません。');
      return result.session_id;
    }, reset);
  }

  const connection = createMemo(() => props.online ? threadId() : '');
  createEffect(connection, id => {
    if (!id || typeof WebSocket === 'undefined') return;
    const cursor = new Sequence();
    let closed = false;
    let failures = 0;
    let reconnect: number | undefined;
    function schedule() {
      if (closed || document.visibilityState === 'hidden') return;
      clearTimeout(reconnect);
      reconnect = window.setTimeout(open, Math.min(1000 * 2 ** failures++, 20_000));
    }
    function open() {
      if (closed || socket || document.visibilityState === 'hidden') return;
      clearTimeout(reconnect);
      try {
        socket = new WebSocket(cursor.url(id));
        window.dispatchEvent(new CustomEvent('aoitalk-session-socket', {detail:socket}));
      } catch {
        schedule();
        return;
      }
      const ws = socket;
      ws.onopen = () => {
        if (closed || ws !== socket) return;
        setConnected(true);
        failures = 0;
      };
      ws.onmessage = e => {
        if (closed || ws !== socket || threadId() !== id || typeof e.data !== 'string') return;
        let raw: unknown;
        try { raw = JSON.parse(e.data); } catch { return; }
        if (!record(raw) || (raw.session_id != null && raw.session_id !== id)) return;
        attempted = false;
        const progress = cursor.accept(raw);
        if (progress === 'duplicate') return;
        if (progress === 'refresh' || progress === 'gap') {
          deltas.clear();
          setStreams([]);
          resync();
          if (progress === 'refresh') return;
        }
        if (raw.type === 'message_reactions') {
          if (reactionEvent(raw.data, id)) reactions(raw.data);
          return;
        }
        if (approvals.receive(raw)) return;
        if (raw.session_id !== id) return;
        if (raw.type === 'aoidots.message' && residentMessage(raw.message)) received(raw.message, id);
        if (raw.type === 'aoidots.doing' && typeof raw.doing === 'string') setDoing(raw.doing);
        if (raw.type === 'aoidots.stream' && nonempty(raw.message_id) && typeof raw.delta === 'string' && raw.delta &&
            !records.some(row => row.id === raw.message_id)) {
          deltas.set(raw.message_id, (deltas.get(raw.message_id) ?? '') + raw.delta);
          setStreams([...deltas]);
        }
      };
      ws.onclose = e => {
        if (closed || ws !== socket) return;
        socket = undefined;
        setConnected(false);
        approvals.reset();
        if ([1008, 4401, 4403].includes(e.code)) {
          epoch++;
          read?.abort();
          suspend(id);
          if (!attempted) {
            attempted = true;
            void reload();
          } else {
            setLoading(false);
            setLoadError('接続権限を確認できません。ログイン状態を確認してください。');
          }
          return;
        }
        schedule();
      };
    }
    const visible = () => {
      if (document.visibilityState === 'visible') {
        if (!socket) open();
        resync();
      }
    };
    open();
    document.addEventListener('visibilitychange', visible);
    return () => {
      closed = true;
      document.removeEventListener('visibilitychange', visible);
      clearTimeout(reconnect);
      socket?.close();
      socket = undefined;
      setConnected(false);
      approvals.reset();
    };
  });

  const needsPoll = createMemo(() => !blocked() && props.online && (!connected() || !!incomplete()));
  function poll() {
    if (!loading()) void reload();
  }
  createLiveRefresh(needsPoll, poll, 20_000);
  onSettled(() => {
    void reload();
    return () => {
      disposed = true;
      read?.abort();
    };
  });
  function updateWorkRule(updated: { proposal_id: string }) {
    adopt(records.map(entry => {
      if (!entry.cards?.length) return entry;
      let changed = false;
      const nextCards = entry.cards.map(card => {
        const raw = card as Record<string, unknown>;
        if (raw.type === 'work_rule' && raw.id === updated.proposal_id) {
          changed = true;
          return { ...card, work_rule: updated };
        }
        return card;
      });
      return changed ? { ...entry, cards: nextCards } : entry;
    }));
  }

  function stop() {
    const sid = threadId();
    if (!sid || !props.online || stopping.busy()) return;
    const generation = epoch;
    function stopped() {
      if (generation !== epoch) return;
      deltas.clear();
      setStreams([]);
      void reload();
    }
    void stopping.run(() => api('/api/aoidots/stop', json('POST', { session_id: sid })), stopped);
  }

  return {
    blocked, threadId, messages, streams, connected, input, draft, setDraft, files, setFiles, attach, store, uploadPercent, doing, approvals,
    outgoing, stopping, stop, loading, loadError, send, newThread, incomplete, resync, dolaBasic, updateWorkRule, reactions,
  };
}

export type Desk = ReturnType<typeof createResident>;
