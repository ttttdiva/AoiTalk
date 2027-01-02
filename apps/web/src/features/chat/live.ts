import { api, ApiError, message, wsUrl } from '../../platform';
import { showFeedback } from '../../shell/copyFeedback';
import { validPerson, type Person } from './person';
import { reactionBuffer, reactionEvent, withReactions, type ReactionUpdate } from './reactionUpdates';
import { applyStep, stepsFrom, type Phase, type Step, type StepRecord } from './steps';
import { mergeTranscript, path, segment, type ChatMessage, type Receipt, type Transcript } from './conversation';

interface Snapshot {
  agent_run_id: string;
  response_content: string;
  stream_epoch: string;
  session_seq: number;
}

interface Status {
  session_id: string;
  running: boolean;
  status: string;
  message?: string | null;
  active_tool?: string | null;
  agent_run_id?: string | null;
  stream_snapshot?: Record<string, Snapshot>;
  started_at?: string | null;
  phase?: string | null;
  steps?: StepRecord[];
}

export interface Generation {
  running: boolean;
  status: string;
  run: string;
  content: string;
  /** The server's own sentence: why it stopped, or what it is doing beside the tools. */
  detail: string;
  messageId: string;
  /** The tools used so far, oldest first. */
  steps: readonly Step[];
  phase: Phase;
  /** When this answer began, in epoch milliseconds. */
  started: number;
}

export interface SceneImageNotice {
  status: 'pending' | 'failed';
  detail?: string;
}

export interface SceneImageNotices {
  byMessage: ReadonlyMap<string, SceneImageNotice>;
  byRun: ReadonlyMap<string, SceneImageNotice>;
}

export const emptySceneImageNotices = (): SceneImageNotices => ({
  byMessage: new Map(),
  byRun: new Map(),
});

export const idle = (): Generation => ({
  running: false, status: 'idle', run: '', content: '', detail: '', messageId: '', steps: [], phase: 'thinking', started: 0,
});

export type Link = 'connecting' | 'open' | 'recovering' | 'offline' | 'closed';

interface FeedEvents {
  link: (state: Link) => void;
  history: (rows: ChatMessage[]) => void;
  reactions?: (update: ReactionUpdate) => void;
  person?: (person: Person) => void;
  progress: (state: Generation) => void;
  sceneImages?: (notices: SceneImageNotices) => void;
  error: (text: string) => void;
  onTitle: (title: string) => void;
  onRequest: (payload: Record<string, unknown>) => void;
  clearRequests: () => void;
  updatesHistory: (event: string) => boolean;
}

const terminal = new Set(['completed', 'cancelled', 'failed', 'error']);
const changes = new Set(['new_message', 'conversation_persisted', 'steering_update']);
const string = (v: unknown) => typeof v === 'string' ? v : '';
const phases = new Set<string>(['queued', 'loading_model', 'reading', 'thinking', 'writing']);
const phaseOf = (value: unknown, fallback: Phase) => phases.has(string(value)) ? value as Phase : fallback;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const GENERATED_IMAGE_TAG_RE = /^\[GENERATED_IMAGE:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\]$/i;

function resolveGeneratedImageTag(event: Record<string, unknown>): string {
  const mediaId = string(event.media_id).trim();
  if (mediaId && UUID_RE.test(mediaId)) return `[GENERATED_IMAGE:${mediaId.toLowerCase()}]`;
  const rawTag = string(event.tag || event.content).trim();
  const match = rawTag.match(GENERATED_IMAGE_TAG_RE);
  return match ? `[GENERATED_IMAGE:${match[1]!.toLowerCase()}]` : '';
}

const hasTag = (content: string, tag: string) => content.toLowerCase().includes(tag.toLowerCase());
const IMAGE_KEYS = 64;

function appendGeneratedImageTag(content: string, tag: string): string {
  if (!tag || hasTag(content, tag)) return content;
  return content ? `${content}\n\n${tag}` : tag;
}

function appendGeneratedImageTags(content: string, tags: readonly string[] | undefined): string {
  return (tags ?? []).reduce(appendGeneratedImageTag, content);
}

/** Streamed text keeps arriving after an early image; keep the images last, each on its own line. */
function placeGeneratedImageTags(content: string, tags: readonly string[]): string {
  // Remove the separator this module added with the tag, so the streamed text is unchanged.
  const body = tags.reduce((text, tag) =>
    text.replace(new RegExp('(?:\\n\\n)?' + tag.replace(/[[\]]/gu, '\\$&'), 'giu'), ''), content);
  return appendGeneratedImageTags(body, tags);
}

/** HTTP owns writes. WS delivers ordered events; a reset or lost sequence asks
 * for a canonical snapshot, never a second dispatch. All mutable transport
 * state is scoped to a single mounted thread. */
export function createFeed(id: string, events: FeedEvents) {
  const controller = new AbortController();
  const signal = controller.signal;
  const root = path(id);
  let socket: WebSocket | undefined;
  let retry: number | undefined;
  let reconcile: number | undefined;
  let attempts = 0;
  let cursor: { epoch: string; seq: number } | undefined;
  let since: string | undefined;
  let history: ChatMessage[] = [];
  // A fetch started before a visibility change may contain a now-deleted row.
  // Reject that snapshot and reconcile through a new canonical full read.
  let visibilityRevision = 0;
  const deleting = new Set<string>();
  function publishHistory() {
    if (!signal.aborted) events.history(history.filter(row => !deleting.has(row.id)));
  }
  async function restorePost(messageId: string) {
    const atStart = visibilityRevision;
    try {
      const result = await api<{ success: boolean; message: ChatMessage }>(
        `${root}/messages/${segment(messageId)}/restore`, { method: 'POST' });
      if (!result.success) throw new Error('元に戻せませんでした。');
      if (!signal.aborted) {
        if (atStart === visibilityRevision) history = withImages(mergeTranscript(id, history, [result.message]));
        visibilityRevision += 1;
        publishHistory();
        void refresh(true);
      }
    } catch (reason) {
      showFeedback(message(reason), { alert: true });
      if (!signal.aborted) void refresh(true);
    }
  }
  async function remove(row: ChatMessage) {
    if (signal.aborted || row.session_id !== id || row.can_delete !== true || deleting.has(row.id)) return;
    deleting.add(row.id);
    visibilityRevision += 1;
    publishHistory();
    try {
      const result = await api<{ success: boolean; messages: ChatMessage[] }>(
        `${root}/messages/${segment(row.id)}`, { method: 'DELETE' });
      if (!result.success) throw new Error('削除できませんでした。');
      if (!signal.aborted) history = history.filter(item => item.id !== row.id);
      showFeedback('削除しました', { actions: [{ label: '元に戻す', run: () => { void restorePost(row.id); } }] });
    } catch (reason) {
      showFeedback(message(reason), { alert: true });
    } finally {
      deleting.delete(row.id);
      visibilityRevision += 1;
      if (!signal.aborted) {
        publishHistory();
        void refresh(true);
      }
    }
  }
  let reading: ReturnType<typeof reactionBuffer> | undefined;
  function reactions(update: ReactionUpdate) {
    if (signal.aborted || update.session_id !== id) return;
    reading?.remember(update);
    history = withReactions(history, update);
    events.reactions?.(update);
  }
  let current = idle();
  // A lost event resets what is shown; what this answer already did is still true.
  let worked: Pick<Generation, 'run' | 'steps' | 'started'> = { run: '', steps: [], started: 0 };
  let revision = 0;
  let fetching = false;
  let pending: 'delta' | 'full' | undefined;
  let online = false;
  let ready = false;
  let snapshotFloor = -1;
  let pendingReceipt = false;
  const settled = new Set<string>();
  // generated_image can precede the saved reply, so a canonical read may not
  // contain the tag yet. Keep announced tags until the canonical row has them.
  const messageImages = new Map<string, string[]>();
  const runImages = new Map<string, string[]>();
  const messageImageNotices = new Map<string, SceneImageNotice>();
  const runImageNotices = new Map<string, SceneImageNotice>();

  function publishSceneImages() {
    events.sceneImages?.({
      byMessage: new Map(messageImageNotices),
      byRun: new Map(runImageNotices),
    });
  }

  function rememberNotice(store: Map<string, SceneImageNotice>, key: string, notice: SceneImageNotice) {
    if (!key) return;
    store.delete(key);
    store.set(key, notice);
    while (store.size > IMAGE_KEYS) store.delete(store.keys().next().value!);
  }

  function clearNotice(messageId: string, run: string) {
    let changed = false;
    if (messageId && messageImageNotices.delete(messageId)) changed = true;
    if (run && runImageNotices.delete(run)) changed = true;
    return changed;
  }

  function remember(store: Map<string, string[]>, key: string, tag: string) {
    if (!key) return;
    const tags = store.get(key) ?? [];
    store.delete(key);
    store.set(key, tags.includes(tag) ? tags : [...tags, tag]);
    while (store.size > IMAGE_KEYS) store.delete(store.keys().next().value!);
  }

  function imagesFor(row: ChatMessage) {
    const run = row.role === 'assistant' ? string(row.metadata?.agent_run_id) : '';
    return { run, tags: [...messageImages.get(row.id) ?? [], ...run && runImages.get(run) || []] };
  }

  /** Forget announced tags only once a row read from the server carries them. */
  function settleImages(canonical: readonly ChatMessage[]) {
    let noticesChanged = false;
    for (const row of canonical) {
      const { run, tags } = imagesFor(row);
      if (tags.length && tags.every(tag => hasTag(row.content, tag))) {
        messageImages.delete(row.id);
        if (run) runImages.delete(run);
        if (clearNotice(row.id, run)) noticesChanged = true;
      } else if (/\[GENERATED_IMAGE:[0-9a-f-]{36}\]/i.test(row.content)) {
        if (clearNotice(row.id, run)) noticesChanged = true;
      }
    }
    if (noticesChanged) publishSceneImages();
  }

  function withImages(rows: ChatMessage[]) {
    let changed = false;
    const next = rows.map(row => {
      const content = appendGeneratedImageTags(row.content, imagesFor(row).tags);
      if (content === row.content) return row;
      changed = true;
      return { ...row, content };
    });
    return changed ? next : rows;
  }

  function scheduleCheck() {
    clearTimeout(reconcile);
    if (!online || signal.aborted || !current.running) return;
    // Missing WS events must not leave the composer stuck after a failed stream.
    reconcile = window.setTimeout(() => void refresh(), ready ? 15_000 : 3000);
  }

  function report(generation: Generation) {
    if (generation.running && !generation.started) {
      const known = !!generation.run && worked.run === generation.run;
      generation = { ...generation, started: known ? worked.started : Date.now(), steps: known ? worked.steps : generation.steps };
    }
    if (generation.run && generation.started) worked = generation;
    const tags = generation.content || generation.running ? [
      ...generation.run && runImages.get(generation.run) || [],
      ...generation.messageId && messageImages.get(generation.messageId) || [],
    ] : [];
    current = tags.length ? { ...generation, content: placeGeneratedImageTags(generation.content, tags) } : generation;
    generation = current;
    if (!current.running && current.run && terminal.has(current.status)) {
      settled.add(current.run);
    }
    events.progress(generation);
    scheduleCheck();
  }

  function reconcileStatus(status: Status, unmodified: boolean) {
    if (status.session_id !== id || !unmodified) return;
    const run = status.agent_run_id ?? '';
    if (run && settled.has(run) && status.running) return;
    if (pendingReceipt) {
      pendingReceipt = false;
      if (current.run && current.running && run !== current.run && !status.running &&
          !history.some(row => row.role === 'assistant' && row.metadata?.agent_run_id === current.run)) return;
    }
    const snapshot = run ? status.stream_snapshot?.[run] : undefined;
    const validSnapshot = snapshot?.agent_run_id === run && snapshot.stream_epoch === cursor?.epoch;
    const active = run === current.run;
    const partial = active ? current.content : '';
    if (validSnapshot && snapshot && snapshot.session_seq >= (cursor?.seq ?? 0)) {
      snapshotFloor = snapshot.session_seq;
    }
    const persisted = history.some(row => row.role === 'assistant' &&
      ((run && row.metadata?.agent_run_id === run) || (current.messageId && row.id === current.messageId)));
    const content = validSnapshot && snapshot && snapshot.session_seq >= (cursor?.seq ?? 0)
      ? snapshot.response_content : partial;
    report({
      run, status: status.status, running: status.running,
      detail: status.active_tool ? '' : status.message || '',
      content: persisted && !status.running ? '' : content,
      messageId: active ? current.messageId : '',
      steps: status.steps ? stepsFrom(status.steps, Date.now()) : active ? current.steps : worked.run === run ? worked.steps : [],
      phase: phaseOf(status.phase, active ? current.phase : status.status === 'queued' ? 'queued' : 'thinking'),
      started: Date.parse(status.started_at ?? '') || (active ? current.started : worked.run === run ? worked.started : 0),
    });
  }

  async function refresh(full = false) {
    if (!online || signal.aborted) return;
    if (fetching) {
      if (pending !== 'full') pending = full ? 'full' : 'delta';
      return;
    }
    fetching = true;
    reading = reactionBuffer();
    const atStart = revision;
    const visibilityAtStart = visibilityRevision;
    const delta = !full && since;
    const params = delta ? `?since=${encodeURIComponent(delta)}` : '';
    try {
      const [rows, status] = await Promise.allSettled([
        api<Transcript>(`${root}/messages${params}`, { signal }),
        api<Status>(`${root}/generation/status`, { signal }),
      ]);
      if (signal.aborted || !online) return;
      for (const result of [rows, status]) {
        if (result.status === 'rejected' && result.reason instanceof ApiError &&
          [401, 403, 404].includes(result.reason.status)) {
          clearPrivateData();
          events.error(message(result.reason));
          return;
        }
      }
      if (rows.status === 'fulfilled' && visibilityAtStart === visibilityRevision) {
        const data = rows.value;
        settleImages(data.messages);
        history = reading.merge(withImages(mergeTranscript(id, delta ? history : [], data.messages)));
        since = data.server_time;
        publishHistory();
      }
      if (rows.status === 'fulfilled' && visibilityAtStart !== visibilityRevision) pending = 'full';
      if (status.status === 'fulfilled') reconcileStatus(status.value, atStart === revision);
      events.error(rows.status === 'rejected' ? message(rows.reason)
        : status.status === 'rejected' ? message(status.reason) : '');
    } catch (error) {
      if (!signal.aborted) events.error(message(error));
    } finally {
      fetching = false;
      reading = undefined;
      scheduleCheck();
      const next = pending;
      pending = undefined;
      if (next) void refresh(next === 'full');
    }
  }

  function clearPrivateData() {
    online = false;
    clearTimeout(retry);
    clearTimeout(reconcile);
    detach();
    since = undefined;
    cursor = undefined;
    history = [];
    deleting.clear();
    visibilityRevision += 1;
    messageImages.clear();
    runImages.clear();
    messageImageNotices.clear();
    runImageNotices.clear();
    publishSceneImages();
    events.history([]);
    report(idle());
    events.link('closed');
  }

  function receive(raw: Record<string, unknown>) {
    const nested = raw.data && typeof raw.data === 'object' ? raw.data as Record<string, unknown> : {};
    if (raw.type === 'chat.person' && validPerson(nested)) { events.person?.(nested); return; }
    if ((raw.session_id || nested.session_id) !== id || (nested.session_id && nested.session_id !== id)) return;
    const type = string(raw.type);
    const epoch = string(raw.stream_epoch);
    const seq = raw.session_seq;
    if (type === 'stream_resume') {
      if (!epoch || typeof seq !== 'number' || !Number.isSafeInteger(seq) || seq < 0) return;
      // The replay header contains the FINAL sequence. Advance during replay, not here.
      const replay = raw.status === 'replayed' && cursor?.epoch === epoch && cursor.seq <= seq
        && raw.replayed === seq - cursor.seq;
      if (!replay) {
        cursor = { epoch, seq };
        snapshotFloor = -1;
        if (raw.status === 'reset') report(idle());
      }
      ready = true;
      events.link('open');
      if (raw.status === 'reset' || !replay && since) void refresh(raw.status === 'reset');
      return;
    }
    if (epoch && typeof seq === 'number' && Number.isSafeInteger(seq)) {
      if (cursor?.epoch === epoch && seq <= cursor.seq) return;
      const gap = cursor && (epoch !== cursor.epoch || seq !== cursor.seq + 1);
      cursor = { epoch, seq };
      if (gap) {
        snapshotFloor = -1;
        revision += 1;
        report(idle());
        events.clearRequests();
        void refresh(true);
        return;
      }
    }
    const event = { ...nested, ...raw };
    if (type === 'message_deleted' || type === 'message_restored') {
      const messageId = string(nested.message_id || nested.id);
      if (!messageId) return;
      visibilityRevision += 1;
      if (type === 'message_deleted') {
        history = history.filter(row => row.id !== messageId);
        publishHistory();
      }
      // Permissions on restored rows are viewer-specific: fetch, don't trust the actor's WS row.
      void refresh(true);
      return;
    }
    if (type === 'message_reactions') {
      if (reactionEvent(nested, id)) reactions(nested);
      return;
    }
    const run = string(event.agent_run_id);
    if (type === 'conversation_title_updated') {
      if (string(event.title)) events.onTitle(string(event.title));
      return;
    }
    if (type === 'generated_image') {
      const messageId = string(event.message_id);
      const imageStatus = string(event.status).trim().toLowerCase();
      if (imageStatus === 'pending') {
        const notice: SceneImageNotice = { status: 'pending' };
        rememberNotice(messageImageNotices, messageId, notice);
        rememberNotice(runImageNotices, run, notice);
        publishSceneImages();
        return;
      }
      if (imageStatus === 'failed') {
        const detail = string(event.error || event.message).trim();
        const notice: SceneImageNotice = detail ? { status: 'failed', detail } : { status: 'failed' };
        rememberNotice(messageImageNotices, messageId, notice);
        rememberNotice(runImageNotices, run, notice);
        publishSceneImages();
        return;
      }
      if (imageStatus === 'skipped') {
        if (clearNotice(messageId, run)) publishSceneImages();
        return;
      }
      const tag = resolveGeneratedImageTag(event);
      if (tag) {
        if (clearNotice(messageId, run)) publishSceneImages();
        remember(messageImages, messageId, tag);
        remember(runImages, run, tag);
        const next = withImages(history);
        if (next !== history) {
          history = next;
          publishHistory();
        }
        if ((run && current.run === run) || (messageId && current.messageId === messageId)) {
          const before = current.content;
          report(current);
          if (current.content !== before) revision += 1;
        }
      }
      void refresh();
      return;
    }
    if (changes.has(type) || events.updatesHistory(type)) {
      void refresh();
      return;
    }
    if (type.endsWith('_request') || type.endsWith('_closed') || type === 'aoidots.permission_resolved') {
      events.onRequest(raw);
      return;
    }
    const state = string(event.state || event.status);
    const starts = type === 'stream_start' || (!current.running && type === 'ai_state' && ['queued', 'running'].includes(state));
    if (run && settled.has(run)) {
      if (type === 'stream_end' || type === 'response') void refresh();
      return;
    }
    if (!starts && run && current.run && run !== current.run) {
      if (terminal.has(state) || type === 'stream_end') void refresh();
      return;
    }
    const same = !run || current.run === run;
    const base = { ...(same ? current : idle()), run: run || current.run };
    const detail = string(event.message || event.error || event.tool);
    if (type === 'stream_token' || type === 'stream_start') {
      if (typeof seq === 'number' && seq <= snapshotFloor) return;
      revision += 1;
      const token = type === 'stream_token' ? string(event.content) : '';
      report({ ...base, running: true, status: 'running', content: base.content + token, detail: '',
        phase: base.content + token ? 'writing' : 'thinking' });
      return;
    }
    const end = type === 'stream_end' || type === 'response' || type === 'error' ||
      (type === 'stream_cancelled' && !['cancellation_pending', 'cancellation_failed'].includes(state)) ||
      (['ai_state', 'status_update'].includes(type) && terminal.has(state));
    if (end) {
      revision += 1;
      const status = terminal.has(state) ? state : type === 'stream_cancelled' ? 'cancelled'
        : type === 'error' ? 'failed' : 'completed';
      report({ ...base, running: false, status, content: string(event.content) || base.content,
        messageId: string(event.message_id) || base.messageId, detail });
      void refresh();
      return;
    }
    if (['tool_start', 'tool_end', 'status_update', 'ai_state', 'reasoning_progress', 'stream_cancelled'].includes(type)) {
      revision += 1;
      report({ ...base, running: true, status: state || 'running',
        detail: type === 'status_update' || type === 'ai_state' ? string(event.message) : '',
        steps: type.startsWith('tool_') ? applyStep(base.steps, event, Date.now()) : base.steps,
        phase: state === 'queued' ? 'queued' : type === 'ai_state' && base.phase !== 'queued' ? base.phase : 'thinking' });
      return;
    }
    if (type === 'generation_phase') {
      revision += 1;
      report({ ...base, running: true, status: base.status === 'idle' ? 'running' : base.status, detail: '', phase: phaseOf(event.phase, base.phase) });
    }
  }

  function detach() {
    const old = socket;
    socket = undefined;
    old?.close();
    ready = false;
    events.clearRequests();
  }

  function reconnect() {
    if (!online || signal.aborted) return;
    events.link('recovering');
    scheduleCheck();
    clearTimeout(retry);
    retry = window.setTimeout(connect, Math.min(1000 * 2 ** attempts++, 20_000));
  }

  function connect() {
    if (!online || signal.aborted || socket) return;
    const query = new URLSearchParams({ session_id: id });
    if (cursor) {
      query.set('resume_epoch', cursor.epoch);
      query.set('resume_seq', String(cursor.seq));
    }
    let ws: WebSocket;
    try {
      ws = new WebSocket(wsUrl(`/ws?${query}`));
      window.dispatchEvent(new CustomEvent('aoitalk-session-socket', {detail:ws}));
    } catch {
      reconnect();
      return;
    }
    socket = ws;
    ws.onopen = () => {
      if (socket !== ws) return;
      attempts = 0;
      events.link('open');
    };
    ws.onmessage = ({ data }) => {
      if (socket !== ws || typeof data !== 'string') return;
      let raw: unknown;
      try { raw = JSON.parse(data); } catch { return; }
      if (raw && typeof raw === 'object') receive(raw as Record<string, unknown>);
    };
    ws.onclose = event => {
      if (socket !== ws) return;
      socket = undefined;
      ready = false;
      events.clearRequests();
      if ([1008, 4401, 4403].includes(event.code)) {
        clearPrivateData();
        events.error('この会話に接続できません。アクセス権を確認してください。');
      } else reconnect();
    };
  }

  return {
    refresh,
    reactions,
    remove,
    accepted(receipt: Receipt) {
      revision += 1;
      const run = receipt.agent_run_id || '';
      if (receipt.queued && !settled.has(run) && (!current.running || current.run !== run)) {
        pendingReceipt = true;
        report({ ...idle(), status: 'queued', run, running: true, phase: 'queued' });
      }
      void refresh();
    },
    setOnline(next: boolean) {
      if (online === next || signal.aborted) return;
      online = next;
      if (online) {
        events.link('connecting');
        connect();
        void refresh();
      } else {
        clearTimeout(retry);
        clearTimeout(reconcile);
        detach();
        events.link('offline');
      }
    },
    send(event: Record<string, unknown>) {
      if (socket?.readyState !== WebSocket.OPEN) return false;
      try { socket.send(JSON.stringify(event)); return true; } catch { return false; }
    },
    dispose() {
      controller.abort();
      online = false;
      messageImages.clear();
      runImages.clear();
      clearTimeout(retry);
      clearTimeout(reconcile);
      detach();
    },
  };
}
