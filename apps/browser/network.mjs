// Chromium owns cookies. Only method and destination cross the authorization boundary.
// Pin the TCP peer to the inspected DNS answer, while TLS verifies the original host.
import { request as http } from 'node:http';
import { request as https } from 'node:https';
import { isIP } from 'node:net';

export function approvedUrl(value, origin) {
  const url = new URL(value);
  return url.origin === origin && !url.username && !url.password &&
    (url.protocol === 'https:' ||
      (url.protocol === 'http:' && url.hostname === '127.0.0.1'));
}

// A read-only navigation may follow a public link to a new origin; the
// host still vets the destination (public HTTPS, privacy gateway, pinned
// DNS) before any grant. Writes and subresources stay confined.
export function readableUrl(value) {
  const url = new URL(value);
  return !url.username && !url.password &&
    (url.protocol === 'https:' ||
      (url.protocol === 'http:' && url.hostname === '127.0.0.1'));
}

async function dispatch(request, address, signal) {
  const url = new URL(request.url());
  if (!isIP(address)) throw new Error('invalid network grant');
  const headers = await request.allHeaders();
  headers.host = url.host;
  headers['accept-encoding'] = 'identity';
  delete headers['proxy-authorization'];
  delete headers['proxy-connection'];
  const secure = url.protocol === 'https:';
  const tlsName = url.hostname.replace(/^\[|\]$/g, '');
  if (!secure && address !== '127.0.0.1') throw new Error('invalid network grant');
  if (isIP(tlsName) && address !== tlsName) throw new Error('unexpected peer');
  const response = await new Promise((resolve, reject) => {
    const pending = (secure ? https : http)({
      hostname: address, port: Number(url.port || (secure ? 443 : 80)),
      path: url.pathname + url.search, method: request.method(), headers, signal,
      ...(secure && !isIP(tlsName) && { servername: tlsName }),
      agent: false, timeout: 10_000,
    }, resolve);
    pending.on('error', reject);
    pending.on('timeout', () => pending.destroy(new Error('network timeout')));
    pending.end(request.postDataBuffer() ?? undefined);
  });
  const chunks = [];
  let bytes = 0;
  for await (const chunk of response) {
    bytes += chunk.length;
    if (bytes > 16 * 1024 * 1024) throw new Error('browser response exceeds limit');
    chunks.push(chunk);
  }
  const outgoing = {};
  for (const [key, value] of Object.entries(response.headers)) {
    if (value === undefined || ['connection', 'transfer-encoding', 'keep-alive', 'content-length'].includes(key)) continue;
    outgoing[key] = Array.isArray(value) ? value.join('\n') : value;
  }
  return { status: response.statusCode, headers: outgoing, body: Buffer.concat(chunks) };
}

const DEBUG = process.env.AOI_BROWSER_DEBUG === '1';
const debug = (...args) => { if (DEBUG) console.error('[managed-browser]', ...args); };

export async function confine(context, origin, authorize, abort, manualLogin) {
  const state = { blocked: false, login: false, origin, origins: new Set([origin]), redirects: 0 };
  await context.routeWebSocket('**/*', socket => socket.close());
  await context.route('**/*', async route => {
    const request = route.request();
    const method = request.method();
    const read = ['GET', 'HEAD'].includes(method);
    const deny = async (why = 'policy') => {
      debug('deny', why, method, 'nav=' + request.isNavigationRequest(),
        (() => { try { return new URL(request.url()).origin; } catch { return 'invalid'; } })());
      if (!read || request.isNavigationRequest()) {
        state.blocked = true;
        abort.abort();
      }
      await route.abort('blockedbyclient').catch(() => {});
    };
    const navigation = request.isNavigationRequest();
    const crossOriginRead = !manualLogin && read && navigation && readableUrl(request.url());
    if ((!approvedUrl(request.url(), manualLogin ? origin : state.origin) && !crossOriginRead) ||
        (!read && !(manualLogin && method === 'POST'))) return deny('origin-or-method');
    try {
      abort.signal.throwIfAborted();
      // Manual login never sends an auth URL (including its query) or body to the model.
      const grant = await authorize({
        kind: 'network', method, navigation,
        url: manualLogin ? origin + '/' : request.url(),
      });
      if (navigation && !manualLogin) {
        state.origin = new URL(request.url()).origin;
        state.origins.add(state.origin);
      }
      abort.signal.throwIfAborted();
      const response = await dispatch(request, grant.address, abort.signal);
      const location = response.headers.location;
      if (response.status >= 300 && response.status < 400 && location) {
        const target = new URL(location, request.url());
        if (!approvedUrl(target, state.origin) &&
            !(read && navigation && !manualLogin && readableUrl(target))) return deny('redirect');
        if (read && navigation && !manualLogin) {
          // Chromium resolves a fulfilled redirect's host itself, but DNS
          // is deliberately unusable here (pinned dispatch only), so the
          // navigation dies with ERR_NAME_NOT_RESOLVED before interception
          // when the host authorization round-trip loses the race. Hand
          // the browser a same-document script redirect instead: the next
          // navigation is intercepted and authorized like a link click,
          // and the final URL stays exact.
          if (++state.redirects > 10) return deny('redirect-loop');
          debug('script-redirect', response.status, target.origin);
          const headers = { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' };
          if (response.headers['set-cookie']) headers['set-cookie'] = response.headers['set-cookie'];
          await route.fulfill({
            status: 200, headers,
            body: '<!doctype html><script>location.replace(' +
              JSON.stringify(target.href).replace(/</g, '\\u003c') + ')</script>',
          });
          return;
        }
      }
      debug('fulfill', response.status, method, 'nav=' + navigation, new URL(request.url()).origin);
      if (!manualLogin && request.isNavigationRequest() && response.status === 401) {
        state.login = true;
        abort.abort();
      }
      await route.fulfill(response);
    } catch (error) {
      debug('route-error', error?.name, String(error?.message ?? '').slice(0, 160));
      await deny('error');
    }
  });
  return state;
}
