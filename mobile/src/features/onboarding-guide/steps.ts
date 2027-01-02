import type { RectBox, SafeAreaBounds, ViewportSize } from "./positioning";
import type { OnboardingGuideStep, OnboardingGuideTargetId } from "./types";

const DEFAULT_TAB_BAR_HEIGHT = 49;
const TAB_ICON_SIZE = 24;
const TAB_LABEL_NATURAL_LINE_HEIGHT = 14;
const TAB_ITEM_PADDING = 5;
const TAB_BAR_LAYOUT_GUARD = 2;
const TAB_LABEL_WRAP_FONT_SCALE = 1.3;

function computeEffectiveTabBarHeight(
  insetsBottom: number,
  fontScale: number,
): number {
  const safeBottom = Math.max(0, insetsBottom);
  const safeFontScale =
    Number.isFinite(fontScale) && fontScale > 0 ? fontScale : 1;
  if (safeFontScale > 1) {
    const scaledLabelHeight = Math.ceil(
      TAB_LABEL_NATURAL_LINE_HEIGHT * safeFontScale,
    );
    const labelLineCount = safeFontScale > TAB_LABEL_WRAP_FONT_SCALE ? 2 : 1;
    const requiredTabBarHeight =
      TAB_ICON_SIZE +
      scaledLabelHeight * labelLineCount +
      TAB_ITEM_PADDING * 2 +
      TAB_BAR_LAYOUT_GUARD;
    if (requiredTabBarHeight > DEFAULT_TAB_BAR_HEIGHT) {
      return requiredTabBarHeight + safeBottom;
    }
  }
  return DEFAULT_TAB_BAR_HEIGHT + safeBottom;
}

/**
 * AoiTalk Native Mobile 向けの初回操作ガイドステップ定義。
 *
 * WebUI の 4 ステップ（ナビゲーション・検索/切替・AoiDots・アカウント/設定）と
 * 同格の構成とし、モバイル共通シェル（ボトムタブバーおよび ScreenHeader）上の
 * 実際に操作できる要素を対象にする。
 */
export const MOBILE_ONBOARDING_GUIDE_STEPS: readonly OnboardingGuideStep[] = [
  {
    id: "workspace-navigation",
    targetId: "tab-navigation",
    title: "タブで画面を切り替え",
    description:
      "画面下のタブバーから Chat・Tasks・Calendar・Files・Docs の各画面を切り替えられます。ガイドを表示したままタブをタップして試せます。",
    placement: "top",
    interactionHint: "強調されたタブバーはそのままタップできます",
  },
  {
    id: "sidebar-search-menu",
    targetId: "sidebar-menu",
    title: "サイドバーと検索・プロジェクト切替",
    description:
      "左上のメニューボタンからサイドバーを開き、プロジェクト切替・会話履歴の検索・タスクやファイルへの移動を行えます。",
    placement: "bottom",
    interactionHint: "メニューボタンをタップしてサイドバーを開けます",
  },
  {
    id: "aoidots-panel",
    targetId: "aoidots-button",
    title: "AoiDots アシスタント",
    description:
      "右上の AoiDots ボタンから、どの画面にいても常駐アシスタントへ相談や作業依頼を進められます。",
    placement: "bottom",
    interactionHint: "ボタンをタップして AoiDots 画面を開けます",
  },
  {
    id: "settings-account",
    targetId: "settings-button",
    title: "設定とアカウント管理",
    description:
      "右上の歯車ボタンから設定画面を開き、アカウント確認・接続先設定・同期状態の確認やログアウトを行えます。",
    placement: "bottom",
    interactionHint: "歯車ボタンをタップして設定画面を確認できます",
  },
] as const;

/**
 * React Navigation の既定ボトムタブバーなど直接 ref を持たない共有シェル領域の
 * フォールバック計測矩形を返す。明示的なターゲット計測がある場合はそちらを優先する。
 */
export function resolveFallbackTargetRect(
  targetId: OnboardingGuideTargetId,
  viewport: ViewportSize,
  insets: SafeAreaBounds,
  fontScale = 1,
): RectBox | null {
  if (viewport.width <= 0 || viewport.height <= 0) {
    return null;
  }
  if (targetId === "tab-navigation") {
    const height = computeEffectiveTabBarHeight(insets.bottom, fontScale);
    return {
      left: Math.max(0, insets.left),
      top: Math.max(0, viewport.height - height),
      width: Math.max(0, viewport.width - insets.left - insets.right),
      height,
    };
  }
  return null;
}
