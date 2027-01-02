/**
 * AoiDots の入口（共通ヘッダーのボタン）に出す「注意」の印。
 *
 * 会話画面が最後に知った状態（返事の生成中・回答待ちの質問・未報告の節目・
 * 未送信の発言）を保ち、画面を閉じた後もヘッダーで気付けるようにする。
 */

import { create } from "zustand";

type AoiDotsIndicatorState = {
  attention: boolean;
  setAttention: (attention: boolean) => void;
};

export const useAoiDotsIndicatorStore = create<AoiDotsIndicatorState>((set) => ({
  attention: false,
  setAttention: (attention) => set((state) => (state.attention === attention ? state : { attention })),
}));
