import { parseServerTimestamp } from "@/lib/server-timestamp";
import type { ChatToolResultMetadata, ConversationMessage } from "@/lib/chat-api";

/** A row's key is allocated once and survives acknowledgement and hydration. */
export type SendStatus = "sending" | "uncertain" | "accepted" | "rejected";
export type TimelineRow = {
  key: string;
  message: ConversationMessage;
  confirmed: boolean;
  local: boolean;
  replaceOnSnapshot?: boolean;
  timestampMs: number | null;
  afterKey: string | null;
  sequence: number;
  revision: number;
  sendStatus?: SendStatus;
  awaitingDispatch?: boolean;
};

export type TimelineRun = {
  epoch: string | null;
  baseContent: string;
  baseSeq: number;
  tokens: { seq: number; content: string }[];
  content: string;
  toolResults: ChatToolResultMetadata[];
};

export type TimelineState = {
  rows: TimelineRow[];
  runs: Record<string, TimelineRun>;
  activeRuns: Record<string, string>;
  finishedRuns?: Record<string, string[]>;
  acceptedDispatches: Record<string, boolean>;
  trackedDispatches: Record<string, boolean>;
  visibleSessionId: string | null;
  nextSequence: number;
  revision: number;
};

export type TimelineAction =
  | { type: "localSend"; message: ConversationMessage }
  | { type: "localMessage"; message: ConversationMessage; afterKey?: string | null; replaceOnSnapshot?: boolean }
  | { type: "sendAccepted" | "sendRejected" | "sendUncertain" | "sendRetry"; sessionId: string; clientMessageId: string }
  | { type: "dispatchAccepted"; sessionId: string; clientMessageId: string }
  | { type: "dispatchPending"; sessionId: string; clientMessageId: string }
  | { type: "trackDispatch"; sessionId: string; clientMessageId: string }
  | { type: "clearDispatch"; sessionId: string; clientMessageId: string }
  | { type: "applySnapshot"; sessionId: string; messages: ConversationMessage[]; startedAtRevision?: number }
  | { type: "applyDelta" | "applyOlderPage"; sessionId: string; messages: ConversationMessage[] }
  | { type: "applyEvent"; message: ConversationMessage }
  | { type: "rebindSession"; fromSessionId: string; toSessionId: string }
  | { type: "delete"; keys: string[] }
  | { type: "edit"; key: string; message: ConversationMessage }
  | { type: "branchSwitch"; sessionId: string; messages: ConversationMessage[]; startedAtRevision?: number }
  | { type: "startRun"; sessionId: string; runId: string; epoch?: string; seq?: number }
  | { type: "streamToken"; sessionId: string; runId: string; content: string; epoch?: string; seq?: number }
  | { type: "streamToolResult"; sessionId: string; runId: string; result: ChatToolResultMetadata }
  | { type: "clearRun"; sessionId: string; runId?: string | null }
  | { type: "switchSession"; sessionId: string | null }
  | { type: "applyStreamSnapshot"; sessionId: string; runId: string; snapshot: { response_content: string; stream_epoch: string; session_seq: number }; running: boolean };

/** Applied tokens kept after the base; older ones are folded into baseContent. */
export const MAX_RUN_TOKENS = 2000;

export const initialTimelineState: TimelineState = { rows: [], runs: {}, activeRuns: {}, acceptedDispatches: {}, trackedDispatches: {}, visibleSessionId: null, nextSequence: 0, revision: 0 };

export function dispatchIdentity(sessionId: string, clientMessageId: string): string {
  return JSON.stringify([sessionId, clientMessageId]);
}

export function activeRun(state: TimelineState, sessionId: string | null): TimelineRun | undefined {
  if (!sessionId) return undefined;
  const key = state.activeRuns[sessionId];
  return key ? state.runs[key] : undefined;
}

export function clientMessageId(message: ConversationMessage): string | null {
  const id = message.client_message_id ?? message.metadata?.client_message_id;
  return typeof id === "string" && id.length ? id : null;
}

function runId(message: ConversationMessage): string | null {
  const id = message.metadata?.agent_run_id;
  return typeof id === "string" && id.length ? id : null;
}

type RowIndex = {
  ids: Map<string, number>;
  clients: Map<string, Set<number>>;
  runs: Map<string, Set<number>>;
  keys: Set<string>;
};
const scopedId = (sessionId: string, id: string) => JSON.stringify([sessionId, id]);
const isClientId = (id: string) => /^(temp-|msg-|group-init-)/.test(id);
let indexBuilds = 0;
/** Row indexes built so far; lets tests pin the one-index-per-batch contract. */
export function countTimelineIndexBuilds(): number {
  return indexBuilds;
}
function buildIndex(rows: TimelineRow[]): RowIndex {
  indexBuilds++;
  const index: RowIndex = { ids: new Map(), clients: new Map(), runs: new Map(), keys: new Set() };
  rows.forEach((row, i) => indexRow(index, row, i));
  return index;
}
function indexRow(index: RowIndex, row: TimelineRow, i: number) {
  const { message } = row;
  index.keys.add(row.key);
  if (message.id && (!row.local || !isClientId(message.id))) index.ids.set(scopedId(message.session_id, message.id), i);
  const add = (map: Map<string, Set<number>>, value: string | null) => {
    if (!value) return;
    const key = scopedId(message.session_id, value);
    const entries = map.get(key) ?? new Set<number>();
    entries.add(i);
    map.set(key, entries);
  };
  add(index.clients, clientMessageId(message));
  if (message.role === "assistant") add(index.runs, runId(message));
}
function equivalentIndex(rows: TimelineRow[], incoming: ConversationMessage, incomingLocal = false, index = buildIndex(rows)): number {
  const id = incomingLocal && isClientId(incoming.id) ? null : incoming.id;
  const byId = id ? index.ids.get(scopedId(incoming.session_id, id)) : undefined;
  if (byId !== undefined) return byId;
  const compatible = (i: number) => {
    const row = rows[i];
    return row && (!id || row.local || row.message.id === id);
  };
  const client = clientMessageId(incoming);
  if (client) {
    const found = [...(index.clients.get(scopedId(incoming.session_id, client)) ?? [])].find(compatible);
    if (found !== undefined) return found;
  }
  const run = incoming.role === "assistant" && runId(incoming);
  if (run) {
    const candidates = [...(index.runs.get(scopedId(incoming.session_id, run)) ?? [])].filter(compatible);
    if (candidates.length === 1) return candidates[0];
  }
  return -1;
}
function allocateKey(index: RowIndex, message: ConversationMessage): string {
  const client = clientMessageId(message);
  const preferred = message.role === "user" && client ? `user:${client}` : `${message.role}:${message.id}`;
  if (!index.keys.has(preferred)) return preferred;
  let suffix = 2;
  while (index.keys.has(`${preferred}:${suffix}`)) suffix++;
  return `${preferred}:${suffix}`;
}

/** Order confirmed rows by server time and anchor unconfirmed rows to stable keys. */
export function orderRows(rows: TimelineRow[]): TimelineRow[] {
  const confirmed = rows.filter((row) => row.confirmed).sort((a, b) => {
    const time = (a.timestampMs ?? 0) - (b.timestampMs ?? 0);
    return time || a.message.id.localeCompare(b.message.id);
  });
  const pending = rows.filter((row) => !row.confirmed).sort((a, b) => a.sequence - b.sequence);
  const keys = new Set(rows.map((row) => row.key));
  const children = new Map<string, TimelineRow[]>();
  const tail: TimelineRow[] = [];
  for (const row of pending) {
    if (!row.afterKey || !keys.has(row.afterKey) || row.afterKey === row.key) tail.push(row);
    else children.set(row.afterKey, [...(children.get(row.afterKey) ?? []), row]);
  }
  const result: TimelineRow[] = [];
  const seen = new Set<string>();
  const visit = (row: TimelineRow) => {
    if (seen.has(row.key)) return;
    seen.add(row.key);
    result.push(row);
    for (const child of children.get(row.key) ?? []) visit(child);
  };
  confirmed.forEach(visit);
  tail.forEach(visit);
  pending.forEach(visit); // Cycles cannot hide rows.
  return result;
}

function mergeMany(state: TimelineState, messages: ConversationMessage[], confirmed: boolean, afterKey?: string | null, sendStatus?: SendStatus, startedAtRevision?: number, replaceOnSnapshot?: boolean, prebuiltIndex?: RowIndex): TimelineState {
  const rows = [...state.rows];
  // One index per batch: a caller that already indexed state.rows passes it in.
  const index = prebuiltIndex ?? buildIndex(rows);
  let revision = state.revision;
  let nextSequence = state.nextSequence;
  const lastBySession = new Map<string, string>();
  for (const row of rows) lastBySession.set(row.message.session_id, row.key);
  for (const message of messages) {
    const existing = equivalentIndex(rows, message, !confirmed, index);
    const timestampMs = confirmed ? parseServerTimestamp(message.created_at) : null;
    const validServerTime = timestampMs !== null;
    if (existing >= 0) {
      const old = rows[existing];
      if (startedAtRevision != null && old.revision > startedAtRevision) continue;
      const merged = old.confirmed && !validServerTime ? old.message : {
        ...old.message, ...message,
        metadata: { ...old.message.metadata, ...message.metadata },
        client_message_id: message.client_message_id ?? old.message.client_message_id,
      };
      rows[existing] = { ...old, message: merged, confirmed: old.confirmed || validServerTime, local: validServerTime ? false : old.local, timestampMs: timestampMs ?? old.timestampMs, revision: ++revision, sendStatus: validServerTime && old.sendStatus && merged.role === "user" && !old.awaitingDispatch ? "accepted" : sendStatus === "sending" && old.sendStatus === "rejected" ? "sending" : old.sendStatus ?? sendStatus };
      indexRow(index, rows[existing], existing);
    } else {
      const row: TimelineRow = { key: allocateKey(index, message), message, confirmed: validServerTime, local: !confirmed, replaceOnSnapshot, timestampMs, afterKey: afterKey === undefined ? lastBySession.get(message.session_id) ?? null : afterKey, sequence: nextSequence++, revision: ++revision, sendStatus };
      rows.push(row);
      indexRow(index, row, rows.length - 1);
      lastBySession.set(message.session_id, row.key);
    }
  }
  return { ...state, rows: orderRows(rows), revision, nextSequence };
}
function merge(state: TimelineState, message: ConversationMessage, confirmed: boolean, afterKey?: string | null, sendStatus?: SendStatus, replaceOnSnapshot?: boolean): TimelineState {
  return mergeMany(state, [message], confirmed, afterKey, sendStatus, undefined, replaceOnSnapshot);
}
function applySnapshot(state: TimelineState, sessionId: string, messages: ConversationMessage[], startedAtRevision?: number): TimelineState {
  const incoming = messages.filter((message) => message.session_id === sessionId && message.is_active_branch !== false);
  const index = buildIndex(state.rows);
  const matched = new Set(incoming.map((message) => equivalentIndex(state.rows, message, false, index)).filter((i) => i >= 0));
  const retained = { ...state, rows: state.rows.filter((row, i) => row.message.session_id !== sessionId || (row.local && !row.replaceOnSnapshot) || (startedAtRevision != null && row.revision > startedAtRevision) || matched.has(i)) };
  return mergeMany(retained, incoming, true, undefined, undefined, startedAtRevision);
}

export function timelineReducer(state: TimelineState, action: TimelineAction): TimelineState {
  switch (action.type) {
    case "localSend": return merge(state, action.message, false, undefined, "sending");
    case "localMessage": return merge(state, action.message, false, action.afterKey, undefined, action.replaceOnSnapshot);
    case "applySnapshot": return applySnapshot(state, action.sessionId, action.messages, action.startedAtRevision);
    case "applyDelta": {
      const index = buildIndex(state.rows);
      const removed = new Set(action.messages.filter((message) => message.session_id === action.sessionId && message.is_active_branch === false).map((message) => equivalentIndex(state.rows, message, false, index)).filter((i) => i >= 0));
      const active = action.messages.filter((message) => message.session_id === action.sessionId && message.is_active_branch !== false);
      if (!removed.size) return mergeMany(state, active, true, undefined, undefined, undefined, undefined, index);
      return mergeMany({ ...state, rows: state.rows.filter((_, i) => !removed.has(i)) }, active, true);
    }
    case "applyOlderPage": return mergeMany(state, action.messages.filter((message) => message.session_id === action.sessionId && message.is_active_branch !== false), true);
    case "applyEvent": return merge(state, action.message, true);
    case "sendAccepted":
    case "sendRejected":
    case "sendUncertain":
    case "sendRetry": {
      const status: SendStatus = action.type === "sendAccepted" ? "accepted" : action.type === "sendRejected" ? "rejected" : action.type === "sendRetry" ? "sending" : "uncertain";
      const rows = state.rows.map((row) => row.message.session_id === action.sessionId && clientMessageId(row.message) === action.clientMessageId ? { ...row, sendStatus: row.awaitingDispatch && action.type === "sendAccepted" ? row.sendStatus : row.sendStatus === "accepted" ? "accepted" : status } : row);
      return { ...state, rows: state.visibleSessionId && state.visibleSessionId !== action.sessionId && (status === "accepted" || status === "rejected") ? rows.filter((row) => row.message.session_id !== action.sessionId || clientMessageId(row.message) !== action.clientMessageId || row.awaitingDispatch || (row.sendStatus !== "accepted" && row.sendStatus !== "rejected")) : rows };
    }
    case "trackDispatch": return { ...state, trackedDispatches: { ...state.trackedDispatches, [dispatchIdentity(action.sessionId, action.clientMessageId)]: true } };
    case "clearDispatch": {
      const acceptedDispatches = { ...state.acceptedDispatches };
      const trackedDispatches = { ...state.trackedDispatches };
      const key = dispatchIdentity(action.sessionId, action.clientMessageId);
      delete acceptedDispatches[key];
      delete trackedDispatches[key];
      return { ...state, acceptedDispatches, trackedDispatches };
    }
    case "dispatchPending": return { ...state, rows: state.rows.map((row) => row.message.session_id === action.sessionId && clientMessageId(row.message) === action.clientMessageId ? { ...row, awaitingDispatch: true, sendStatus: "sending" } : row) };
    case "dispatchAccepted": return { ...state, acceptedDispatches: state.trackedDispatches[dispatchIdentity(action.sessionId, action.clientMessageId)] ? { ...state.acceptedDispatches, [dispatchIdentity(action.sessionId, action.clientMessageId)]: true } : state.acceptedDispatches, rows: state.rows.map((row) => row.message.session_id === action.sessionId && clientMessageId(row.message) === action.clientMessageId && row.awaitingDispatch ? { ...row, awaitingDispatch: false, sendStatus: "accepted" } : row) };
    case "rebindSession": {
      const rebind = (records: Record<string, boolean>) => Object.fromEntries(Object.entries(records).map(([key, value]) => {
        const [sessionId, clientId] = JSON.parse(key) as [string, string];
        return [dispatchIdentity(sessionId === action.fromSessionId ? action.toSessionId : sessionId, clientId), value];
      }));
      return { ...state, rows: state.rows.map((row) => row.message.session_id === action.fromSessionId ? { ...row, message: { ...row.message, session_id: action.toSessionId } } : row), acceptedDispatches: rebind(state.acceptedDispatches), trackedDispatches: rebind(state.trackedDispatches) };
    }
    case "delete": return { ...state, rows: orderRows(state.rows.filter((row) => !action.keys.includes(row.key))) };
    case "edit": return { ...state, revision: state.revision + 1, rows: orderRows(state.rows.map((row) => row.key === action.key ? { ...row, message: action.message, timestampMs: row.confirmed ? parseServerTimestamp(action.message.created_at) ?? row.timestampMs : null, revision: state.revision + 1 } : row)) };
    case "branchSwitch": return applySnapshot(state, action.sessionId, action.messages, action.startedAtRevision);
    case "startRun":
    case "streamToken":
    case "streamToolResult": {
      const finishedIds = state.finishedRuns?.[action.sessionId];
      if (finishedIds?.includes(action.runId)) {
        // Late tokens/tool results of a finished run are ignored. A live
        // stream_start is the server announcing a new round of that run.
        if (action.type !== "startRun") return state;
        state = { ...state, finishedRuns: { ...state.finishedRuns, [action.sessionId]: finishedIds.filter((id) => id !== action.runId) } };
      }
      const key = JSON.stringify([action.sessionId, action.runId]);
      const previousKey = state.activeRuns[action.sessionId];
      const previous = state.runs[key];
      let run: TimelineRun = action.type === "startRun"
        ? { epoch: action.epoch ?? null, baseContent: "", baseSeq: action.seq ?? 0, tokens: [], content: "", toolResults: [] }
        : previous ?? { epoch: null, baseContent: "", baseSeq: 0, tokens: [], content: "", toolResults: [] };
      if (action.type === "streamToken") {
        if (action.seq === undefined || !action.epoch) {
          run = { ...run, baseContent: run.content + action.content, tokens: [], content: run.content + action.content };
        } else {
          if (run.epoch && run.epoch !== action.epoch) run = { ...run, epoch: action.epoch, baseContent: run.content, baseSeq: action.seq - 1, tokens: [] };
          else if (!run.epoch) run = { ...run, epoch: action.epoch };
          if (action.seq <= run.baseSeq || action.seq <= (run.tokens.at(-1)?.seq ?? 0)) return state;
          const tokens = [...run.tokens, { seq: action.seq, content: action.content }];
          const content = run.content + action.content;
          if (tokens.length > MAX_RUN_TOKENS) {
            // Fold the older half into the base; the visible text is unchanged.
            const folded = tokens.splice(0, Math.floor(tokens.length / 2));
            run = { ...run, baseContent: run.baseContent + folded.map((token) => token.content).join(""), baseSeq: folded[folded.length - 1].seq, tokens, content };
          } else {
            run = { ...run, tokens, content };
          }
        }
      } else if (action.type === "streamToolResult") run = { ...run, toolResults: [...run.toolResults, action.result] };
      const runs = { ...state.runs };
      if (previousKey && previousKey !== key && !previous) delete runs[previousKey];
      runs[key] = run;
      return { ...state, runs, activeRuns: { ...state.activeRuns, [action.sessionId]: key } };
    }
    case "switchSession": {
      const rows = state.rows.filter((row) => row.message.session_id === action.sessionId || row.sendStatus === "sending" || row.sendStatus === "uncertain");
      const key = action.sessionId ? state.activeRuns[action.sessionId] : undefined;
      const retainedDispatches = new Set(rows.filter((row) => row.sendStatus === "sending" || row.sendStatus === "uncertain").map((row) => dispatchIdentity(row.message.session_id, clientMessageId(row.message) ?? "")));
      const keepDispatch = ([identity]: [string, boolean]) => (JSON.parse(identity) as string[])[0] === action.sessionId || retainedDispatches.has(identity);
      return { ...state, visibleSessionId: action.sessionId, rows, runs: key && state.runs[key] ? { [key]: state.runs[key] } : {}, activeRuns: key && action.sessionId ? { [action.sessionId]: key } : {}, acceptedDispatches: Object.fromEntries(Object.entries(state.acceptedDispatches).filter(keepDispatch)), trackedDispatches: Object.fromEntries(Object.entries(state.trackedDispatches).filter(keepDispatch)) };
    }
    case "applyStreamSnapshot": {
      if (state.finishedRuns?.[action.sessionId]?.includes(action.runId)) return state;
      const key = JSON.stringify([action.sessionId, action.runId]);
      const previous = state.runs[key];
      if (!previous && !action.running) return state;
      const run = previous ?? { epoch: null, baseContent: "", baseSeq: 0, tokens: [], content: "", toolResults: [] };
      const snapshot = action.snapshot;
      if ((run.epoch && run.epoch !== snapshot.stream_epoch) || snapshot.session_seq < run.baseSeq) return state;
      const tokens = run.tokens.filter((token) => token.seq > snapshot.session_seq);
      const next = { ...run, epoch: run.epoch ?? snapshot.stream_epoch, baseContent: snapshot.response_content, baseSeq: snapshot.session_seq, tokens, content: snapshot.response_content + tokens.map((token) => token.content).join("") };
      return { ...state, runs: { ...state.runs, [key]: next }, activeRuns: { ...state.activeRuns, [action.sessionId]: key } };
    }
    case "clearRun": {
      const runs = { ...state.runs };
      const activeRuns = { ...state.activeRuns };
      const key = activeRuns[action.sessionId];
      const runId = action.runId ?? (key ? (JSON.parse(key) as string[])[1] : null);
      if (key && (!action.runId || key === JSON.stringify([action.sessionId, action.runId]))) { delete runs[key]; delete activeRuns[action.sessionId]; }
      const finished = state.finishedRuns?.[action.sessionId] ?? [];
      return { ...state, runs, activeRuns, finishedRuns: runId ? { ...state.finishedRuns, [action.sessionId]: [...finished.filter((id) => id !== runId), runId].slice(-20) } : state.finishedRuns };
    }
  }
}

export function createTimelineStore(initial: TimelineState = initialTimelineState) {
  let state = initial;
  const listeners = new Set<() => void>();
  return {
    getState: () => state,
    dispatch: (action: TimelineAction) => {
      const next = timelineReducer(state, action);
      if (next === state) return;
      state = next;
      listeners.forEach((listener) => listener());
    },
    subscribe: (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; },
  };
}
