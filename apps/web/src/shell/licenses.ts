export interface ThirdPartyNotice {
  readonly name: string;
  readonly license: string;
  readonly copyright: string;
  readonly url: string;
  readonly note: string;
}

export const CORE_THIRD_PARTY_NOTICES: readonly ThirdPartyNotice[] = [
  {
    name: 'KohakuTerrarium',
    license: 'KohakuTerrarium License 1.0',
    copyright: 'Copyright 2024-2026 Shih-Ying Yeh (KohakuBlueLeaf) and contributors',
    url: 'https://github.com/Kohaku-Lab/KohakuTerrarium',
    note: '通常の会話、AoiDots の窓口と仕事のチャットでモデルや道具を実行します。',
  },
  {
    name: 'limen',
    license: 'MIT',
    copyright: 'Copyright (c) 2026 Adam Gospodarczyk',
    url: 'https://github.com/overment/limen',
    note: 'operations-execution-model の親サイクル処理参照',
  },
  {
    name: 'layered-avatar-studio',
    license: 'MIT',
    copyright: 'Copyright (c) 2026 Tenshi Hinanawi',
    url: 'https://github.com/ushifuton/layered-avatar-studio',
    note: 'キャラクターモードの 5 母音口形・仮名 DP 閉唇（resources/companion-front/lips.js）',
  },
  {
    name: 'Keshin2D',
    license: 'MIT',
    copyright: 'Copyright (c) 2026 ろてじん',
    url: 'https://github.com/rotejin/Keshin2D',
    note: 'LPC フォルマント推定の原典（resources/companion-front/lips.js）',
  },
] as const;
