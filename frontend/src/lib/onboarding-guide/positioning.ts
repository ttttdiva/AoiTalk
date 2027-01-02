import type { OnboardingGuidePlacement } from "./types";

export type RectBox = {
  top: number;
  left: number;
  width: number;
  height: number;
};

export type ViewportSize = {
  width: number;
  height: number;
};

export type CardPosition = {
  top: number;
  left: number;
  placement: OnboardingGuidePlacement | "center";
};

const VIEWPORT_MARGIN = 12;
const CARD_GAP = 14;

function clamp(value: number, min: number, max: number): number {
  if (max < min) return min;
  return Math.min(Math.max(value, min), max);
}

/**
 * 対象要素の矩形に余白を足し、ビューポート内へ安全に収めたスポットライト矩形を返す。
 */
export function computeSpotlightRect(
  target: RectBox,
  viewport: ViewportSize,
  padding = 6,
): RectBox | null {
  if (target.width <= 0 || target.height <= 0) {
    return null;
  }
  const rawLeft = target.left - padding;
  const rawTop = target.top - padding;
  const rawRight = target.left + target.width + padding;
  const rawBottom = target.top + target.height + padding;

  const left = clamp(rawLeft, 2, Math.max(2, viewport.width - 2));
  const top = clamp(rawTop, 2, Math.max(2, viewport.height - 2));
  const right = clamp(rawRight, left, Math.max(left, viewport.width - 2));
  const bottom = clamp(rawBottom, top, Math.max(top, viewport.height - 2));

  const width = right - left;
  const height = bottom - top;
  if (width <= 0 || height <= 0) {
    return null;
  }
  return { top, left, width, height };
}

function candidateOrder(
  preferred: OnboardingGuidePlacement,
): OnboardingGuidePlacement[] {
  const all: OnboardingGuidePlacement[] = ["bottom", "right", "left", "top"];
  return [preferred, ...all.filter((p) => p !== preferred)];
}

function fitsPlacement(
  placement: OnboardingGuidePlacement,
  spotlight: RectBox,
  card: { width: number; height: number },
  viewport: ViewportSize,
): boolean {
  const spotlightRight = spotlight.left + spotlight.width;
  const spotlightBottom = spotlight.top + spotlight.height;
  switch (placement) {
    case "right":
      return spotlightRight + CARD_GAP + card.width + VIEWPORT_MARGIN <= viewport.width;
    case "left":
      return spotlight.left - CARD_GAP - card.width >= VIEWPORT_MARGIN;
    case "bottom":
      return (
        spotlightBottom + CARD_GAP + card.height + VIEWPORT_MARGIN <= viewport.height
      );
    case "top":
      return spotlight.top - CARD_GAP - card.height >= VIEWPORT_MARGIN;
  }
}

/**
 * スポットライト対象を覆い隠さず、かつビューポート内に収まるガイドカード座標を算出する。
 */
export function computeGuideCardPosition(
  spotlight: RectBox | null,
  card: { width: number; height: number },
  viewport: ViewportSize,
  preferred: OnboardingGuidePlacement,
): CardPosition {
  const effectiveWidth = Math.min(card.width, Math.max(220, viewport.width - VIEWPORT_MARGIN * 2));
  const effectiveHeight = Math.min(card.height, Math.max(160, viewport.height - VIEWPORT_MARGIN * 2));

  if (!spotlight) {
    return {
      top: clamp(
        Math.round((viewport.height - effectiveHeight) / 2),
        VIEWPORT_MARGIN,
        viewport.height - effectiveHeight - VIEWPORT_MARGIN,
      ),
      left: clamp(
        Math.round((viewport.width - effectiveWidth) / 2),
        VIEWPORT_MARGIN,
        viewport.width - effectiveWidth - VIEWPORT_MARGIN,
      ),
      placement: "center",
    };
  }

  const chosen =
    candidateOrder(preferred).find((placement) =>
      fitsPlacement(
        placement,
        spotlight,
        { width: effectiveWidth, height: effectiveHeight },
        viewport,
      ),
    ) ?? preferred;

  const centerX = spotlight.left + spotlight.width / 2 - effectiveWidth / 2;
  const centerY = spotlight.top + spotlight.height / 2 - effectiveHeight / 2;

  let rawTop: number;
  let rawLeft: number;

  switch (chosen) {
    case "right":
      rawLeft = spotlight.left + spotlight.width + CARD_GAP;
      rawTop = centerY;
      break;
    case "left":
      rawLeft = spotlight.left - CARD_GAP - effectiveWidth;
      rawTop = centerY;
      break;
    case "top":
      rawLeft = centerX;
      rawTop = spotlight.top - CARD_GAP - effectiveHeight;
      break;
    case "bottom":
    default:
      rawLeft = centerX;
      rawTop = spotlight.top + spotlight.height + CARD_GAP;
      break;
  }

  return {
    top: Math.round(
      clamp(
        rawTop,
        VIEWPORT_MARGIN,
        viewport.height - effectiveHeight - VIEWPORT_MARGIN,
      ),
    ),
    left: Math.round(
      clamp(
        rawLeft,
        VIEWPORT_MARGIN,
        viewport.width - effectiveWidth - VIEWPORT_MARGIN,
      ),
    ),
    placement: chosen,
  };
}
