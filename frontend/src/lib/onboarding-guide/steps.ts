import type { OnboardingGuideStep } from "./types";

/**
 * AoiTalk WebUI 向けの初回操作ガイドステップ定義。
 *
 * 対象は共有シェル（GlobalRail / AppHeader）上の実要素。幅 767px 以下では
 * GlobalRail が非表示になるため、1 番目のステップは `fallback` へ切り替える。
 */
export const WEB_ONBOARDING_GUIDE_STEPS: readonly OnboardingGuideStep[] = [
  {
    id: "workspace-navigation",
    title: "ワークスペースを切り替え",
    description:
      "左のナビゲーションからチャット・タスク・カレンダー・Docs・Files などの各画面を切り替えられます。ガイドを表示したままアイコンをクリックして試せます。",
    selector: '[data-shell-region="global-rail"] nav[aria-label="Workspace"]',
    placement: "right",
    interactionHint: "強調されたアイコンはそのままクリックできます",
    fallback: {
      title: "この画面のメニュー",
      description:
        "左上のボタンで、開いている画面のメニュー（チャットでは会話履歴）を表示できます。タスクや Docs など別の画面へは、次に案内する検索から移動できます。",
      selector:
        'header[data-shell-region="global-context"] [data-sidebar="trigger"]',
      placement: "bottom",
      interactionHint: "強調されたボタンはそのままタップできます",
    },
  },
  {
    id: "search-command-palette",
    title: "検索とコマンドパレット",
    description:
      "画面移動、タスクや Docs の検索、新規作成をここからすぐ実行できます。ショートカット（Ctrl/Cmd + K）でも同じ検索を開けます。",
    selector:
      'header[data-shell-region="global-context"] button[aria-label="検索・コマンドパレットを開く"]',
    placement: "bottom",
    interactionHint: "検索ボタンをクリックしてパレットを開けます",
  },
  {
    id: "aoidots-panel",
    title: "AoiDots アシスタント",
    description:
      "右上のボタン（または Alt+Shift+D）から AoiDots を開くと、どの画面にいても相談や作業依頼を進められます。",
    selector: '[data-testid="aoidots-toggle"]',
    placement: "bottom",
    interactionHint: "ボタンを押してパネルの開閉を確認できます",
  },
  {
    id: "account-menu",
    title: "アカウントとユーザー設定",
    description:
      "右上のアイコンメニューからユーザー設定、アイコン変更、ログアウトを行えます。初期設定の調整もここからアクセスできます。",
    selector:
      'header[data-shell-region="global-context"] button[aria-label="ユーザーメニューを開く"]',
    placement: "left",
    interactionHint: "アイコンをクリックしてメニュー内容を確認できます",
  },
] as const;
