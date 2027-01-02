import { DurableObject } from 'cloudflare:workers';
import { Workspace } from '@cloudflare/computer';
import { createGitClient } from '@cloudflare/computer/git';
import { CodemodeBackend } from '@cloudflare/computer/backends/codemode';

const utf8 = new TextEncoder();
const maxFile = 256 * 1024;
const digest = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)),
  b => b.toString(16).padStart(2, '0')).join('');
const hash = /^[a-f0-9]{64}$/;
const invalid = () => { throw new Error('invalid'); };
const codeEnabled = env => !!env.LOADER && env.ALLOW_CODE === '1';
const publishEnabled = env => !!env.PUBLIC_FILES && /^https:\/\/[a-z0-9.-]+$/.test(env.PUBLIC_ORIGIN);

function filePath(value) {
  if (typeof value !== 'string' || value.length > 240 || /[\\:\x00-\x1f]/.test(value) ||
      value.split('/').some(s => !s || s === '.' || s === '..' || s.toLowerCase() === '.git')) invalid();
  return '/' + value;
}

// The repository and its optional read credential are administrator bindings, never
// arguments to a tool. Even a modified git config cannot redirect the credential.
function gitTransport(env) {
  return async (input, init) => {
    const request = new Request(input, init);
    const base = env.GIT_REPOSITORY;
    if (!/^https:\/\/github\.com\/[\w-]+\/[\w.-]+\.git$/.test(base) || !(
      request.method === 'GET' && request.url === base + '/info/refs?service=git-upload-pack' ||
      request.method === 'POST' && request.url === base + '/git-upload-pack')) invalid();
    request.headers.delete('Authorization');
    if (env.GIT_READ_TOKEN) request.headers.set('Authorization', 'Basic ' + btoa('x-access-token:' + env.GIT_READ_TOKEN));
    const response = await fetch(request, { redirect: 'error', signal: AbortSignal.timeout(8000) });
    if (!response.ok) invalid();
    let size = 0;
    return new Response(response.body.pipeThrough(new TransformStream({ transform(chunk, out) {
      if ((size += chunk.byteLength) > 2 ** 22) invalid();
      out.enqueue(chunk);
    }})), response);
  };
}

export class Computer extends DurableObject {
  #busy = false;
  #workspace;

  async run(body) {
    if (this.#busy) return { error: 'busy' };
    this.#busy = true;
    try {
      const { seq, action } = body;
      const store = this.ctx.storage;
      // Every request including reconnect fences late delivery of older writes.
      if (!Number.isSafeInteger(seq) || seq <= (await store.get('seq') ?? 0)) return { error: 'stale' };
      await store.put('seq', seq);
      if (action === 'destroy') {
        this.#workspace = undefined;
        await store.deleteAll();
        await store.put('seq', seq);
        return { result: true };
      }
      if (store.sql.databaseSize > 32 * 1024 * 1024 && ['write','clone','commit','init','artifact','exec'].includes(action)) {
        return { error: 'storage_limit' };
      }
      this.#workspace ??= new Workspace({
        storage: store,
        git: createGitClient({ fetch: gitTransport(this.env) }),
        defaultGitIdentity: { name: 'AoiDots', email: 'aoidots@example.invalid' },
        backends: codeEnabled(this.env) ? [new CodemodeBackend({
          // The entire SQLite VFS belongs to one grant; Git and file paths start at /.
          loader: this.env.LOADER, root: '/', globalOutbound: null, access: 'read', onInterrupt: 'fail',
          defaultTimeoutMs: 3000, maxTimeoutMs: 3000, maxCpuMs: 50, maxCapabilityCalls: 32,
          maxStdioBytes: 16384, maxResultBytes: 16384, maxRetainedExecutions: 4,
        })] : [],
      });
      const result = await this.perform(body, this.#workspace);
      return { result, storage: store.sql.databaseSize };
    } catch (err) {
      return { error: ['ENOENT', 'EEXIST', 'ENOTDIR', 'EISDIR'].includes(err?.code) ? err.code : 'operation_failed' };
    } finally { this.#busy = false; }
  }

  async perform({ action, path, text, sha256, repository }, ws) {
    const fs = ws.fs, store = this.ctx.storage;
    const file = path ? filePath(path) : null;
    if (['read','write','delete','artifact','commit'].includes(action) && !file) invalid();
    if (['search','exec','write','commit'].includes(action) &&
        (typeof text !== 'string' || utf8.encode(text).length > maxFile)) invalid();
    switch (action) {
      case 'connect': return { code: codeEnabled(this.env), publish: publishEnabled(this.env),
        clone: repository != null && repository === this.env.GIT_REPOSITORY };
      case 'list': return (await fs.readdir(file || '/')).filter(f => f.name !== '.git').slice(0, 200);
      case 'search': return fs.grep(text, file || '/', { limit: 50, exclude: ['.git', '**/.git'] });
      case 'write': {
        const dir = file.slice(0, file.lastIndexOf('/'));
        if (dir) await fs.mkdir(dir, {recursive: true});
        await fs.writeFile(file, text);
        return { sha256: await digest(utf8.encode(text)) };
      }
      case 'read': case 'artifact': {
        const stat = await fs.stat(file);
        if (!stat.isFile || stat.size > maxFile) invalid();
        if (action === 'read') return fs.readFile(file, 'utf8');
        const bytes = await new Response(await fs.readFile(file)).bytes();
        const key = await digest(bytes);
        await store.put('artifact:' + key, bytes);
        return { sha256: key, size: bytes.length };
      }
      case 'download': case 'publish': {
        if (!hash.test(sha256)) invalid();
        const bytes = await store.get('artifact:' + sha256);
        if (!bytes || await digest(bytes) !== sha256) invalid();
        if (action === 'download') return { data: Buffer.from(bytes).toString('base64') };
        if (!publishEnabled(this.env)) invalid();
        await this.env.PUBLIC_FILES.put(sha256, bytes, { httpMetadata: {
          contentType: 'application/octet-stream', contentDisposition: 'attachment',
        }});
        return { url: this.env.PUBLIC_ORIGIN + '/' + sha256 };
      }
      case 'delete': await fs.rm(file, { recursive: false }); return true;
      case 'clone':
        if (!repository || repository !== this.env.GIT_REPOSITORY || (await fs.readdir('/')).length) invalid();
        await ws.git.clone({ url: repository, depth: 1, singleBranch: true, noTags: true }); return true;
      case 'init': await ws.git.init({dir: '/'}); return true;
      case 'status': return ws.git.status();
      case 'diff': return ws.git.diff();
      case 'log': return ws.git.log({depth: 10});
      case 'commit': await ws.git.add({ paths: [path] }); return ws.git.commit({ message: text });
      case 'exec': {
        if (!codeEnabled(this.env)) invalid();
        const handle = await ws.runtime.exec(text, { encoding: 'utf8', timeoutMs: 3000 });
        try {
          const { exitCode, stdout, stderr, value } = await handle.result();
          return { exitCode, stdout, stderr, value };
        } finally { handle[Symbol.dispose]?.(); }
      }
      default: invalid();
    }
  }
}

export default {
  async fetch(request, env) {
    const expected = utf8.encode('Bearer ' + env.COMPUTER_KEY);
    const actual = utf8.encode(request.headers.get('Authorization') || '');
    if (!env.COMPUTER_KEY || env.COMPUTER_KEY.length < 32 || actual.length !== expected.length ||
        !crypto.subtle.timingSafeEqual(expected, actual) || request.method !== 'POST' ||
        new URL(request.url).pathname !== '/v1/workspace') return new Response(null, { status: 404 });
    try {
      const length = Number(request.headers.get('content-length'));
      if (!length || length > 512 * 1024) invalid();
      const body = await request.json();
      if (!hash.test(body.workspace)) invalid();
      const result = await env.SPACES.getByName(body.workspace).run(body);
      const data = JSON.stringify(result);
      if (utf8.encode(data).length > 512 * 1024) return Response.json({error: 'output_limit'});
      return new Response(data, { headers: { 'content-type': 'application/json', 'cache-control': 'no-store' } });
    } catch { return Response.json({ error: 'request_failed' }, { status: 400 }); }
  },
};
