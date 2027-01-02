import { CORE_THIRD_PARTY_NOTICES, type ThirdPartyNotice } from '../../shell/licenses';

export type { ThirdPartyNotice };

export const LOCAL_TTS_THIRD_PARTY_NOTICES: readonly ThirdPartyNotice[] = [
  {
    name: 'chibi-runtime (v0.6.0)',
    license: 'Apache-2.0',
    copyright: 'Copyright Simulacra Inc.',
    url: 'https://github.com/simulacra-inc/chibi-runtime',
    note: 'WebAssembly 推論ランタイム（tts / yomi サブパスのみ使用）',
  },
  {
    name: 'chibi-tts',
    license: 'Apache-2.0',
    copyright: 'Copyright Simulacra Inc.',
    url: 'https://github.com/simulacra-inc/chibi-tts',
    note: '超小型日本語音声合成モデル（chibi-tts-int4.gguf）',
  },
  {
    name: 'chibi-yomi',
    license: 'Apache-2.0',
    copyright: 'Copyright Simulacra Inc.',
    url: 'https://github.com/simulacra-inc/chibi-yomi',
    note: '日本語読み・アクセント推定モデル（chibi-yomi-int4.gguf / words.tsv）',
  },
  {
    name: 'tiny-voca',
    license: 'Apache-2.0',
    copyright: 'Copyright Muhammed Nazeem (n4ze3m)',
    url: 'https://github.com/n4ze3m/tiny-voca',
    note: 'chibi-tts の上流ボコーダ設計・由来帰属',
  },
  {
    name: 'ggml / GGUF',
    license: 'MIT',
    copyright: 'Copyright The ggml authors',
    url: 'https://github.com/ggml-org/ggml',
    note: '量子化モデル形式（GGUF）および推論プリミティブ参照',
  },
  {
    name: 'wasm-bindgen',
    license: 'Apache-2.0 OR MIT',
    copyright: 'Copyright The wasm-bindgen developers',
    url: 'https://github.com/rustwasm/wasm-bindgen',
    note: 'Rust / WebAssembly JavaScript バインディング',
  },
  {
    name: 'serde_json',
    license: 'Apache-2.0 OR MIT',
    copyright: 'Copyright Erick Tryzelaar and David Tolnay',
    url: 'https://github.com/serde-rs/json',
    note: 'WASM 推論モジュール内の JSON シリアライズ',
  },
] as const;

export const APP_THIRD_PARTY_NOTICES: readonly ThirdPartyNotice[] = [
  ...LOCAL_TTS_THIRD_PARTY_NOTICES,
  ...CORE_THIRD_PARTY_NOTICES,
] as const;
