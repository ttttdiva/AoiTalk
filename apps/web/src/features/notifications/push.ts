import { api, basePath, json, sessionSignal, type Capabilities } from '../../platform';

const subscriptionUrl = '/api/web-push/subscription';
const workerName = 'notifications-sw.js';
const ownerHeader = 'X-AoiTalk-Push-Owner';
export const changed = 'aoitalk-push-status';
export type PushState = 'denied' | 'off' | 'on' | 'unavailable' | 'notConfigured';

export function pushAllowed(info?: Capabilities) {
  return import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' &&
    info?.profile === 'personal' && info.features.web_push !== false;
}

function usable() {
  return window.isSecureContext && 'Notification' in window && 'serviceWorker' in navigator &&
    'PushManager' in window && !!crypto.subtle;
}

function scope() { return new URL(basePath() + '/', location.origin).href; }
function workerUrl() { return scope() + workerName; }
function consentKey() { return 'aoitalk-push-v1:' + basePath(); }

async function consentHash(user: string, endpoint: string) {
  // Persist neither the actor ID nor the endpoint (a browser capability URL).
  const bytes = new TextEncoder().encode(JSON.stringify([scope(), user, endpoint]));
  return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)))
    .map(n => n.toString(16).padStart(2, '0')).join('');
}

let consent = '';
async function remember(user: string, sub: PushSubscription, signal:AbortSignal) {
  const hash = await consentHash(user, sub.endpoint);
  signal.throwIfAborted();
  consent = hash;
  try { localStorage.setItem(consentKey(), hash); }
  catch { /* The next tab will still verify ownership on the server. */ }
}

function forget() {
  consent = '';
  try { localStorage.removeItem(consentKey()); } catch { /* private storage */ }
}

let pending: Promise<void> = Promise.resolve();
/** A browser API (or a lock in another tab) must not hold logout hostage. */
function bounded<T>(signal:AbortSignal, run:()=>Promise<T>): Promise<T> {
  return new Promise<T>((resolve,reject) => {
    signal.throwIfAborted();
    const expired = () => reject(signal.reason);
    signal.addEventListener('abort', expired, {once:true});
    run().then(resolve, reject).finally(() => signal.removeEventListener('abort',expired));
  });
}

function serialized<T>(signal:AbortSignal, run: () => Promise<T>): Promise<T> {
  const previous = pending;
  const task = bounded(signal, () => previous.then(() => {
    signal.throwIfAborted();
    return navigator.locks ?
      navigator.locks.request('aoitalk-notifications:' + scope(), {signal}, () => bounded(signal,run)) :
      run();
  }));
  pending = task.then(() => {}, () => {});
  return task;
}

async function managedRegistration() {
  const registration = await navigator.serviceWorker.getRegistration(scope());
  if (!registration || registration.scope !== scope()) return;
  for (const worker of [registration.active, registration.waiting, registration.installing]) {
    if (worker && worker.scriptURL !== workerUrl()) throw new Error('unrelated worker');
  }
  return registration;
}

async function ensureActive(registration: ServiceWorkerRegistration) {
  if (registration.scope !== scope()) throw new Error('unexpected registration');
  if (registration.active?.scriptURL === workerUrl() && registration.active.state === 'activated') return;
  const worker = registration.installing ?? registration.waiting ?? registration.active;
  if (!worker || worker.scriptURL !== workerUrl()) throw new Error('missing push worker');
  await new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => finish(false), 10000);
    function finish(ok:boolean) {
      clearTimeout(timer);
      worker!.removeEventListener('statechange', inspect);
      if (ok) resolve(); else reject(new Error('worker unavailable'));
    }
    function inspect() {
      if (worker!.state === 'activated') finish(true);
      if (worker!.state === 'redundant') finish(false);
    }
    worker.addEventListener('statechange', inspect);
    inspect();
  });
}

function wire(sub: PushSubscription) {
  const {keys, endpoint} = sub.toJSON();
  if (!keys?.auth || !keys.p256dh || !endpoint || endpoint !== sub.endpoint) throw new Error('invalid subscription');
  return {endpoint, auth: keys.auth, p256dh: keys.p256dh,
    expiration_time: sub.expirationTime, content_encoding: 'aes128gcm'};
}

function post(user: string, method: string, body: unknown, timeoutMs = 12000) {
  return {...json(method, body), timeoutMs,
    headers: {'Content-Type': 'application/json', [ownerHeader]: user}};
}

async function closeNotifications(registration: ServiceWorkerRegistration, signal:AbortSignal) {
  signal.throwIfAborted();
  const shown = await registration.getNotifications().catch(() => []);
  signal.throwIfAborted();
  for (const notice of shown) notice.close();
}

async function revoke(registration: ServiceWorkerRegistration, sub: PushSubscription, signal:AbortSignal) {
  await closeNotifications(registration,signal);
  signal.throwIfAborted();
  if (!await sub.unsubscribe()) {
    const remaining = await registration.pushManager.getSubscription();
    if (remaining?.endpoint === sub.endpoint) throw new Error('not revoked');
  }
  signal.throwIfAborted();
  forget();
}

async function current(user: string, sub: PushSubscription, signal:AbortSignal) {
  signal.throwIfAborted();
  const reply = await api<{current: boolean}>(subscriptionUrl + '/current', {...post(user, 'POST', wire(sub)),signal});
  if (typeof reply.current !== 'boolean') throw new Error('invalid response');
  return reply.current;
}

/** Never ask permission, subscribe or POST a transfer when restoring an account. */
export async function checkPush(user: string, startup = false): Promise<PushState> {
  if (!user || !usable()) return 'unavailable';
  const signal = sessionSignal();
  return serialized<PushState>(signal,async () => {
    const registration = await managedRegistration();
    signal.throwIfAborted();
    if (registration && startup) void registration.update().catch(() => {});
    const sub = await registration?.pushManager.getSubscription();
    if (registration && sub) {
      if (Notification.permission === 'granted' && await current(user, sub,signal)) {
        await remember(user, sub,signal);
        return 'on';
      }
      // No endpoint for a previous account is silently adopted by this login.
      await revoke(registration, sub,signal);
    }
    return Notification.permission === 'denied' ? 'denied' : 'off';
  });
}

export function vapidBytes(key: string) {
  if (!/^[\w-]+={0,2}$/.test(key)) throw new Error('invalid public key');
  const data = atob(key.replaceAll('-', '+').replaceAll('_', '/').padEnd(Math.ceil(key.length / 4) * 4, '='));
  const result = Uint8Array.from(data, c => c.charCodeAt(0));
  if (result.byteLength !== 65 || result[0] !== 4) throw new Error('invalid public key');
  return result;
}

export async function enablePush(user: string): Promise<PushState> {
  if (!user || !usable()) return 'unavailable';
  const signal = sessionSignal();
  // Keep the prompt in the explicit user gesture; never ask on launch.
  const permission = Notification.permission === 'default' ?
    await Notification.requestPermission() : Notification.permission;
  signal.throwIfAborted();
  if (permission !== 'granted') return permission === 'denied' ? 'denied' : 'off';
  return serialized<PushState>(signal,async () => {
    const config = await api<{enabled: boolean; public_key?: string}>('/api/web-push/vapid-public-key', {signal});
    if (config.enabled !== true || !config.public_key) return 'notConfigured';
    const applicationServerKey = vapidBytes(config.public_key);
    const existing = await managedRegistration();
    signal.throwIfAborted();
    const registration = existing ?? await navigator.serviceWorker.register(workerUrl(),
      { scope: scope(), updateViaCache: 'none' });
    await ensureActive(registration);
    const manager = registration.pushManager;
    let sub = await manager.getSubscription();
    signal.throwIfAborted();
    if (sub) {
      const old = sub.options.applicationServerKey;
      const matches = old && old.byteLength === applicationServerKey.length &&
        new Uint8Array(old).every((byte, index) => byte === applicationServerKey[index]);
      if (!matches || !await current(user, sub,signal)) { await revoke(registration, sub,signal); sub = null; }
    }
    signal.throwIfAborted();
    sub ??= await manager.subscribe({userVisibleOnly: true, applicationServerKey});
    signal.throwIfAborted();
    try {
      const reply = await api<{success: boolean; subscription: {endpoint:string; user_id:string}}>(
        subscriptionUrl, {...post(user, 'POST', wire(sub)),signal});
      if (reply.success !== true || reply.subscription?.user_id !== user ||
          reply.subscription?.endpoint !== sub.endpoint) throw new Error('subscription mismatch');
      await remember(user, sub,signal);
      return 'on';
    } catch (error) {
      // A failed or uncertain registration must not keep a working endpoint.
      await revoke(registration, sub,signal);
      throw error;
    }
  });
}

/** Asked once in this browser, in a gesture that shows the person takes part in a group. The browser's own prompt is the question. */
export function askPushOnce(user: string, info?: Capabilities) {
  if (!pushAllowed(info) || !usable() || Notification.permission !== 'default') return;
  const key = 'aoitalk-push-asked:' + basePath();
  try {
    if (localStorage.getItem(key)) return;
    localStorage.setItem(key, '1');
  } catch { return; }
  void enablePush(user).then(() => window.dispatchEvent(new Event(changed))).catch(() => {});
}

export async function disablePush(user: string, reason: 'button'|'logout'|'expired') {
  if (!user || !usable()) return;
  const deadline = new AbortController();
  const signal = AbortSignal.any([sessionSignal(),deadline.signal]);
  const timer = setTimeout(() => deadline.abort(),reason === 'button' ? 15000 : 2500);
  try {
    await serialized(signal,async () => {
      const registration = await managedRegistration();
      if (!registration) return;
      const sub = await registration.pushManager.getSubscription();
      signal.throwIfAborted();
      if (!sub) { await closeNotifications(registration,signal); signal.throwIfAborted(); forget(); return; }
      const marker = await consentHash(user, sub.endpoint);
      signal.throwIfAborted();
      let mine = consent === marker;
      try { mine = (localStorage.getItem(consentKey()) ?? consent) === marker; } catch { /* verify remotely */ }
      if (!mine && (reason === 'expired' || !await current(user, sub,signal))) return;
      // The old tab's deadline cancels its lock, local cleanup and remote request together.
      const endpoint = sub.endpoint;
      await revoke(registration, sub,signal);
      signal.throwIfAborted();
      if (reason !== 'expired') {
        const result = await api<{success:boolean}>(subscriptionUrl,
          {...post(user, 'DELETE', {endpoint}),signal});
        if (result.success !== true) throw new Error('delete unconfirmed');
      }
    });
  } finally {
    clearTimeout(timer);
  }
}

export function installNoticeListener(
  navigate: (section: string, id?: string, sub?: string) => void, signal: AbortSignal,
) {
  if (!usable()) return;
  navigator.serviceWorker.addEventListener('message', event => {
    if (event.origin !== location.origin || !event.source ||
        event.source !== navigator.serviceWorker.controller ||
        !('scriptURL' in event.source) || event.source.scriptURL !== workerUrl()) return;
    const data = event.data;
    if (data?.type === 'aoitalk-push-delivered') window.dispatchEvent(new Event(changed));
    if (data?.type !== 'aoitalk-push-open') return;
    const uuid = (value: unknown) => typeof value === 'string' &&
      /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(value) ? value : undefined;
    const id = uuid(data.id);
    if (id && ['work','tasks','chat','projects','operations','notifications'].includes(data.section)) navigate(data.section, id, uuid(data.sub));
    else navigate('notifications');
  }, {signal});
}
