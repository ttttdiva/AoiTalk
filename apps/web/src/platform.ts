/** Public boundary shared by all workspace screens. Browser state is never proof of authority. */
export interface Route {
  section: string;
  id?: string;
  sub?: string;
}

export interface WorkspaceUser {
  id: string;
  username: string;
  display_name: string;
  role: string;
  auth_source: string;
  password_reset_required?: boolean;
}

export interface Capabilities {
  profile: string;
  features: Readonly<Record<string, boolean>>;
}

export interface ScreenProps {
  work?: import('./features/work/store').Work | undefined;
  /** AoiDotsの画面を開く。 */
  openDots?: (() => void) | undefined;
  /** AoiDotsの画面を開く前の画面へ戻る。 */
  leaveDots?: (() => void) | undefined;
  /** 右側サイドバーの中に出す時だけ渡す、サイドバーの開閉。 */
  dotsDrawer?: 'open' | 'closed' | undefined;
  /** Selected local project, never an authorization decision. */
  projectId?: string | undefined;
  /** The opened item belongs to this project: the header moves to it. */
  followProject?: (id:string)=>void;
  projectName?: string | undefined;
  chooseProject?: (choice: import('./shell/projectChoice').Choice) => void;
  refreshScopes?: () => void;
  /** The shared header's place for this screen's own tabs and search. Absent on a narrow screen. */
  headerTools?: HTMLElement | undefined;
  /** In-memory only. Search text is never written to a bookmark or browser history. */
  memoryQuery?: string;
  avatarSrc?: string | undefined;
  avatarChanged?: (path:string | null) => void;
  remoteEnabled?: boolean;
  remoteChanged?: (enabled:boolean) => void;
  user?: WorkspaceUser;
  capabilities?: Capabilities;
  route: Route;
  navigate: (section: string, id?: string, sub?: string) => void;
  /** Return false to stay on this screen. The returned function removes the guard. */
  registerGuard: (guard: (resume?:()=>void, next?:Route) => boolean) => () => void;
  online: boolean;
}

interface RemoteSupport {
  base:string;
  enabled:(settings?:Record<string,unknown>)=>boolean;
}

// The Enterprise source package omits this adapter entirely.
export const externalFiles = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined :
  Object.values(import.meta.glob<RemoteSupport>('./features/personal-integrations/remote.ts', {eager:true}))[0];

export function remoteAvailable(screen: ScreenProps) {
  return !!externalFiles &&
    screen.capabilities?.profile === 'personal' && screen.capabilities.features.remote_server_view === true;
}

export function remoteAllowed(screen: ScreenProps) {
  return remoteAvailable(screen) && screen.remoteEnabled === true;
}

export function autonomous(capabilities?:Capabilities) {
  return import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' &&
    capabilities?.profile === 'personal' && capabilities.features.autonomous_agent_runtime === true;
}

export class ApiError extends Error {
  constructor(readonly status: number, message: string, readonly code = '', readonly received?: number) {
    super(message);
  }
}

export function message(reason: unknown): string {
  return reason instanceof ApiError ? reason.message : '操作できません。もう一度お試しください。';
}

export function basePath() {
  return location.pathname === '/at' || location.pathname.startsWith('/at/') ? '/at' : '';
}

/** Reject paths whose browser normalization would cross the application mount. */
export function apiUrl(path: string): string {
  if (!path.startsWith('/api/') || path.includes('\\') || path.includes('#') ||
      !new URL(path, location.origin).pathname.startsWith('/api/')) {
    throw new ApiError(400, 'リクエスト先を確認してください。', 'invalid_path');
  }
  return basePath() + path;
}

export function wsUrl(path: string): string {
  const url = new URL(path === '/ws' || path.startsWith('/ws?') ? basePath() + path : apiUrl(path), location.origin);
  url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return url.href;
}

export function json(method: string, data: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) };
}

export const sessionExpired = 'aoitalk-workspace-expired';
let session = new AbortController();
let keepaliveDepth = 0;

/** Local media and long-lived transports follow the same account boundary as fetch. */
export const sessionSignal = () => session.signal;

/** In-flight operations cannot load data into a new account after a session change. */
export function invalidateRequests() {
  session.abort();
  session = new AbortController();
}

/** Run a synchronous flush call so small JSON requests inside it send with fetch keepalive. */
export function withKeepalive<T>(fn: () => T): T {
  keepaliveDepth += 1;
  try {
    return fn();
  } finally {
    keepaliveDepth -= 1;
  }
}

const KEEPALIVE_MAX_BYTES = 60_000;
const encoder = typeof TextEncoder === 'undefined' ? undefined : new TextEncoder();

function canKeepalive(body: BodyInit | null | undefined): boolean {
  if (body == null) return true;
  if (typeof body === 'string') return (encoder ? encoder.encode(body).byteLength : body.length * 3) <= KEEPALIVE_MAX_BYTES;
  if (typeof Blob !== 'undefined' && body instanceof Blob) return body.size <= KEEPALIVE_MAX_BYTES;
  if (body instanceof ArrayBuffer || ArrayBuffer.isView(body)) return body.byteLength <= KEEPALIVE_MAX_BYTES;
  if (body instanceof URLSearchParams) {
    const text = body.toString();
    return (encoder ? encoder.encode(text).byteLength : text.length * 3) <= KEEPALIVE_MAX_BYTES;
  }
  return false;
}

export interface RequestOptions extends RequestInit {
  /** Long-running file transfers can supply their own AbortSignal and set 0 here. */
  timeoutMs?: number;
  /** Real bytes handed to the network; fetch cannot report this, so XHR is used. */
  onUploadProgress?: (loaded: number, total: number) => void;
}

/** Same boundary as fetch (headers, session abort, error shape), via XHR for upload progress. */
function uploadRequest(url: string, init: RequestInit, headers: Headers, signal: AbortSignal,
  onUploadProgress: (loaded: number, total: number) => void): Promise<Response> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    let settled = false;
    const fail = () => {
      if (settled) return;
      settled = true;
      signal.removeEventListener('abort', abort);
      if (signal.aborted && signal.reason?.name === 'AbortError') reject(signal.reason);
      else reject(new ApiError(0, 'サーバーに接続できません。接続を確かめてください。', 'connection_error'));
    };
    xhr.open(init.method ?? 'GET', url);
    xhr.withCredentials = true;
    headers.forEach((value, key) => xhr.setRequestHeader(key, value));
    xhr.upload.onprogress = event => {
      if (event.lengthComputable) onUploadProgress(event.loaded, event.total);
    };
    xhr.onload = () => {
      if (settled) return;
      // XHR follows redirects; a different final path is not the API reply.
      if (xhr.responseURL && new URL(xhr.responseURL).pathname !== new URL(url, location.origin).pathname) {
        fail();
        return;
      }
      settled = true;
      signal.removeEventListener('abort', abort);
      resolve(new Response(xhr.status === 204 || xhr.status === 205 ? null : xhr.responseText,
        { status: xhr.status, statusText: xhr.statusText }));
    };
    xhr.onerror = fail;
    xhr.onabort = fail;
    signal.addEventListener('abort', abort, { once: true });
    if (signal.aborted) { fail(); return; }
    xhr.send(init.body as XMLHttpRequestBodyInit | null);
  });
}

export async function request(path: string, options: RequestOptions = {}): Promise<Response> {
  // edition:personal begin personal
  if (import.meta.env.DEV && new URLSearchParams(location.search).get('fake')==='1') {
    const { demoResponse } = await import('./features/work/fake');
    return demoResponse(path,options.method);
  }
  // edition:personal end personal
  const {timeoutMs = 45_000, onUploadProgress, ...init} = options;
  const headers = new Headers(init.headers);
  // File names and search terms must never enter a request URL or access log.
  const split = path.indexOf('?');
  if (split !== -1 && /^\/api\/(?:explorer\/|filer\/|projects\/[^/]+\/files(?:\/|$)|storage\/roots\/[^/]+\/|remote-servers\/[^/]+\/workspace\/|migemo$)/.test(path.slice(0,split))) {
    const params = new URLSearchParams(path.slice(split + 1));
    if (params.has('path') || params.has('folder_path') || params.has('root') || params.has('q')) {
      headers.set('X-AoiTalk-Files', params.toString());
      path = path.slice(0,split);
    }
  }
  const url = apiUrl(path);
  headers.set('X-AoiTalk-Client', 'workspace');
  const signals = [session.signal];
  if (timeoutMs !== 0) signals.push(AbortSignal.timeout(timeoutMs));
  if (init.signal) signals.push(init.signal);
  const signal = AbortSignal.any(signals);
  const useKeepalive = (init.keepalive === true || keepaliveDepth > 0) && canKeepalive(init.body);
  let response: Response;
  try {
    response = onUploadProgress
      ? await uploadRequest(url, init, headers, signal, onUploadProgress)
      : await fetch(url, {
        ...init,
        headers,
        signal,
        cache: 'no-store',
        credentials: 'same-origin',
        redirect: 'error',
        mode: 'same-origin',
        ...(useKeepalive ? { keepalive: true } : { keepalive: false }),
      });
  } catch (reason) {
    if (reason instanceof ApiError) throw reason;
    if (signal.aborted && signal.reason?.name === 'AbortError') throw signal.reason;
    if (reason && typeof reason === 'object' && 'name' in reason && (reason as { name?: unknown }).name === 'AbortError') {
      throw reason;
    }
    throw new ApiError(0, 'サーバーに接続できません。接続を確かめてください。', 'connection_error');
  }
  signal.throwIfAborted();
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    signal.throwIfAborted();
    if (response.status === 401 && !path.startsWith('/api/auth/') && path !== '/api/v2/session') {
      window.dispatchEvent(new Event(sessionExpired));
    }
    const description = data?.error?.message ?? data?.detail?.message ?? data?.detail?.detail ?? data?.detail;
    const code = data?.error?.code ?? data?.detail?.code;
    throw new ApiError(response.status, typeof description === 'string' && description
      ? description : '処理に失敗しました。最新の状態を確認してください。', typeof code === 'string' ? code : '',
      Number.isSafeInteger(data?.received) ? data.received : undefined);
  }
  return response;
}

export async function api<T = unknown>(path: string, init: RequestOptions = {}): Promise<T> {
  const identity = session.signal;
  const response = await request(path, init);
  if (response.status === 204 || response.status === 205) return undefined as T;
  const value = await response.json().catch(() => {
    throw new ApiError(502, 'サーバーの応答を読み取れません。最新の状態を確認してください。', 'invalid_response');
  });
  identity.throwIfAborted();
  init.signal?.throwIfAborted();
  return value as T;
}
