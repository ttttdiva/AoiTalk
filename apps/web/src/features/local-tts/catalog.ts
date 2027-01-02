/**
 * Pinned chibi-runtime@0.6.0 int4 model manifest and integrity verification.
 * Only chibi-tts (int4), chibi-yomi (int4), and words.tsv are ever downloaded.
 * ASR / LLM / mecari are intentionally excluded.
 */

export const CHIBI_RUNTIME_VERSION = '0.6.0' as const;

export const CHIBI_VOICES = ['yamato', 'mio'] as const;
export type ChibiVoice = (typeof CHIBI_VOICES)[number];

const VOICE_ID_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const MODEL_FILENAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}\.gguf$/;

export type ChibiBackendMode = 'auto' | 'simd';

export type ChibiModelAssetId = 'tts' | 'yomi' | 'words';

export interface ChibiModelAsset {
  readonly id: ChibiModelAssetId;
  readonly filename: string;
  readonly label: string;
  readonly size: number;
  readonly sha256: string;
  readonly url: string;
}

export const CHIBI_MODEL_ASSETS: readonly ChibiModelAsset[] = [
  {
    id: 'tts',
    filename: 'chibi-tts-int4.gguf',
    label: 'chibi-tts (int4)',
    size: 3_100_096,
    sha256: '1679d028b8a70e3fe5838b1b96be94ec3f97dd375dfd7122b038b9cdd1004fe2',
    url: 'https://huggingface.co/simulacra-inc/chibi-tts/resolve/f1d97065f3bd87586e2af41aef24e9acc8569c95/chibi-runtime/chibi-tts-int4.gguf',
  },
  {
    id: 'yomi',
    filename: 'chibi-yomi-int4.gguf',
    label: 'chibi-yomi (int4)',
    size: 6_764_960,
    sha256: 'a3257c28c7c8666c9918bcd59e9865098d94382af58bb515198816bade85a873',
    url: 'https://huggingface.co/simulacra-inc/chibi-yomi/resolve/d76d99c3c193db5bdd3086cb1723e80fb70749fd/chibi-runtime/chibi-yomi-int4.gguf',
  },
  {
    id: 'words',
    filename: 'words.tsv',
    label: 'chibi-yomi 英単語辞書 (words.tsv)',
    size: 193_974,
    sha256: '81fe65501b38d1428b8b23b721163d4cd80a2add9789f30fa1b66f799c0e5c3e',
    url: 'https://huggingface.co/simulacra-inc/chibi-yomi/resolve/d76d99c3c193db5bdd3086cb1723e80fb70749fd/words.tsv',
  },
] as const;

export const CHIBI_TOTAL_BYTES = CHIBI_MODEL_ASSETS.reduce((sum, asset) => sum + asset.size, 0);

export interface ChibiLocalTtsSettings {
  autoRead: boolean;
  voice: ChibiVoice;
  speed: number;
  backendMode: ChibiBackendMode;
}

export const DEFAULT_LOCAL_TTS_SETTINGS: ChibiLocalTtsSettings = {
  autoRead: false,
  voice: 'mio',
  speed: 1.0,
  backendMode: 'auto',
};

export function clampSpeed(value: number): number {
  if (!Number.isFinite(value)) return DEFAULT_LOCAL_TTS_SETTINGS.speed;
  return Math.round(Math.min(1.5, Math.max(0.7, value)) * 100) / 100;
}

export function normalizeVoice(value: unknown): ChibiVoice {
  return value === 'yamato' || value === 'mio' ? value : DEFAULT_LOCAL_TTS_SETTINGS.voice;
}

export function normalizeVoiceId(value: unknown, fallback: string = DEFAULT_LOCAL_TTS_SETTINGS.voice): string {
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (VOICE_ID_RE.test(trimmed)) return trimmed;
  }
  return fallback;
}

export function isSafeGgufFilename(value: unknown): value is string {
  return typeof value === 'string' && MODEL_FILENAME_RE.test(value) && !value.includes('..');
}

export function normalizeBackendMode(value: unknown): ChibiBackendMode {
  return value === 'simd' ? 'simd' : 'auto';
}

export function formatBytes(bytes: number): string {
  if (bytes >= 1_000_000) return `${(bytes / 1_000_000).toFixed(1)} MB`;
  if (bytes >= 1_000) return `${(bytes / 1_000).toFixed(1)} KB`;
  return `${bytes} B`;
}

const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

function sha256FallbackHex(bytes: Uint8Array): string {
  const bitLen = bytes.byteLength * 8;
  const paddedLen = (((bytes.byteLength + 9 + 63) >> 6) << 6);
  const padded = new Uint8Array(paddedLen);
  padded.set(bytes);
  padded[bytes.byteLength] = 0x80;
  const dv = new DataView(padded.buffer);
  dv.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false);
  dv.setUint32(paddedLen - 4, bitLen >>> 0, false);

  let h0 = 0x6a09e667;
  let h1 = 0xbb67ae85;
  let h2 = 0x3c6ef372;
  let h3 = 0xa54ff53a;
  let h4 = 0x510e527f;
  let h5 = 0x9b05688c;
  let h6 = 0x1f83d9ab;
  let h7 = 0x5be0cd19;
  const w = new Uint32Array(64);

  for (let off = 0; off < paddedLen; off += 64) {
    for (let i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = ((w[i - 15]! >>> 7) | (w[i - 15]! << 25)) ^ ((w[i - 15]! >>> 18) | (w[i - 15]! << 14)) ^ (w[i - 15]! >>> 3);
      const s1 = ((w[i - 2]! >>> 17) | (w[i - 2]! << 15)) ^ ((w[i - 2]! >>> 19) | (w[i - 2]! << 13)) ^ (w[i - 2]! >>> 10);
      w[i] = (w[i - 16]! + s0 + w[i - 7]! + s1) >>> 0;
    }
    let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
    for (let i = 0; i < 64; i++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ (~e & g);
      const temp1 = (h + S1 + ch + SHA256_K[i]! + w[i]!) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + temp1) >>> 0;
      d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
    }
    h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
  }

  return [h0, h1, h2, h3, h4, h5, h6, h7]
    .map(v => v.toString(16).padStart(8, '0'))
    .join('');
}

export async function sha256Hex(bytes: Uint8Array): Promise<string> {
  if (typeof crypto !== 'undefined' && crypto.subtle) {
    const copy = new Uint8Array(bytes.byteLength);
    copy.set(bytes);
    const digest = await crypto.subtle.digest('SHA-256', copy.buffer);
    const view = new Uint8Array(digest);
    let hex = '';
    for (let i = 0; i < view.length; i++) {
      hex += view[i]!.toString(16).padStart(2, '0');
    }
    return hex;
  }
  return sha256FallbackHex(bytes);
}

export type VerifyAssetResult =
  | { ok: true; sha256: string }
  | { ok: false; reason: string };

export async function verifyModelAsset(
  asset: Pick<ChibiModelAsset, 'filename' | 'size' | 'sha256'>,
  bytes: Uint8Array,
): Promise<VerifyAssetResult> {
  if (bytes.byteLength !== asset.size) {
    return {
      ok: false,
      reason: `${asset.filename}: サイズ不一致 (期待 ${asset.size}B / 実測 ${bytes.byteLength}B)`,
    };
  }
  const actual = await sha256Hex(bytes);
  if (actual !== asset.sha256.toLowerCase()) {
    return {
      ok: false,
      reason: `${asset.filename}: SHA-256 不一致 (期待 ${asset.sha256} / 実測 ${actual})`,
    };
  }
  return { ok: true, sha256: actual };
}

/**
 * Probe whether the current JS/WASM runtime supports WebAssembly relaxed SIMD
 * using the same i8x16.relaxed_swizzle check as chibi-runtime@0.6.0.
 */
export function detectRelaxedSimd(): boolean {
  try {
    return WebAssembly.validate(
      new Uint8Array([
        0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 96, 0, 1, 123, 3, 2, 1, 0, 10, 15, 1, 13, 0,
        65, 1, 253, 15, 65, 2, 253, 15, 253, 128, 2, 11,
      ]),
    );
  } catch {
    return false;
  }
}
