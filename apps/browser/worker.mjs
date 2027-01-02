// One task per process. The caller owns profile choice, authorization and model spending.
import { lstatSync, statSync } from 'node:fs';
import { isAbsolute, join, relative, sep } from 'node:path';
import { createInterface } from 'node:readline';
import { approvedUrl, confine, readableUrl } from './network.mjs';

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
const requests = lines[Symbol.asyncIterator]();
const send = (message) => process.stdout.write(JSON.stringify(message) + '\n');
let phase = 'bootstrap';
function enter(next) {
  phase = next;
  send({ type: 'phase', phase });
}

// Flush exactly the terminal frame. A lingering Playwright transport handle
// must not turn an already confirmed close into a host-side wait timeout.
let finishing = false;
function finish(message, code) {
  if (finishing) return;
  finishing = true;
  process.stdout.write(JSON.stringify(message) + '\n', () => process.exit(code));
}

async function receive() {
  const { done, value } = await requests.next();
  if (done) throw new Error('host disconnected');
  return JSON.parse(value);
}

// Subresources may load concurrently with a judgment. Keep the host protocol ordered.
function exchange(abort) {
  let pending = Promise.resolve();
  let sequence = 0;
  return (type, input) => {
    const ticket = pending.then(async () => {
      abort.signal.throwIfAborted();
      const id = ++sequence;
      send({ type, id, input });
      const reply = await receive();
      if (reply.id !== id || !reply.answer) throw new Error('authorization refused');
      return reply.answer;
    });
    pending = ticket.then(() => {}, () => abort.abort());
    return ticket;
  };
}

async function manual(context, page, task) {
  const started = performance.now();
  await page.goto(task.start_url, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  // Only the account owner handles login. No DOM inspection, automatic input,
  // credential extraction, screenshots or model judgment on this execution path.
  await context.waitForEvent('close', { timeout: task.max_seconds * 1000 });
  return {
    status: 'login_window_closed', actions: 0, failed_actions: 0, text: null,
    elapsed_ms: Math.round(performance.now() - started), degraded: false, url_matched: false,
    usage: { jev_calls: 0, input_tokens: 0, output_tokens: 0, est_cost_usd: 0 },
  };
}

let confirmedClosed = false;
let attempted = false;

function validateCdpEndpoint(raw) {
  if (typeof raw !== 'string' || !raw || raw.length > 512) {
    throw new Error('invalid cdp endpoint');
  }
  const parsed = new URL(raw);
  const host = (parsed.hostname || '').toLowerCase();
  const port = Number(parsed.port);
  if (
    !['127.0.0.1', '::1', '[::1]'].includes(host)
    || !Number.isInteger(port)
    || port < 1
    || port > 65535
    || port === 9222
    || parsed.username
    || parsed.password
    || parsed.search
    || parsed.hash
  ) {
    throw new Error('invalid cdp endpoint');
  }
  if (parsed.protocol === 'ws:') {
    if (!/^\/devtools\/browser(?:\/[A-Za-z0-9][A-Za-z0-9._~-]{0,127})?$/.test(parsed.pathname)) {
      throw new Error('invalid cdp endpoint');
    }
    return parsed.href;
  }
  if (parsed.protocol === 'http:') {
    if (parsed.pathname !== '/' && parsed.pathname !== '') {
      throw new Error('invalid cdp endpoint');
    }
    return parsed.origin;
  }
  throw new Error('invalid cdp endpoint');
}

function checkChromium(executable) {
  // Only the setup-owned tree must be physical. Shared installs retain
  // Playwright's own path semantics (including PLAYWRIGHT_BROWSERS_PATH=0).
  if (process.env.AOITALK_MANAGED_CACHE === '1') {
    let path = process.env.PLAYWRIGHT_BROWSERS_PATH;
    const suffix = relative(path, executable);
    if (isAbsolute(suffix) || suffix.split(sep).includes('..')) {
      throw Object.assign(new Error(), { code: 'EACCES' });
    }
    for (const part of suffix.split(sep)) {
      path = join(path, part);
      if (lstatSync(path).isSymbolicLink()) throw Object.assign(new Error(), { code: 'EACCES' });
    }
  }
  if (!statSync(executable).isFile()) throw Object.assign(new Error(), { code: 'ENOENT' });
}

async function execute({ profile, task, origin, cdp_endpoint }) {
  enter('validate');
  if (!approvedUrl(task.start_url, origin)) throw new Error('origin mismatch');
  enter('dependencies');
  const { chromium } = await import('playwright');
  const { navigate } = await import('@jkudish/jev-browser');
  if (!chromium || typeof navigate !== 'function') throw new Error('invalid dependency');
  const login = task.login_only === true;
  let browser = null;
  let context;
  if (cdp_endpoint) {
    enter('validate');
    if (login) throw new Error('invalid cdp login');
    const endpoint = validateCdpEndpoint(cdp_endpoint);
    // Only a rejected connect call (before any context, page or action) is retryable.
    enter('connect');
    attempted = true;
    try {
      browser = await chromium.connectOverCDP(endpoint, { timeout: 15_000 });
    } catch (error) {
      // Authentication, protocol and policy errors cannot be classified as ordinary
      // connectivity failures; preserve the uncertain failure rather than retry.
      if (!(error?.name === 'TimeoutError' || ['ECONNREFUSED', 'ETIMEDOUT'].includes(error?.code)
        || /\bconnect ECONNREFUSED\b/.test(String(error?.message ?? '')))) throw error;
      return {
        status: 'cdp_connect_failed', actions: 0, failed_actions: 0, text: null,
        elapsed_ms: 0, degraded: false, url_matched: false,
        usage: { jev_calls: 0, input_tokens: 0, output_tokens: 0, est_cost_usd: 0 },
      };
    }
    enter('context');
    try {
      // Never operate in an existing/default profile context or inherited tabs.
      context = await browser.newContext({
        serviceWorkers: 'block',
        acceptDownloads: false,
        viewport: { width: 1280, height: 800 },
      });
    } catch (error) {
      await browser.close().catch(() => {});
      throw error;
    }
  } else {
    checkChromium(chromium.executablePath());
    enter('launch');
    attempted = true;
    context = await chromium.launchPersistentContext(profile, {
      channel: 'chromium',
      chromiumSandbox: true,
      headless: !login,
      serviceWorkers: 'block',
      acceptDownloads: false,
      timeout: 15_000,
      viewport: { width: 1280, height: 800 },
      // The only network adapter below uses approved pinned connections.
      args: ['--host-resolver-rules=MAP * ~NOTFOUND', '--disable-quic'],
    });
  }
  const abort = new AbortController();
  // Playwright can return immediately on a second close while the first
  // is still pending. Only the original promise confirms profile shutdown.
  let closing;
  const closeProfile = () => closing ??= (async () => {
    try { await context.close(); }
    finally { if (browser) await browser.close(); }
  })();
  const disconnect = () => {
    abort.abort();
    // A planner may never resume after the host rejects a request. Shutdown
    // belongs to the context, not to the navigation promise.
    enter('close');
    void closeProfile().then(
      () => finish({ type: 'failure', phase: 'close', cause: 'failed' }, 73),
      () => finish({ type: 'failure', phase: 'close', cause: 'failed' }, 1),
    );
  };
  lines.once('close', disconnect);
  try {
    if (lines.closed) throw new Error('host disconnected');
    context.setDefaultTimeout(8000);
    const relay = exchange(abort);
    enter('confine');
    const state = await confine(context, origin, input => relay('authorize', input), abort, login);
    enter('page');
    const page = browser ? await context.newPage() : (context.pages()[0] ?? await context.newPage());
    enter('navigate');
    if (login) return await manual(context, page, task);
    const transport = {
      name: 'aoitalk',
      async ask({ state: snapshot, questions, model, signal }) {
        signal.throwIfAborted();
        const currentUrl = snapshot?.current_page?.url;
        if (currentUrl && !(readableUrl(currentUrl) && state.origins.has(new URL(currentUrl).origin))) {
          throw new Error('unexpected origin');
        }
        // Authentication boundary only. The upstream library owns recognition,
        // candidate selection, input generation, actions and loop recovery.
        for (const tab of context.pages()) {
          if (await tab.locator('input[type=password]:visible, input[autocomplete=one-time-code]:visible').count()) {
            state.login = true;
            abort.abort();
            throw new Error('authentication required');
          }
        }
        signal.throwIfAborted();
        const reply = await relay('ask', { state: snapshot, questions, model });
        signal.throwIfAborted();
        return reply;
      },
    };
    const result = await navigate({
      page, task: task.goal, startUrl: task.start_url, transport,
      maxSteps: task.max_steps, maxSeconds: task.max_seconds,
      allowTyping: task.allow_search, screenshot: 'none', format: 'text', maxChars: 8192,
    }, abort.signal);
    const allowed = !state.blocked && !state.login && result.final_url && readableUrl(result.final_url) &&
      state.origins.has(new URL(result.final_url).origin);
    return {
      status: state.login ? 'login_required' : state.blocked ? 'blocked' : result.status,
      actions: result.steps.filter(step => step.executed_action !== null).length,
      failed_actions: result.steps.filter(step => step.action_error).length,
      usage: result.usage,
      elapsed_ms: result.elapsed_ms,
      degraded: result.degraded,
      url_matched: !!(allowed && task.completion_url && new URL(result.final_url).href === new URL(task.completion_url).href),
      text: allowed ? result.page?.content ?? null : null,
      final_origin: result.final_url ? new URL(result.final_url).origin : null,
      final_url: allowed ? result.final_url : null,
    };
  } finally {
    lines.off('close', disconnect);
    abort.abort();
    const previous = phase;
    enter('close');
    await closeProfile();
    confirmedClosed = true;
    phase = previous;
  }
}

try {
  const result = await execute(await receive());
  finish({ type: 'result', result }, 0);
} catch (error) {
  // 74 is positive non-dispatch evidence only before *attempting* launch/connect.
  // A rejected launch may already have spawned a child.
  const cause = error?.name === 'TimeoutError' ? 'timeout'
    : ['ERR_MODULE_NOT_FOUND', 'MODULE_NOT_FOUND'].includes(error?.code) ? 'missing_module'
    : ['EACCES', 'EPERM'].includes(error?.code) ? 'access'
    : error?.code === 'ENOENT' ? 'missing_file' : 'failed';
  finish({ type: 'failure', phase, cause }, confirmedClosed ? 73 : attempted ? 1 : 74);
} finally {
  lines.close();
  process.stdin.unref?.();
}
