// Local-only entry point for tests/test_cloud_workspace.py. No dev vars or remote bindings.
import { unstable_dev } from 'wrangler';
import { randomBytes } from 'node:crypto';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { fileURLToPath } from 'node:url';

const key = randomBytes(32).toString('hex');
const local = await unstable_dev('worker.js', {
  env: 'fixture', logLevel: 'error', local: true, ip: '127.0.0.1', port: 0, persist: false, inspect: false,
  vars: { COMPUTER_KEY: key, ALLOW_CODE: '1' }, envFiles: [],
  experimental: { forceLocal: true, disableDevRegistry: true, watch: false, disableExperimentalWarning: true },
});
try {
  const child = spawn(process.argv[2] || 'python', ['-m', 'pytest', '-q', 'tests/test_cloud_workspace.py', '--tb=short', '--disable-warnings'], {
    cwd: fileURLToPath(new URL('../../', import.meta.url)), stdio: 'inherit', timeout: 65000,
    env: { ...process.env, LOCAL_WORKER_PORT: String(local.port), LOCAL_WORKER_KEY: key },
  });
  const [status] = await once(child, 'exit');
  process.exitCode = status ?? 1;
} finally { await local.stop(); }
