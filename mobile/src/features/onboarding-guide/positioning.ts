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

export type SafeAreaBounds = {
  top: number;
  bottom: number;
  left: number;
  right: number;
};

export type CardPosition = {
  top: number;
  left: number;
  width: number;
  placement: OnboardingGuidePlacement | "center";
};

export type BackdropSegment = {
  id: "top" | "bottom" | "left" | "right" | "full";
  rect: RectBox;
};

const VIEWPORT_MARGIN = 12;
const CARD_GAP = 14;
const MAX_CARD_WIDTH = 340;

function clamp(value: number, min: number, max: number): number {
  if (max < min) return min;
  return Math.min(Math.max(value, min), max);
}

export function isPointInsideRect(
  point: { x: number; y: number },
  rect: RectBox,
): boolean {
  return (
    point.x >= rect.left &&
    point.x <= rect.left + rect.width &&
    point.y >= rect.top &&
    point.y <= rect.top + rect.height
  );
}

export function rectsOverlap(a: RectBox, b: RectBox): boolean {
  if (a.width <= 0 || a.height <= 0 || b.width <= 0 || b.height <= 0) {
    return false;
  }
  return (
    a.left < b.left + b.width &&
    a.left + a.width > b.left &&
    a.top < b.top + b.height &&
    a.top + a.height > b.top
  );
}

/**
 * 対象要素の矩形に余白を足し、ビューポート内へ安全に収めたスポットライト矩形を返す。
 * 画面外（非表示タブなど）にある要素は null を返す。
 */
export function computeSpotlightRect(
  target: RectBox,
  viewport: ViewportSize,
  padding = 6,
): RectBox | null {
  if (
    !Number.isFinite(target.left) ||
    !Number.isFinite(target.top) ||
    !Number.isFinite(target.width) ||
    !Number.isFinite(target.height) ||
    target.width <= 0 ||
    target.height <= 0 ||
    viewport.width <= 0 ||
    viewport.height <= 0
  ) {
    return null;
  }

  // オフスクリーン（非フォーカス画面や画面外）の要素はスポットライト対象外とする
  if (
    target.left + target.width <= 0 ||
    target.left >= viewport.width ||
    target.top + target.height <= 0 ||
    target.top >= viewport.height
  ) {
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

/**
 * スポットライト領域を完全に切り抜いた暗幕セグメント群（上・下・左・右）を算出する。
 *
 * Native 環境では SVG マスクや Modal に依存せず、4 分割の矩形でスポットライト外のみを
 * 暗く覆うことで、強調領域へのタップが確実に透過して操作可能になる。
 */
export function computeBackdropSegments(
  spotlight: RectBox | null,
  viewport: ViewportSize,
): BackdropSegment[] {
  if (viewport.width <= 0 || viewport.height <= 0) {
    return [];
  }
  if (!spotlight) {
    return [
      {
        id: "full",
        rect: { top: 0, left: 0, width: viewport.width, height: viewport.height },
      },
    ];
  }

  const top = clamp(spotlight.top, 0, viewport.height);
  const left = clamp(spotlight.left, 0, viewport.width);
  const right = clamp(spotlight.left + spotlight.width, left, viewport.width);
  const bottom = clamp(spotlight.top + spotlight.height, top, viewport.height);
  const middleHeight = Math.max(0, bottom - top);

  const segments: BackdropSegment[] = [];
  if (top > 0) {
    segments.push({
      id: "top",
      rect: { top: 0, left: 0, width: viewport.width, height: top },
    });
  }
  if (bottom < viewport.height) {
    segments.push({
      id: "bottom",
      rect: {
        top: bottom,
        left: 0,
        width: viewport.width,
        height: viewport.height - bottom,
      },
    });
  }
  if (left > 0 && middleHeight > 0) {
    segments.push({
      id: "left",
      rect: { top, left: 0, width: left, height: middleHeight },
    });
  }
  if (right < viewport.width && middleHeight > 0) {
    segments.push({
      id: "right",
      rect: {
        top,
        left: right,
        width: viewport.width - right,
        height: middleHeight,
      },
    });
  }
  return segments;
}

function candidateOrder(
  preferred: OnboardingGuidePlacement,
): OnboardingGuidePlacement[] {
  const all: OnboardingGuidePlacement[] = ["bottom", "top", "right", "left"];
  return [preferred, ...all.filter((p) => p !== preferred)];
}

function fitsPlacement(
  placement: OnboardingGuidePlacement,
  spotlight: RectBox,
  card: { width: number; height: number },
  viewport: ViewportSize,
  insets: SafeAreaBounds,
): boolean {
  const minLeft = VIEWPORT_MARGIN + insets.left;
  const maxRight = viewport.width - VIEWPORT_MARGIN - insets.right;
  const minTop = VIEWPORT_MARGIN + insets.top;
  const maxBottom = viewport.height - VIEWPORT_MARGIN - insets.bottom;
  const spotlightRight = spotlight.left + spotlight.width;
  const spotlightBottom = spotlight.top + spotlight.height;

  switch (placement) {
    case "bottom":
      return spotlightBottom + CARD_GAP + card.height <= maxBottom;
    case "top":
      return spotlight.top - CARD_GAP - card.height >= minTop;
    case "right":
      return spotlightRight + CARD_GAP + card.width <= maxRight;
    case "left":
      return spotlight.left - CARD_GAP - card.width >= minLeft;
  }
}

/**
 * スポットライト対象を覆い隠さず、かつセーフエリア内のビューポートに収まる
 * ガイドカード座標を算出する。
 */
export function computeGuideCardPosition(
  spotlight: RectBox | null,
  card: { width: number; height: number },
  viewport: ViewportSize,
  preferred: OnboardingGuidePlacement,
  insets: SafeAreaBounds = { top: 0, bottom: 0, left: 0, right: 0 },
): CardPosition {
  const minLeft = VIEWPORT_MARGIN + insets.left;
  const minTop = VIEWPORT_MARGIN + insets.top;
  const availableWidth = Math.max(
    220,
    viewport.width - VIEWPORT_MARGIN * 2 - insets.left - insets.right,
  );
  const availableHeight = Math.max(
    160,
    viewport.height - VIEWPORT_MARGIN * 2 - insets.top - insets.bottom,
  );
  const effectiveWidth = Math.min(
    MAX_CARD_WIDTH,
    Math.min(card.width, availableWidth),
  );
  const effectiveHeight = Math.min(card.height, availableHeight);
  const maxLeft = Math.max(minLeft, viewport.width - VIEWPORT_MARGIN - insets.right - effectiveWidth);
  const maxTop = Math.max(minTop, viewport.height - VIEWPORT_MARGIN - insets.bottom - effectiveHeight);

  if (!spotlight) {
    return {
      top: Math.round(clamp(minTop + (availableHeight - effectiveHeight) / 2, minTop, maxTop)),
      left: Math.round(clamp(minLeft + (availableWidth - effectiveWidth) / 2, minLeft, maxLeft)),
      width: Math.round(effectiveWidth),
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
        insets,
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
    top: Math.round(clamp(rawTop, minTop, maxTop)),
    left: Math.round(clamp(rawLeft, minLeft, maxLeft)),
    width: Math.round(effectiveWidth),
    placement: chosen,
  };
}
