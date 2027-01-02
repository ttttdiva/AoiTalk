import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  BackHandler,
  Pressable,
  StyleSheet,
  Text,
  useWindowDimensions,
  View,
  type LayoutChangeEvent,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { usePathname } from "expo-router";
import {
  computeBackdropSegments,
  computeGuideCardPosition,
  computeSpotlightRect,
  type RectBox,
  type SafeAreaBounds,
  type ViewportSize,
} from "./positioning";
import {
  MOBILE_ONBOARDING_GUIDE_STEPS,
  resolveFallbackTargetRect,
} from "./steps";
import {
  measureOnboardingGuideTarget,
  subscribeOnboardingGuideTargets,
} from "./target-registry";
import type { OnboardingGuideStep } from "./types";
import { useMobileOnboardingGuide } from "./use-mobile-onboarding-guide";

export type OnboardingGuideOverlayProps = {
  /** 初期パスワード変更必須セッション中は表示しない */
  passwordResetRequired?: boolean;
  /** ガイドステップ定義（省略時は Native Mobile 標準ステップを使用） */
  steps?: readonly OnboardingGuideStep[];
};

const DEFAULT_CARD_SIZE = { width: 324, height: 240 };
const SPOTLIGHT_PADDING = 6;

const COLORS = {
  backdrop: "rgba(10, 14, 24, 0.58)",
  cardBg: "#1e1e2e",
  cardBorder: "#45475a",
  divider: "#313244",
  primary: "#7c3aed",
  primaryBg: "rgba(124, 58, 237, 0.22)",
  primaryText: "#d8b4fe",
  spotlightBorder: "#a78bfa",
  spotlightGlow: "rgba(124, 58, 237, 0.24)",
  text: "#cdd6f4",
  muted: "#a6adc8",
  hintBg: "#262738",
  errorBg: "rgba(243, 139, 168, 0.14)",
  errorBorder: "rgba(243, 139, 168, 0.45)",
  errorText: "#f38ba8",
  buttonOutlineBorder: "#585b70",
  buttonPrimaryText: "#ffffff",
};

function rectEquals(a: RectBox | null, b: RectBox | null): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return (
    a.top === b.top &&
    a.left === b.left &&
    a.width === b.width &&
    a.height === b.height
  );
}

/**
 * Native Mobile 認証済みユーザー別の初回操作ガイドオーバーレイ。
 *
 * - ルートは `pointerEvents="box-none"`、暗幕 4 分割セグメントと強調枠は
 *   `pointerEvents="none"` として配置するため、強調領域内の実 UI をガイド表示中も
 *   そのままタップ・操作できる。
 * - ガイドカードのみ `pointerEvents="auto"` とし、戻る・次へ／完了・スキップ・閉じるを
 *   受け付ける。
 */
export function OnboardingGuideOverlay({
  passwordResetRequired = false,
  steps = MOBILE_ONBOARDING_GUIDE_STEPS,
}: OnboardingGuideOverlayProps) {
  const {
    isOpen,
    currentStepIndex,
    totalSteps,
    currentStep,
    isSaving,
    errorMessage,
    nextStep,
    prevStep,
    complete,
    skip,
    close,
  } = useMobileOnboardingGuide({
    passwordResetRequired,
    steps,
  });

  const windowDimensions = useWindowDimensions();
  const safeInsets = useSafeAreaInsets();
  const pathname = usePathname();
  const fontScale =
    Number.isFinite(windowDimensions.fontScale) && windowDimensions.fontScale > 0
      ? windowDimensions.fontScale
      : 1;
  const viewport = useMemo<ViewportSize>(
    () => ({
      width:
        Number.isFinite(windowDimensions.width) && windowDimensions.width > 0
          ? windowDimensions.width
          : 390,
      height:
        Number.isFinite(windowDimensions.height) && windowDimensions.height > 0
          ? windowDimensions.height
          : 844,
    }),
    [windowDimensions.height, windowDimensions.width],
  );
  const insets = useMemo<SafeAreaBounds>(
    () => ({
      top: Math.max(0, safeInsets.top || 0),
      bottom: Math.max(0, safeInsets.bottom || 0),
      left: Math.max(0, safeInsets.left || 0),
      right: Math.max(0, safeInsets.right || 0),
    }),
    [safeInsets.bottom, safeInsets.left, safeInsets.right, safeInsets.top],
  );

  const [cardSize, setCardSize] = useState(DEFAULT_CARD_SIZE);
  const [isHelpOpen, setIsHelpOpen] = useState(false);
  const [measuredTarget, setMeasuredTarget] = useState<{
    stepId: string;
    spotlight: RectBox | null;
  } | null>(null);
  // Android の measureInWindow はステータスバー分を差し引いた座標を返すため、
  // オーバーレイ自身の原点も同じ方法で測り、対象との差分で位置を決める。
  const rootRef = useRef<View | null>(null);
  const [origin, setOrigin] = useState({ left: 0, top: 0 });

  const handleRootLayout = useCallback(() => {
    rootRef.current?.measureInWindow?.((left, top) => {
      if (!Number.isFinite(left) || !Number.isFinite(top)) return;
      setOrigin((prev) =>
        prev.left === left && prev.top === top ? prev : { left, top },
      );
    });
  }, []);

  const measureActiveTarget = useCallback(async (): Promise<RectBox | null> => {
    if (!isOpen || !currentStep) return null;
    const measured = await measureOnboardingGuideTarget(currentStep.targetId);
    const rawRect = measured
      ? {
          ...measured,
          left: measured.left - origin.left,
          top: measured.top - origin.top,
        }
      : resolveFallbackTargetRect(currentStep.targetId, viewport, insets, fontScale);
    if (!rawRect) return null;
    return computeSpotlightRect(rawRect, viewport, SPOTLIGHT_PADDING);
  }, [currentStep, fontScale, insets, isOpen, origin, viewport]);

  useEffect(() => {
    if (!isOpen || !currentStep) return;
    let cancelled = false;
    const stepId = currentStep.id;

    const runMeasure = () => {
      void measureActiveTarget().then((spotlight) => {
        if (cancelled) return;
        setMeasuredTarget((prev) => {
          if (prev && prev.stepId === stepId && rectEquals(prev.spotlight, spotlight)) {
            return prev;
          }
          return { stepId, spotlight };
        });
      });
    };

    runMeasure();
    const unsubscribe = subscribeOnboardingGuideTargets(runMeasure);
    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, [currentStep, isOpen, measureActiveTarget, pathname]);

  useEffect(() => {
    setIsHelpOpen(false);
  }, [isOpen, currentStep?.id]);

  // Android のハードウェア戻るキーで現在セッションのガイドを閉じる（Web の Escape 相当）
  useEffect(() => {
    if (!isOpen) return;
    const subscription = BackHandler.addEventListener("hardwareBackPress", () => {
      void close();
      return true;
    });
    return () => subscription.remove();
  }, [close, isOpen]);

  const handleCardLayout = useCallback((event: LayoutChangeEvent) => {
    const { width, height } = event.nativeEvent.layout;
    if (width <= 0 || height <= 0) return;
    setCardSize((prev) =>
      Math.abs(prev.width - width) < 1 && Math.abs(prev.height - height) < 1
        ? prev
        : { width, height },
    );
  }, []);

  const spotlight = useMemo(() => {
    if (!currentStep) return null;
    if (measuredTarget && measuredTarget.stepId === currentStep.id) {
      return measuredTarget.spotlight;
    }
    const fallback = resolveFallbackTargetRect(
      currentStep.targetId,
      viewport,
      insets,
      fontScale,
    );
    return fallback
      ? computeSpotlightRect(fallback, viewport, SPOTLIGHT_PADDING)
      : null;
  }, [currentStep, fontScale, insets, measuredTarget, viewport]);

  const backdropSegments = useMemo(
    () => computeBackdropSegments(spotlight, viewport),
    [spotlight, viewport],
  );

  const cardPosition = useMemo(
    () =>
      computeGuideCardPosition(
        spotlight,
        cardSize,
        viewport,
        currentStep?.placement ?? "bottom",
        insets,
      ),
    [cardSize, currentStep?.placement, insets, spotlight, viewport],
  );

  if (!isOpen || !currentStep) {
    return null;
  }

  const isFirstStep = currentStepIndex <= 0;
  const isLastStep = currentStepIndex >= totalSteps - 1;

  return (
    <View
      ref={rootRef}
      testID="onboarding-guide-root"
      pointerEvents="box-none"
      collapsable={false}
      onLayout={handleRootLayout}
      style={styles.root}
    >
      {/* 暗幕: スポットライト領域を 4 分割で切り抜き、pointerEvents="none" で透過操作を保証 */}
      {backdropSegments.map((segment) => (
        <View
          key={segment.id}
          testID={`onboarding-guide-backdrop-${segment.id}`}
          pointerEvents="none"
          accessibilityElementsHidden
          importantForAccessibility="no-hide-descendants"
          style={[
            styles.backdropSegment,
            {
              top: segment.rect.top,
              left: segment.rect.left,
              width: segment.rect.width,
              height: segment.rect.height,
            },
          ]}
        />
      ))}

      {/* 強調枠: 対象 UI の周囲を縁取りするがタッチは奪わない */}
      {spotlight ? (
        <View
          testID="onboarding-guide-spotlight"
          pointerEvents="none"
          accessibilityElementsHidden
          importantForAccessibility="no-hide-descendants"
          style={[
            styles.spotlight,
            {
              top: spotlight.top,
              left: spotlight.left,
              width: spotlight.width,
              height: spotlight.height,
            },
          ]}
        />
      ) : null}

      {/* ガイドカード: ここだけ pointerEvents="auto" で操作を受け付ける */}
      <View
        testID="onboarding-guide-card"
        pointerEvents="auto"
        accessibilityViewIsModal={false}
        onLayout={handleCardLayout}
        style={[
          styles.card,
          {
            top: cardPosition.top,
            left: cardPosition.left,
            width: cardPosition.width,
          },
        ]}
      >
        <View style={styles.header}>
          <View style={styles.headerCopy}>
            <View style={styles.badgeRow}>
              <View style={styles.progressBadge}>
                <Text
                  testID="onboarding-guide-progress"
                  style={styles.progressText}
                >
                  {currentStepIndex + 1} / {totalSteps}
                </Text>
              </View>
              <Text style={styles.subtitle}>初回操作ガイド</Text>
            </View>
            <Text testID="onboarding-guide-title" style={styles.title}>
              {currentStep.title}
            </Text>
          </View>

          <View style={styles.headerActions}>
            <Pressable
              testID="onboarding-guide-help-trigger"
              accessibilityRole="button"
              accessibilityLabel="ガイドの操作の説明"
              accessibilityState={{ expanded: isHelpOpen }}
              hitSlop={8}
              onPress={() => {
                setIsHelpOpen((prev) => !prev);
              }}
              style={({ pressed }) => [
                styles.helpButton,
                isHelpOpen && styles.helpButtonActive,
                pressed && styles.pressed,
              ]}
            >
              <Text
                style={[
                  styles.helpButtonText,
                  isHelpOpen && styles.helpButtonTextActive,
                ]}
              >
                ?
              </Text>
            </Pressable>

            <Pressable
              testID="onboarding-guide-close"
              accessibilityRole="button"
              accessibilityLabel="閉じる（今だけ非表示・次回ログイン時にまた表示）"
              accessibilityHint="今だけガイドを閉じます。次回ログイン時に続きから再開できます"
              hitSlop={8}
              onPress={() => {
                void close();
              }}
              style={({ pressed }) => [
                styles.closeButton,
                pressed && styles.pressed,
              ]}
            >
              <Text style={styles.closeButtonText}>×</Text>
            </Pressable>
          </View>
        </View>

        {isHelpOpen ? (
          <View
            testID="onboarding-guide-help-popover"
            accessibilityLabel="ガイドの操作の説明"
            style={styles.helpPopover}
          >
            <Text style={styles.helpPopoverText}>
              閉じる（×）は今だけ非表示にします。再読み込みや次回ログインで続きから表示します。
            </Text>
            <Text style={styles.helpPopoverText}>
              スキップは、以後このガイドを表示しません。
            </Text>
          </View>
        ) : null}

        <View style={styles.body}>
          <Text testID="onboarding-guide-description" style={styles.description}>
            {currentStep.description}
          </Text>

          {currentStep.interactionHint ? (
            <View style={styles.hintBox}>
              <Text testID="onboarding-guide-hint" style={styles.hintText}>
                {currentStep.interactionHint}
              </Text>
            </View>
          ) : null}

          {/* ステップ進捗バー */}
          <View
            style={styles.progressBarRow}
            accessibilityElementsHidden
            importantForAccessibility="no-hide-descendants"
          >
            {steps.map((step, index) => (
              <View
                key={step.id}
                style={[
                  styles.progressBarSegment,
                  index <= currentStepIndex
                    ? styles.progressBarActive
                    : styles.progressBarInactive,
                ]}
              />
            ))}
          </View>

          {errorMessage ? (
            <View style={styles.errorBox}>
              <Text
                testID="onboarding-guide-error"
                accessibilityRole="alert"
                style={styles.errorText}
              >
                {errorMessage}
              </Text>
            </View>
          ) : null}
        </View>

        <View style={styles.footer}>
          <Pressable
            testID="onboarding-guide-skip"
            accessibilityRole="button"
            accessibilityLabel="スキップ"
            accessibilityState={{ disabled: isSaving }}
            disabled={isSaving}
            onPress={() => {
              void skip();
            }}
            style={({ pressed }) => [
              styles.ghostButton,
              isSaving && styles.disabledButton,
              pressed && !isSaving && styles.pressed,
            ]}
          >
            <Text style={styles.ghostButtonText}>スキップ</Text>
          </Pressable>

          <View style={styles.navButtons}>
            <Pressable
              testID="onboarding-guide-prev"
              accessibilityRole="button"
              accessibilityLabel="戻る"
              accessibilityState={{ disabled: isFirstStep || isSaving }}
              disabled={isFirstStep || isSaving}
              onPress={() => {
                void prevStep();
              }}
              style={({ pressed }) => [
                styles.outlineButton,
                (isFirstStep || isSaving) && styles.disabledButton,
                pressed && !(isFirstStep || isSaving) && styles.pressed,
              ]}
            >
              <Text style={styles.outlineButtonText}>戻る</Text>
            </Pressable>

            {isLastStep ? (
              <Pressable
                testID="onboarding-guide-complete"
                accessibilityRole="button"
                accessibilityLabel="完了"
                accessibilityState={{ disabled: isSaving }}
                disabled={isSaving}
                onPress={() => {
                  void complete();
                }}
                style={({ pressed }) => [
                  styles.primaryButton,
                  isSaving && styles.disabledButton,
                  pressed && !isSaving && styles.pressed,
                ]}
              >
                <Text style={styles.primaryButtonText}>完了</Text>
              </Pressable>
            ) : (
              <Pressable
                testID="onboarding-guide-next"
                accessibilityRole="button"
                accessibilityLabel="次へ"
                accessibilityState={{ disabled: isSaving }}
                disabled={isSaving}
                onPress={() => {
                  void nextStep();
                }}
                style={({ pressed }) => [
                  styles.primaryButton,
                  isSaving && styles.disabledButton,
                  pressed && !isSaving && styles.pressed,
                ]}
              >
                <Text style={styles.primaryButtonText}>次へ</Text>
              </Pressable>
            )}
          </View>
        </View>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  root: {
    ...StyleSheet.absoluteFillObject,
    zIndex: 900,
    elevation: 20,
  },
  backdropSegment: {
    position: "absolute",
    backgroundColor: COLORS.backdrop,
  },
  spotlight: {
    position: "absolute",
    borderRadius: 10,
    borderWidth: 2,
    borderColor: COLORS.spotlightBorder,
    backgroundColor: "transparent",
    shadowColor: COLORS.primary,
    shadowOpacity: 0.45,
    shadowRadius: 8,
    shadowOffset: { width: 0, height: 0 },
  },
  card: {
    position: "absolute",
    borderRadius: 14,
    borderWidth: 1,
    borderColor: COLORS.cardBorder,
    backgroundColor: COLORS.cardBg,
    shadowColor: "#000000",
    shadowOpacity: 0.45,
    shadowRadius: 16,
    shadowOffset: { width: 0, height: 8 },
    elevation: 24,
    overflow: "hidden",
  },
  header: {
    flexDirection: "row",
    alignItems: "flex-start",
    justifyContent: "space-between",
    gap: 8,
    paddingHorizontal: 14,
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: COLORS.divider,
  },
  headerCopy: {
    flex: 1,
    minWidth: 0,
    gap: 6,
  },
  badgeRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
  },
  progressBadge: {
    paddingHorizontal: 8,
    paddingVertical: 2,
    borderRadius: 999,
    backgroundColor: COLORS.primaryBg,
  },
  progressText: {
    fontSize: 11,
    fontWeight: "700",
    color: COLORS.primaryText,
  },
  subtitle: {
    fontSize: 11,
    fontWeight: "600",
    color: COLORS.muted,
  },
  title: {
    fontSize: 15,
    fontWeight: "700",
    color: COLORS.text,
  },
  headerActions: {
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
  },
  helpButton: {
    width: 26,
    height: 26,
    borderRadius: 13,
    borderWidth: 1,
    borderColor: COLORS.buttonOutlineBorder,
    alignItems: "center",
    justifyContent: "center",
  },
  helpButtonActive: {
    borderColor: COLORS.spotlightBorder,
    backgroundColor: COLORS.primaryBg,
  },
  helpButtonText: {
    fontSize: 13,
    fontWeight: "700",
    color: COLORS.muted,
  },
  helpButtonTextActive: {
    color: COLORS.primaryText,
  },
  helpPopover: {
    marginHorizontal: 14,
    marginTop: 10,
    paddingHorizontal: 10,
    paddingVertical: 8,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: COLORS.cardBorder,
    backgroundColor: COLORS.hintBg,
    gap: 4,
  },
  helpPopoverText: {
    fontSize: 12,
    lineHeight: 17,
    color: COLORS.text,
  },
  closeButton: {
    width: 32,
    height: 32,
    borderRadius: 8,
    alignItems: "center",
    justifyContent: "center",
  },
  closeButtonText: {
    fontSize: 20,
    lineHeight: 22,
    fontWeight: "600",
    color: COLORS.muted,
  },
  body: {
    paddingHorizontal: 14,
    paddingVertical: 12,
    gap: 10,
  },
  description: {
    fontSize: 13,
    lineHeight: 19,
    color: COLORS.muted,
  },
  hintBox: {
    borderRadius: 8,
    backgroundColor: COLORS.hintBg,
    paddingHorizontal: 10,
    paddingVertical: 7,
  },
  hintText: {
    fontSize: 12,
    lineHeight: 17,
    color: COLORS.text,
  },
  progressBarRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
  },
  progressBarSegment: {
    flex: 1,
    height: 4,
    borderRadius: 999,
  },
  progressBarActive: {
    backgroundColor: COLORS.primary,
  },
  progressBarInactive: {
    backgroundColor: COLORS.divider,
  },
  errorBox: {
    borderRadius: 8,
    borderWidth: 1,
    borderColor: COLORS.errorBorder,
    backgroundColor: COLORS.errorBg,
    paddingHorizontal: 10,
    paddingVertical: 7,
  },
  errorText: {
    fontSize: 12,
    lineHeight: 17,
    color: COLORS.errorText,
  },
  footer: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: 8,
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderTopWidth: 1,
    borderTopColor: COLORS.divider,
  },
  navButtons: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
  },
  ghostButton: {
    minHeight: 34,
    paddingHorizontal: 10,
    borderRadius: 8,
    alignItems: "center",
    justifyContent: "center",
  },
  ghostButtonText: {
    fontSize: 13,
    fontWeight: "600",
    color: COLORS.muted,
  },
  outlineButton: {
    minHeight: 34,
    paddingHorizontal: 12,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: COLORS.buttonOutlineBorder,
    alignItems: "center",
    justifyContent: "center",
  },
  outlineButtonText: {
    fontSize: 13,
    fontWeight: "600",
    color: COLORS.text,
  },
  primaryButton: {
    minHeight: 34,
    paddingHorizontal: 14,
    borderRadius: 8,
    backgroundColor: COLORS.primary,
    alignItems: "center",
    justifyContent: "center",
  },
  primaryButtonText: {
    fontSize: 13,
    fontWeight: "700",
    color: COLORS.buttonPrimaryText,
  },
  disabledButton: {
    opacity: 0.45,
  },
  pressed: {
    opacity: 0.78,
  },
});
