import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  CHIBI_MODEL_ASSETS,
  CHIBI_RUNTIME_VERSION,
  CHIBI_TOTAL_BYTES,
  CHIBI_VOICES,
  clampSpeed,
  normalizeVoice,
  normalizeVoiceId,
  sha256Hex,
  verifyModelAsset,
  type ChibiModelAssetId,
} from './catalog';
import { LocalTtsEngine } from './engine';
import { LOCAL_TTS_THIRD_PARTY_NOTICES } from './licenses';
import { createStreamSentenceBuffer, preprocessForTts, splitSentences } from './preprocess';
import {
  getInstalledChibiMeta,
  installChibiModels,
  loadInstalledChibiModels,
  removeChibiModels,
  type InstalledModelMeta,
  type ModelStorageAdapter,
} from './storage';

function createMemoryStorage(): ModelStorageAdapter {
  const files = new Map<ChibiModelAssetId, Uint8Array>();
  let meta: InstalledModelMeta | null = null;
  return {
    async getFile(id) {
      return files.get(id) ?? null;
    },
    async putFile(id, bytes) {
      files.set(id, new Uint8Array(bytes));
    },
    async getMeta() {
      return meta;
    },
    async putMeta(next) {
      meta = next;
    },
    async clear() {
      files.clear();
      meta = null;
    },
  };
}

describe('local-tts catalog & SHA-256 verification', () => {
  it('pins chibi-runtime 0.6.0 int4 assets with exact total size', () => {
    expect(CHIBI_RUNTIME_VERSION).toBe('0.6.0');
    expect(CHIBI_VOICES).toEqual(['yamato', 'mio']);
    expect(CHIBI_MODEL_ASSETS.map(a => a.filename)).toEqual([
      'chibi-tts-int4.gguf',
      'chibi-yomi-int4.gguf',
      'words.tsv',
    ]);
    expect(CHIBI_TOTAL_BYTES).toBe(10_059_030);
    expect(clampSpeed(0.2)).toBe(0.7);
    expect(clampSpeed(2.5)).toBe(1.5);
  });

  it('normalizes trained voice IDs while keeping built-in voice normalization intact', () => {
    expect(normalizeVoice('yamato')).toBe('yamato');
    expect(normalizeVoice('mio')).toBe('mio');
    expect(normalizeVoice('meika-hime')).toBe('mio');

    expect(normalizeVoiceId('yamato')).toBe('yamato');
    expect(normalizeVoiceId('mio')).toBe('mio');
    expect(normalizeVoiceId('meika-hime')).toBe('meika-hime');
    expect(normalizeVoiceId('speaker_01-v2')).toBe('speaker_01-v2');
    expect(normalizeVoiceId('a'.repeat(64))).toBe('a'.repeat(64));

    expect(normalizeVoiceId('')).toBe('mio');
    expect(normalizeVoiceId('   ')).toBe('mio');
    expect(normalizeVoiceId(null)).toBe('mio');
    expect(normalizeVoiceId(undefined)).toBe('mio');
    expect(normalizeVoiceId(123)).toBe('mio');
    expect(normalizeVoiceId('-meika-hime')).toBe('mio');
    expect(normalizeVoiceId('_meika_hime')).toBe('mio');
    expect(normalizeVoiceId('Meika-Hime')).toBe('mio');
    expect(normalizeVoiceId('meika hime')).toBe('mio');
    expect(normalizeVoiceId('../meika-hime')).toBe('mio');
    expect(normalizeVoiceId('鳴花ヒメ')).toBe('mio');
    expect(normalizeVoiceId('a'.repeat(65))).toBe('mio');
  });

  it('verifies exact byte length and SHA-256 digest', async () => {
    const payload = new TextEncoder().encode('hello chibi-tts');
    const digest = await sha256Hex(payload);
    expect(digest).toMatch(/^[0-9a-f]{64}$/);

    const ok = await verifyModelAsset(
      { filename: 'sample.bin', size: payload.byteLength, sha256: digest },
      payload,
    );
    expect(ok).toEqual({ ok: true, sha256: digest });

    const badSize = await verifyModelAsset(
      { filename: 'sample.bin', size: payload.byteLength + 1, sha256: digest },
      payload,
    );
    expect(badSize.ok).toBe(false);

    const badHash = await verifyModelAsset(
      { filename: 'sample.bin', size: payload.byteLength, sha256: '0'.repeat(64) },
      payload,
    );
    expect(badHash.ok).toBe(false);
  });

  it('cleans up storage when SHA-256 verification fails during install', async () => {
    const storage = createMemoryStorage();
    const fakeFetch: typeof fetch = async () =>
      new Response(new Uint8Array(CHIBI_MODEL_ASSETS[0]!.size), { status: 200 });

    await expect(installChibiModels({ fetchImpl: fakeFetch, storage })).rejects.toThrow(/SHA-256/);
    expect(await getInstalledChibiMeta(storage)).toBeNull();
    expect(await loadInstalledChibiModels(storage)).toBeNull();
  });

  it('reloads and removes installed models from storage adapter', async () => {
    const storage = createMemoryStorage();
    for (const asset of CHIBI_MODEL_ASSETS) {
      await storage.putFile(asset.id, new Uint8Array(asset.size));
    }
    await storage.putMeta({
      version: CHIBI_RUNTIME_VERSION,
      installedAt: '2026-12-21T00:00:00.000Z',
      totalBytes: CHIBI_TOTAL_BYTES,
      files: {
        tts: {
          filename: CHIBI_MODEL_ASSETS[0]!.filename,
          size: CHIBI_MODEL_ASSETS[0]!.size,
          sha256: CHIBI_MODEL_ASSETS[0]!.sha256,
        },
        yomi: {
          filename: CHIBI_MODEL_ASSETS[1]!.filename,
          size: CHIBI_MODEL_ASSETS[1]!.size,
          sha256: CHIBI_MODEL_ASSETS[1]!.sha256,
        },
        words: {
          filename: CHIBI_MODEL_ASSETS[2]!.filename,
          size: CHIBI_MODEL_ASSETS[2]!.size,
          sha256: CHIBI_MODEL_ASSETS[2]!.sha256,
        },
      },
    });

    const loaded = await loadInstalledChibiModels(storage);
    expect(loaded).not.toBeNull();
    expect(loaded?.tts.byteLength).toBe(3_100_096);
    expect(loaded?.yomi.byteLength).toBe(6_764_960);
    expect(loaded?.words.byteLength).toBe(193_974);

    await removeChibiModels(storage);
    expect(await getInstalledChibiMeta(storage)).toBeNull();
  });
});

describe('local-tts preprocessing & streaming sentence splitting', () => {
  it('strips code blocks, URLs, images, emojis, and markdown decorations while preserving readable text', () => {
    const input = [
      '## 挨拶テスト 🎉',
      '',
      'こんにちは！**重要な[ドキュメント](https://example.com/doc)**を確認してください。',
      '詳細は https://example.com/path?a=1 を参照。',
      '![図](https://example.com/img.png)',
      'コマンド `npm run build -- --mode=prod` と `chibi-tts` を使います。',
      '```ts',
      'const secret = "do not read";',
      '```',
      '- ★ 箇条書き1',
      '- ☆ 箇条書き2',
    ].join('\n');

    const cleaned = preprocessForTts(input);
    expect(cleaned).toContain('挨拶テスト');
    expect(cleaned).toContain('こんにちは！重要なドキュメントを確認してください。');
    expect(cleaned).toContain('chibi-tts');
    expect(cleaned).toContain('箇条書き1');
    expect(cleaned).toContain('箇条書き2');
    expect(cleaned).not.toContain('https://');
    expect(cleaned).not.toContain('do not read');
    expect(cleaned).not.toContain('npm run build');
    expect(cleaned).not.toContain('🎉');
    expect(cleaned).not.toContain('★');
  });

  it('splits sentences on Japanese terminators and wraps long clauses', () => {
    const parts = splitSentences('最初の文です。「引用の文です！」次の文？', 80);
    expect(parts).toEqual(['最初の文です。', '「引用の文です！」', '次の文？']);

    const longSentence = 'これは非常に長い日本語の文章で、句読点ごとに適切に分割されるべきであり、音声合成のチャンク上限を超えないように調整されます。';
    const wrapped = splitSentences(longSentence, 30);
    expect(wrapped.length).toBeGreaterThan(1);
    for (const chunk of wrapped) {
      expect(Array.from(chunk).length).toBeLessThanOrEqual(30);
    }
  });

  it('streams completed sentences incrementally and skips incomplete code fences', () => {
    const buffer = createStreamSentenceBuffer(80);
    expect(buffer.push('こんにちは')).toEqual([]);
    expect(buffer.push('こんにちは。今日は')).toEqual(['こんにちは。']);
    expect(buffer.push('こんにちは。今日は晴れです。\n```ts\nconst x = 1;')).toEqual([
      '今日は晴れです。',
    ]);
    expect(buffer.push('こんにちは。今日は晴れです。\n```ts\nconst x = 1;\n```\n以上')).toEqual([]);
    expect(buffer.flush('こんにちは。今日は晴れです。\n```ts\nconst x = 1;\n```\n以上')).toEqual([
      '以上',
    ]);
  });
});

describe('stop and replay', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it('cancels only requests older than the live generation in the Worker', async () => {
    const scope: { postMessage: ReturnType<typeof vi.fn>; onmessage?: (event: { data: unknown }) => void } = {
      postMessage: vi.fn(),
    };
    vi.stubGlobal('self', scope);
    await import('./worker');
    const send = (data: unknown) => scope.onmessage!({ data });
    const synth = (requestId: number, generation: number) =>
      send({ type: 'synthesize', requestId, generation, text: 'あ', voice: 'mio', speed: 1 });

    send({ type: 'cancel', generation: 1 });
    synth(1, 0);
    synth(2, 1);
    expect(scope.postMessage.mock.calls.map(call => [call[0].requestId, call[0].type])).toEqual([
      [1, 'cancelled'],
      // Reaches the (uninitialised) speaker instead of being cancelled.
      [2, 'error'],
    ]);
  });

  it('does not restart a stopped or finished run from the top', () => {
    vi.stubGlobal('AudioContext', class { state = 'running'; });
    const starts: string[] = [];
    const engine = new LocalTtsEngine(
      { onStateChange: state => { if (state.speaking) starts.push(state.messageId); } },
      createMemoryStorage(),
    );
    const options = { voice: 'mio', speed: 1, backendMode: 'auto' } as const;
    engine.feedStream('run-1', '一文目です。', options);
    engine.stop(true);
    engine.feedStream('run-1', '一文目です。二文目です。', options);
    engine.finishStream('run-1', '一文目です。二文目です。', options);
    expect(starts).toEqual(['stream:run-1']);

    engine.feedStream('run-2', '次の返答です。', options);
    engine.stop(true);
    expect(starts).toEqual(['stream:run-1', 'stream:run-2']);
  });
});

describe('third-party license notices', () => {
  it('includes required chibi-runtime, tiny-voca, ggml, wasm-bindgen, and serde_json attributions', () => {
    const names = LOCAL_TTS_THIRD_PARTY_NOTICES.map(item => item.name).join(' ');
    expect(names).toContain('chibi-runtime');
    expect(names).toContain('chibi-tts');
    expect(names).toContain('chibi-yomi');
    expect(names).toContain('tiny-voca');
    expect(names).toContain('ggml');
    expect(names).toContain('wasm-bindgen');
    expect(names).toContain('serde_json');
  });
});
