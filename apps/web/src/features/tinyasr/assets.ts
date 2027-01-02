import { request } from '../../platform';

// Official browser build and Japanese model, as scripts/prepare_tinyasr.py puts them on the AoiTalk PC.
// The digests are checked here too: a different WASM is never executed.
const digests = {
  'tinyasr.wasm': 'feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7',
  'silero_vad.onnx.gz': '4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13',
  'ja.tzf.gz': 'a45ae9ceefd835f445129186d305162ee40a2c7603b2c8bd762e4a51cbb303d7',
};
const store = 'aoitalk-tinyasr';

async function load(name: keyof typeof digests): Promise<ArrayBuffer> {
  const path = '/api/mobile-voice/tinyasr/' + name;
  const key = `${path}?sha256=${digests[name]}`;
  const kept = await caches.open(store).catch(() => undefined);
  const found = await kept?.match(key);
  const bytes = await (found ?? await request(path, { timeoutMs: 0 })).arrayBuffer();
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  if (Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('') !== digests[name]) {
    await kept?.delete(key);
    throw new Error(name);
  }
  // Without room to keep it, the next page downloads it again.
  if (!found) await kept?.put(key, new Response(bytes)).catch(() => {});
  return bytes;
}

export async function loadAssets() {
  const [wasm, vad, model] = await Promise.all([
    load('tinyasr.wasm'), load('silero_vad.onnx.gz'), load('ja.tzf.gz'),
  ]);
  return { wasm, vad, model };
}
