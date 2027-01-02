import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import { chromium } from 'playwright';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const worker = fileURLToPath(new URL('../worker.mjs', import.meta.url));

async function run(profile, origin, path, script, status = 'done', extraOrigins = [], cdpEndpoint = null) {
  const env = {};
  for (const key of ['PATH', 'SYSTEMROOT', 'WINDIR', 'PROGRAMDATA', 'TEMP', 'TMP', 'TMPDIR', 'USERPROFILE',
    'HOME', 'LOCALAPPDATA', 'PLAYWRIGHT_BROWSERS_PATH']) {
    if (process.env[key]) env[key] = process.env[key];
  }
  const child = spawn(process.execPath, [worker], {
    windowsHide: true, env, stdio: ['pipe', 'pipe', 'inherit'], timeout: 30_000,
  });
  const exited = once(child, 'exit');
  const send = message => child.stdin.write(JSON.stringify(message) + '\n');
  const started = performance.now();
  try {
    send({ profile, origin, ...(cdpEndpoint ? { cdp_endpoint: cdpEndpoint } : {}),
      task: { goal: 'Find "violet"', start_url: origin + path,
      max_seconds: 15, max_steps: 5, allow_search: true } });
    let count = 0;
    let serial = 0;
    let result;
    for await (const line of createInterface({ input: child.stdout })) {
      const message = JSON.parse(line);
      if (message.type === 'phase') continue;
      if (message.type === 'result') {
        result = message.result;
        break;
      }
      assert.equal(message.id, ++serial);
      if (message.type === 'authorize') {
        assert.ok([origin, ...extraOrigins].includes(new URL(message.input.url).origin));
        assert.equal(message.input.method, 'GET');
        send({ id: serial, answer: { address: '127.0.0.1' } });
        continue;
      }
      const { questions, state } = message.input;
      assert.equal(message.type, 'ask');
      count++;
      assert.ok([origin, ...extraOrigins].includes(new URL(state.current_page.url).origin));
      assert.equal(line.includes('fixture-secret'), false);
      const choice = script[count - 1];
      const options = Object.keys(questions.action.criteria);
      assert.ok(options.includes(choice), `Expected ${choice} in ${options}`);
      const probabilities = Object.fromEntries(options.map(key => [key, Number(key === choice)]));
      send({ id: serial, answer: {
        answers: { action: { type: 'choice', choice, probabilities },
          goal_done: { type: 'noul', noul: 0 }, stuck: { type: 'noul', noul: 0 } },
        usage: { input_tokens: 1, output_tokens: 1 }, model: 'local-fixture',
      } });
    }
    child.stdin.end();
    const [code] = await exited;
    assert.equal(code, 0);
    assert.equal(count, script.length);
    assert.equal(result.usage.jev_calls, count);
    if (status === 'done') assert.equal(result.failed_actions, 0);
    assert.equal(result.status, status);
    return { ...result, wall: Math.round(performance.now() - started) };
  } finally {
    child.stdin.end();
    if (child.exitCode === null) child.kill();
    await exited;
  }
}

test('Jev runs search + click, preserves only the same owner’s session and blocks other origins', async t => {
  const base = await mkdtemp(join(tmpdir(), 'aoitalk-browser-'));
  t.after(() => rm(base, { recursive: true, force: true, maxRetries: 4 }));
  let foreignRequests = 0;
  let writes = 0;
  const external = createServer((_req, res) => {
    foreignRequests++;
    res.end('external');
  });
  external.listen(0, '127.0.0.1');
  await once(external, 'listening');
  t.after(() => external.close());
  const otherOrigin = 'http://127.0.0.1:' + external.address().port;
  const app = createServer((req, res) => {
    res.setHeader('Content-Type', 'text/html; charset=utf-8');
    const signedIn = req.headers.cookie === 'fixture=fixture-secret';
    if (req.method === 'POST') writes++;
    if (req.url === '/login') {
      res.end('<input type="password" value="fixture-secret">');
    } else if (req.url === '/write') {
      res.end("<button onclick=\"fetch('/write', {method:'POST'})\">Send</button>");
    } else if (req.url === '/start') {
      res.setHeader('Set-Cookie', 'fixture=fixture-secret; Max-Age=600; Path=/; HttpOnly; SameSite=Lax');
      res.end('<form action="/lookup"><label>Search<input type="search" name="q"></label></form>');
    } else if (req.url === '/lookup?q=violet' && signedIn) {
      res.end('<a href="/member">Open member page</a>');
    } else if (req.url === '/redirect') {
      res.writeHead(302, { location: otherOrigin + '/bad' });
      res.end();
    } else if (req.url === '/member' && signedIn) {
      res.end(`<p>Member Violet</p><img src="/redirect"><img src="${otherOrigin}/bad">`);
    } else {
      res.end('Guest');
    }
  });
  app.listen(0, '127.0.0.1');
  await once(app, 'listening');
  t.after(() => app.close());
  const origin = 'http://127.0.0.1:' + app.address().port;
  const owner = join(base, 'owner');
  const first = await run(owner, origin, '/start', ['search_e1', 'click_e1', 'done']);
  assert.equal(first.actions, 2);
  assert.match(first.text, /Member Violet/);
  const second = await run(owner, origin, '/member', ['done']);
  assert.match(second.text, /Member Violet/);
  const other = await run(join(base, 'other'), origin, '/member', ['done']);
  assert.equal(other.text, 'Guest');
  const blocked = await run(owner, origin, '/write', ['click_e1'], 'blocked');
  assert.equal(blocked.text, null);
  const login = await run(owner, origin, '/login', [], 'login_required');
  assert.equal(login.text, null);
  assert.equal(writes, 0);
  assert.equal(foreignRequests, 0);
  // Following a public link to another origin is read-only navigation:
  // the target page loads, but its cross-origin subresource stays blocked.
  const linked = createServer((req, res) => {
    res.setHeader('Content-Type', 'text/html; charset=utf-8');
    if (req.url === '/home') res.end('<a href="/jump">More information...</a>');
    else if (req.url === '/jump') { res.writeHead(302, { location: otherOrigin + '/landing' }); res.end(); }
    else res.end('Guest');
  });
  linked.listen(0, '127.0.0.1');
  await once(linked, 'listening');
  t.after(() => linked.close());
  const linkedOrigin = 'http://127.0.0.1:' + linked.address().port;
  const crossed = await run(join(base, 'crossed'), linkedOrigin, '/home',
    ['click_e1', 'done'], 'done', [otherOrigin]);
  assert.match(crossed.text, /external/);
  t.diagnostic(`wall ms ${[first, second, other].map(r => r.wall)}, Jev ms ${[first, second, other].map(r => r.elapsed_ms)}, fixture calls ${[first, second, other].map(r => r.usage.jev_calls)}`);
});

async function freePort() {
  const probe = createServer();
  probe.listen(0, '127.0.0.1');
  await once(probe, 'listening');
  const port = probe.address().port;
  await new Promise(resolve => probe.close(resolve));
  return port;
}

test('Jev navigate runs on a Page supplied over standard CDP, across reconnects', async t => {
  const base = await mkdtemp(join(tmpdir(), 'aoitalk-browser-cdp-'));
  t.after(() => rm(base, { recursive: true, force: true, maxRetries: 4 }));
  const app = createServer((req, res) => {
    res.setHeader('Content-Type', 'text/html; charset=utf-8');
    const signedIn = req.headers.cookie === 'fixture=fixture-secret';
    if (req.url === '/start') {
      res.setHeader('Set-Cookie', 'fixture=fixture-secret; Max-Age=600; Path=/; HttpOnly; SameSite=Lax');
      res.end('<form action="/lookup"><label>Search<input type="search" name="q"></label></form>');
    } else if (req.url === '/lookup?q=violet' && signedIn) {
      res.end('<a href="/member">Open member page</a>');
    } else if (req.url === '/member' && signedIn) {
      res.end('<p>Member Violet</p>');
    } else {
      res.end('Guest');
    }
  });
  app.listen(0, '127.0.0.1');
  await once(app, 'listening');
  t.after(() => app.close());
  const origin = 'http://127.0.0.1:' + app.address().port;

  // Two independent stock Chromium processes expose standard CDP HTTP
  // endpoints, standing in for two isolated external profiles. The worker
  // must connect over CDP (not launch its own persistent context), run the
  // Jev loop on their Pages, and survive disconnect/reconnect: closing the
  // worker's CDP client must not kill the external browser or its session.
  const launched = [];
  t.after(async () => {
    for (const browser of launched) await browser.close().catch(() => {});
  });
  async function cdpBrowser() {
    const port = await freePort();
    const browser = await chromium.launch({
      channel: 'chromium', headless: true,
      args: [`--remote-debugging-port=${port}`, '--remote-debugging-address=127.0.0.1'],
    });
    launched.push(browser);
    return `http://127.0.0.1:${port}`;
  }
  const endpointA = await cdpBrowser();
  const endpointB = await cdpBrowser();

  const first = await run(join(base, 'unused-profile'), origin, '/start',
    ['search_e1', 'click_e1', 'done'], 'done', [], endpointA);
  assert.match(first.text, /Member Violet/);

  // Reconnect to the same external browser, but never reuse the previous task's context.
  const second = await run(join(base, 'unused-profile'), origin, '/member',
    ['done'], 'done', [], endpointA);
  assert.equal(second.text, 'Guest');

  // A different external browser/profile stays a guest: sessions are isolated.
  const other = await run(join(base, 'unused-profile'), origin, '/member',
    ['done'], 'done', [], endpointB);
  assert.equal(other.text, 'Guest');
});
