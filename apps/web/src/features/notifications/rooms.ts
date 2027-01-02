import { createSignal } from 'solid-js';
import { api, basePath } from '../../platform';
import { updateBrand } from '../../shell/branding';
import { showPost } from '../../shell/copyFeedback';

/** One new post in a conversation, as the server tells it to each of its readers. */
export interface Post {
  id: string;
  conversation_id: string;
  message_id: string;
  sender_display_name?: string;
  session_title?: string;
  message?: string;
  text?: string;
  kind?: 'person' | 'reply';
}
interface Row {
  notification_type?: string;
  payload?: { session_id?: string; message_id?: string } | null;
}
interface Host {
  /** The conversation on the screen now. */
  viewing: () => string | undefined;
  open: (room: string, message: string) => void;
  signal: AbortSignal;
}

// The posts still unread in each conversation. The signal publishes a copy of it.
const rooms = new Map<string, Set<string>>();
const [counts, setCounts] = createSignal<ReadonlyMap<string, number>>(new Map());
const [ticks, setTicks] = createSignal(0);
export const unreadIn = (room: string) => counts().get(room) ?? 0;
export const unreadPosts = () => [...counts().values()].reduce((sum, count) => sum + count, 0);
/** Changes whenever a post arrives or a conversation is read, so lists can load themselves again. */
export const roomChanges = ticks;

let host: Host | undefined;
let channel: BroadcastChannel | undefined;
let loading: Promise<void> | undefined;
const seen = new Set<string>();
const shownElsewhere = new Set<string>();

function publish() {
  const next = new Map([...rooms].filter(([, posts]) => posts.size).map(([room, posts]) => [room, posts.size]));
  setCounts(next);
  updateBrand(undefined, [...next.values()].reduce((sum, count) => sum + count, 0));
}

const watching = () => document.visibilityState === 'visible' && document.hasFocus();
const here = (room: string) => watching() && host?.viewing() === room;
const tag = (room: string) => 'chat:' + room;

async function closeNotices(room: string) {
  const registration = await navigator.serviceWorker?.getRegistration(basePath() + '/').catch(() => undefined);
  for (const notice of await registration?.getNotifications({ tag: tag(room) }).catch(() => []) ?? []) notice.close();
}

/** The conversation is being looked at: nothing in it is news any more, here or on the other devices. */
export function readRoom(room: string, tell = true) {
  const had = rooms.delete(room);
  if (had) publish();
  void closeNotices(room);
  if (!tell) { if (had) setTicks(n => n + 1); return; }
  void api(`/api/conversations/${encodeURIComponent(room)}/read`, { method: 'POST' })
    .then(() => { setTicks(n => n + 1); }).catch(() => { /* The next look sends it again. */ });
}

/** Read the open conversation once it is really in front of the person. */
export function lookAt(room: string | undefined) {
  if (room && here(room) && rooms.get(room)?.size) readRoom(room);
}

export function loadRooms() {
  if (!host) return;
  return loading ??= (async () => {
    try {
      const rows = await api<Row[]>('/api/notifications?unread_only=true', { signal: host.signal });
      rooms.clear();
      for (const { notification_type, payload } of rows) {
        if (notification_type !== 'conversation_message' || !payload?.session_id || !payload.message_id) continue;
        seen.add(payload.message_id);
        rooms.set(payload.session_id, (rooms.get(payload.session_id) ?? new Set()).add(payload.message_id));
      }
      publish();
      lookAt(host?.viewing());
    } catch { /* Offline or signed out: the next connection loads it again. */ }
    finally { loading = undefined; }
  })();
}

/** Outside the page: the same notice the push worker shows, under the same tag, so the two never pile up. */
async function showOutside(post: Post) {
  if (!('Notification' in window) || Notification.permission !== 'granted') return;
  const room = post.conversation_id;
  const title = [post.sender_display_name, post.session_title].filter(Boolean).join(' · ') || 'AoiTalk';
  const options = { tag: tag(room), body: post.text || post.message || '', renotify: true, data: { notificationId: post.id } };
  const registration = await navigator.serviceWorker?.getRegistration(basePath() + '/').catch(() => undefined);
  if (registration?.active) {
    const shown = await registration.getNotifications({ tag: options.tag });
    if (!shown.some(notice => notice.data?.notificationId === post.id)) await registration.showNotification(title, options);
    return;
  }
  const notice = new Notification(title, options);
  notice.onclick = () => { window.focus(); notice.close(); host?.open(room, post.message_id); };
}

function receive(post: Post | undefined) {
  if (!host || !post?.conversation_id || !post.message_id || seen.has(post.message_id)) return;
  seen.add(post.message_id);
  const room = post.conversation_id;
  if (here(room)) {
    channel?.postMessage(post.message_id);
    readRoom(room);
    return;
  }
  rooms.set(room, (rooms.get(room) ?? new Set()).add(post.message_id));
  publish();
  setTicks(n => n + 1);
  if (watching()) {
    channel?.postMessage(post.message_id);
    showPost({ key: tag(room), from: post.sender_display_name || 'AoiTalk', place: post.session_title,
      text: post.text || post.message || '', open: () => host?.open(room, post.message_id) });
    return;
  }
  // Another tab may be the one in front; it says so within a moment.
  window.setTimeout(() => {
    if (!shownElsewhere.delete(post.message_id) && rooms.get(room)?.has(post.message_id)) void showOutside(post);
  }, 700);
}

/** Every `chat.*` event of the shared connection passes here first. */
export function applyRoomEvent(payload: { type: string; notification?: Post; data?: { conversation_id?: string } }) {
  if (payload.type === 'chat.notify') receive(payload.notification);
  else if (payload.type === 'chat.read' && payload.data?.conversation_id) readRoom(payload.data.conversation_id, false);
}

export function installRooms(next: Host) {
  host = next;
  const { signal } = next;
  if (typeof BroadcastChannel === 'function') {
    channel = new BroadcastChannel('aoitalk-posts:' + basePath());
    channel.onmessage = event => { if (typeof event.data === 'string') shownElsewhere.add(event.data); };
  }
  const look = () => lookAt(host?.viewing());
  window.addEventListener('focus', look, { signal });
  document.addEventListener('visibilitychange', look, { signal });
  signal.addEventListener('abort', () => {
    host = undefined;
    channel?.close();
    channel = undefined;
    rooms.clear(); seen.clear(); shownElsewhere.clear();
    publish();
  }, { once: true });
  void loadRooms();
}
