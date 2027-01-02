// This worker has no fetch handler, document cache or model inference. The signed-in
// inbox is authoritative even when the push payload came from an earlier login.
const mount = new URL(self.registration.scope);
const validScope = mount.origin === self.location.origin && ['/', '/at/'].includes(mount.pathname);
const isId = value => typeof value === 'string' &&
  /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(value);
const endpoint = path => new URL('api/' + path, mount);
const options = {
  credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
  cache: 'no-store', referrerPolicy: 'no-referrer',
};
const headers = { 'X-AoiTalk-Client': 'workspace', 'Accept': 'application/json' };

self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

async function visible(id, unread) {
  if (!validScope || !isId(id)) return;
  const url = endpoint('notifications');
  url.searchParams.set('notification_id', id);
  url.searchParams.set('unread_only', String(unread));
  try {
    const result = await fetch(url, { ...options, headers, signal: AbortSignal.timeout(8000) });
    if (!result.ok) return;
    const items = await result.json();
    const item = Array.isArray(items) && items.length === 1 && items[0];
    if (item?.id === id && isId(item.user_id) && item.status !== 'cancelled' && !(unread && item.read_at)) {
      return item;
    }
  } catch { /* Do not fall back to an unauthenticated payload. */ }
}

async function clientsHere() {
  const clients = await self.clients.matchAll({ type: 'window' });
  return clients.filter(client => {
    const url = new URL(client.url);
    return url.origin === mount.origin && url.pathname === mount.pathname;
  });
}

// Keep a close behind an in-flight lookup for the same question, even on a slow connection.
const pending = new Map();
self.addEventListener('push', event => {
  let push;
  try { push = event.data?.json(); } catch { return; }
  const key = push?.ask_id;
  if (!isId(key)) return event.waitUntil(deliver(push));
  const previous = pending.get(key) ?? Promise.resolve();
  const next = previous.catch(() => {}).then(() => deliver(push));
  pending.set(key, next);
  event.waitUntil(next.finally(() => {
    if (pending.get(key) === next) pending.delete(key);
  }));
});

async function deliver(push) {
  if (validScope && push?.close === true && isId(push.ask_id) &&
      push.tag === 'ask:' + push.ask_id && Number.isSafeInteger(push.version)) {
    for (const notice of await self.registration.getNotifications({tag:push.tag})) {
      if (notice.data?.version < push.version) notice.close();
    }
    return;
  }
  const id = push?.notificationId;
  const item = await visible(id, true);
  if (!item) return;
  const ask = item.notification_type === 'chat_ask' && item.payload;
  const question = isId(ask?.ask_id) && Number.isSafeInteger(ask.version);
  if (item.notification_type === 'conversation_message' && isId(item.payload?.session_id)) {
    // The page in front shows the post itself.
    if ((await clientsHere()).some(client => client.focused && client.visibilityState === 'visible')) return;
    const {session_id, sender_display_name, session_title, text} = item.payload;
    const tag = 'chat:' + session_id;
    // A page in the background may have shown this very post already.
    const shown = await self.registration.getNotifications({tag});
    if (shown.some(notice => notice.data?.notificationId === id)) return;
    await self.registration.showNotification([sender_display_name, session_title].filter(Boolean).join(' · ') || 'AoiTalk', {
      body: text || item.message || '', tag, renotify: true, data: { notificationId: id },
    });
    return;
  }
  const chatTag = typeof push?.tag === 'string' && push.tag.startsWith('chat:') && isId(push.tag.slice(5))
    ? push.tag
    : null;
  await self.registration.showNotification('AoiTalk', {
    body: '新しい通知があります。開いて確認してください。',
    tag: question ? 'ask:' + ask.ask_id : (chatTag || 'aoitalk-' + id),
    data: question ? { notificationId: id, version: ask.version } : { notificationId: id },
  });
  for (const client of await clientsHere()) client.postMessage({type:'aoitalk-push-delivered'});
}

function destination(item) {
  if (!item) return {section: 'notifications'};
  if (item.notification_type === 'chat_ask') {
    const {chat_id, message_id} = item.payload ?? {};
    if (isId(chat_id) && isId(message_id)) return {section:'work', id:chat_id, sub:message_id};
    return {section:'notifications', id:item.id};
  }
  if (item.notification_type === 'job_question' ||
      ['knowledge_capture_question', 'knowledge_capture_draft'].includes(item.notification_type) ||
      item.payload?.kind === 'knowledge_capture') return {section:'notifications', id:item.id};
  if (isId(item.task_id)) return {section:'tasks', id:item.task_id};
  if (isId(item.payload?.session_id)) return {section:'chat', id:item.payload.session_id,
    ...(isId(item.payload.message_id) && {sub:item.payload.message_id})};
  if (isId(item.payload?.job_id)) return {section:'operations', id:item.payload.job_id};
  if (isId(item.project_id)) return {section:'projects', id:item.project_id};
  return {section:'notifications'};
}

self.addEventListener('notificationclick', event => {
  const id = event.notification.data?.notificationId;
  event.notification.close();
  if (!validScope) return;
  event.waitUntil((async () => {
    const item = await visible(id, false);
    let target = destination(item);
    if (item && !item.read_at && target.section !== 'notifications') {
      const result = await fetch(endpoint('notifications/' + id + '/read'), {
        ...options, method: 'POST', signal: AbortSignal.timeout(8000),
        headers: { ...headers, 'X-AoiTalk-Push-Owner':item.user_id },
      }).catch(() => null);
      if (!result?.ok) target = {section:'notifications'};
    }
    const client = (await clientsHere())[0];
    if (client) {
      // Let the workspace honor pending edits rather than replacing a tab's URL.
      client.postMessage({type:'aoitalk-push-open', ...target});
      await client.focus();
      return;
    }
    const url = new URL(mount);
    url.hash = '/' + [target.section, target.id, target.sub].filter(Boolean).join('/');
    await self.clients.openWindow(url.href);
  })());
});
