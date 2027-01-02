"use client";

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import {
  Check,
  ChevronLeft,
  ChevronRight,
  SkipForward,
  Sparkles,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { HelpPopover } from "@/components/ui/help-popover";
import { useOnboardingGuide } from "@/hooks/use-onboarding-guide";
import {
  computeGuideCardPosition,
  computeSpotlightRect,
  type RectBox,
  type ViewportSize,
} from "@/lib/onboarding-guide/positioning";
import { WEB_ONBOARDING_GUIDE_STEPS } from "@/lib/onboarding-guide/steps";
import type {
  OnboardingGuideStep,
  OnboardingGuideStepContent,
} from "@/lib/onboarding-guide/types";

export type OnboardingGuideOverlayProps = {
  /** 現在の認証済みユーザー ID（未ログイン時は非表示） */
  userId?: string | null;
  /** 初期パスワード変更必須セッション中は表示しない */
  passwordResetRequired?: boolean;
  /** ガイドステップ定義（省略時は WebUI 標準ステップを使用） */
  steps?: readonly OnboardingGuideStep[];
};

const DEFAULT_CARD_SIZE = { width: 340, height: 224 };
const SPOTLIGHT_PADDING = 6;
const SPOTLIGHT_RADIUS = 10;

function readViewportSize(): ViewportSize {
  if (typeof window === "undefined") {
    return { width: 1280, height: 720 };
  }
  return {
    width: window.innerWidth || 1280,
    height: window.innerHeight || 720,
  };
}

function findVisibleTargetElement(selector: string): HTMLElement | null {
  if (typeof document === "undefined" || !selector.trim()) return null;
  try {
    const candidates = document.querySelectorAll<HTMLElement>(selector);
    for (const element of candidates) {
      const rect = element.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        return element;
      }
    }
    return null;
  } catch {
    return null;
  }
}

/** 表示中の対象と、それに対応する説明を選ぶ（非表示なら fallback を試す）。 */
function resolveStepTarget(step: OnboardingGuideStep): {
  content: OnboardingGuideStepContent;
  element: HTMLElement | null;
} {
  const primary = findVisibleTargetElement(step.selector);
  if (primary || !step.fallback) return { content: step, element: primary };
  const alternative = findVisibleTargetElement(step.fallback.selector);
  return alternative
    ? { content: step.fallback, element: alternative }
    : { content: step, element: null };
}

export function OnboardingGuideOverlay({
  userId,
  passwordResetRequired = false,
  steps = WEB_ONBOARDING_GUIDE_STEPS,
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
  } = useOnboardingGuide({
    userId,
    passwordResetRequired,
    steps,
  });

  const maskId = useId();
  const titleId = useId();
  const descriptionId = useId();
  const cardRef = useRef<HTMLDivElement>(null);

  const [measurement, setMeasurement] = useState<{
    stepId: string;
    content: OnboardingGuideStepContent;
    spotlight: RectBox | null;
    viewport: ViewportSize;
    cardSize: { width: number; height: number };
  } | null>(null);

  const measure = useCallback(() => {
    if (!isOpen || !currentStep) return;
    const viewport = readViewportSize();
    const { content, element: targetEl } = resolveStepTarget(currentStep);
    let spotlight: RectBox | null = null;
    if (targetEl) {
      const rect = targetEl.getBoundingClientRect();
      spotlight = computeSpotlightRect(
        {
          top: rect.top,
          left: rect.left,
          width: rect.width,
          height: rect.height,
        },
        viewport,
        SPOTLIGHT_PADDING,
      );
    }
    const cardRect = cardRef.current?.getBoundingClientRect();
    const cardSize =
      cardRect && cardRect.width > 0 && cardRect.height > 0
        ? { width: cardRect.width, height: cardRect.height }
        : DEFAULT_CARD_SIZE;

    setMeasurement((prev) => {
      if (
        prev &&
        prev.stepId === currentStep.id &&
        prev.content === content &&
        prev.viewport.width === viewport.width &&
        prev.viewport.height === viewport.height &&
        prev.cardSize.width === cardSize.width &&
        prev.cardSize.height === cardSize.height &&
        prev.spotlight?.top === spotlight?.top &&
        prev.spotlight?.left === spotlight?.left &&
        prev.spotlight?.width === spotlight?.width &&
        prev.spotlight?.height === spotlight?.height
      ) {
        return prev;
      }
      return {
        stepId: currentStep.id,
        content,
        spotlight,
        viewport,
        cardSize,
      };
    });
  }, [currentStep, isOpen]);

  useEffect(() => {
    if (!isOpen || !currentStep || typeof window === "undefined") return;

    let rafId = window.requestAnimationFrame(() => {
      const targetEl = resolveStepTarget(currentStep).element;
      if (targetEl && typeof targetEl.scrollIntoView === "function") {
        const rect = targetEl.getBoundingClientRect();
        const outsideViewport =
          rect.bottom < 0 ||
          rect.top > window.innerHeight ||
          rect.right < 0 ||
          rect.left > window.innerWidth;
        if (outsideViewport) {
          targetEl.scrollIntoView({ block: "nearest", inline: "nearest" });
        }
      }
      measure();
    });

    const scheduleMeasure = () => {
      window.cancelAnimationFrame(rafId);
      rafId = window.requestAnimationFrame(measure);
    };

    window.addEventListener("resize", scheduleMeasure);
    window.addEventListener("scroll", scheduleMeasure, true);

    const resizeObserver =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(scheduleMeasure)
        : null;
    const targetEl = resolveStepTarget(currentStep).element;
    if (resizeObserver) {
      if (targetEl) resizeObserver.observe(targetEl);
      if (cardRef.current) resizeObserver.observe(cardRef.current);
      if (document.body) resizeObserver.observe(document.body);
    }

    const mutationObserver =
      typeof MutationObserver !== "undefined"
        ? new MutationObserver(scheduleMeasure)
        : null;
    if (mutationObserver && document.body) {
      mutationObserver.observe(document.body, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["class", "style", "data-sidebar-state", "data-state"],
      });
    }

    return () => {
      window.cancelAnimationFrame(rafId);
      window.removeEventListener("resize", scheduleMeasure);
      window.removeEventListener("scroll", scheduleMeasure, true);
      resizeObserver?.disconnect();
      mutationObserver?.disconnect();
    };
  }, [currentStep, isOpen, measure]);

  // Escape キーで現在セッションのガイドを閉じる（他ダイアログ処理済みのイベントは尊重する）
  useEffect(() => {
    if (!isOpen || typeof window === "undefined") return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      const openDialog = document.querySelector(
        '[role="dialog"]:not([data-testid="onboarding-guide-card"])',
      );
      if (openDialog) return;
      void close();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [close, isOpen]);

  const activeMeasurement =
    currentStep && measurement?.stepId === currentStep.id ? measurement : null;

  const viewport = activeMeasurement?.viewport ?? readViewportSize();
  const spotlight = activeMeasurement?.spotlight ?? null;
  const cardSize = activeMeasurement?.cardSize ?? DEFAULT_CARD_SIZE;
  const content = activeMeasurement?.content ?? currentStep;

  const cardPosition = useMemo(
    () =>
      computeGuideCardPosition(
        spotlight,
        cardSize,
        viewport,
        content?.placement ?? "bottom",
      ),
    [cardSize, content?.placement, spotlight, viewport],
  );

  if (!isOpen || !currentStep || !content) {
    return null;
  }

  const isFirstStep = currentStepIndex <= 0;
  const isLastStep = currentStepIndex >= totalSteps - 1;

  return (
    <div
      data-testid="onboarding-guide-root"
      data-onboarding-step={currentStep.id}
      data-onboarding-step-index={String(currentStepIndex)}
      className="pointer-events-none fixed inset-0 z-[45]"
    >
      {/* 暗幕: 強調領域だけを切り抜いた SVG マスク。pointer-events: none で対象 UI を直接操作可能に保つ */}
      <svg
        data-testid="onboarding-guide-backdrop"
        aria-hidden="true"
        className="pointer-events-none fixed inset-0 h-full w-full"
        width={viewport.width}
        height={viewport.height}
        viewBox={`0 0 ${viewport.width} ${viewport.height}`}
        preserveAspectRatio="none"
      >
        <defs>
          <mask id={maskId}>
            <rect
              x="0"
              y="0"
              width={viewport.width}
              height={viewport.height}
              fill="white"
            />
            {spotlight && (
              <rect
                x={spotlight.left}
                y={spotlight.top}
                width={spotlight.width}
                height={spotlight.height}
                rx={SPOTLIGHT_RADIUS}
                ry={SPOTLIGHT_RADIUS}
                fill="black"
              />
            )}
          </mask>
        </defs>
        <rect
          x="0"
          y="0"
          width={viewport.width}
          height={viewport.height}
          fill="rgba(10, 14, 24, 0.58)"
          mask={`url(#${maskId})`}
        />
      </svg>

      {/* 強調枠: 対象 UI の周囲を明るく縁取りする（クリックを奪わない） */}
      {spotlight && (
        <div
          data-testid="onboarding-guide-spotlight"
          aria-hidden="true"
          className="pointer-events-none fixed rounded-[10px] border-2 border-primary shadow-[0_0_0_4px_color-mix(in_srgb,var(--primary)_28%,transparent)] transition-[top,left,width,height] duration-200 ease-out"
          style={{
            top: spotlight.top,
            left: spotlight.left,
            width: spotlight.width,
            height: spotlight.height,
          }}
        />
      )}

      {/* ガイドカード: ここだけ pointer-events-auto で操作を受け付ける */}
      <section
        ref={cardRef}
        role="dialog"
        aria-modal="false"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
        data-testid="onboarding-guide-card"
        data-placement={cardPosition.placement}
        className="pointer-events-auto fixed z-[46] w-[min(340px,calc(100vw-24px))] rounded-xl border border-border bg-card text-card-foreground shadow-2xl ring-1 ring-primary/20 transition-[top,left] duration-200 ease-out"
        style={{
          top: cardPosition.top,
          left: cardPosition.left,
        }}
      >
        <div className="flex items-start justify-between gap-2 border-b border-border/70 px-4 py-3">
          <div className="min-w-0 space-y-1">
            <div className="flex items-center gap-2">
              <span
                data-testid="onboarding-guide-progress"
                className="inline-flex items-center gap-1 rounded-full bg-primary/15 px-2 py-0.5 text-[11px] font-semibold tabular-nums text-primary"
              >
                <Sparkles className="size-3" aria-hidden="true" />
                <span>
                  {currentStepIndex + 1} / {totalSteps}
                </span>
              </span>
              <span className="text-[11px] font-medium text-muted-foreground">
                初回操作ガイド
              </span>
            </div>
            <h2
              id={titleId}
              className="text-sm font-semibold leading-snug text-foreground"
            >
              {content.title}
            </h2>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <HelpPopover label="ガイドの操作" align="end">
              <p>閉じる（×）は今だけ非表示にします。再読み込みや次回ログインで続きから表示します。</p>
              <p>スキップは、以後このガイドを表示しません。</p>
            </HelpPopover>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="size-7 text-muted-foreground hover:text-foreground"
              aria-label="閉じる（今だけ非表示・次回ログイン時にまた表示）"
              onClick={() => void close()}
            >
              <X className="size-4" aria-hidden="true" />
            </Button>
          </div>
        </div>

        <div className="space-y-3 px-4 py-3">
          <p
            id={descriptionId}
            className="text-xs leading-relaxed text-muted-foreground"
          >
            {content.description}
          </p>

          {content.interactionHint && (
            <p className="rounded-md bg-muted/60 px-2.5 py-1.5 text-[11px] text-foreground/85">
              {content.interactionHint}
            </p>
          )}

          {/* ステップ進捗インジケータ */}
          <div
            className="flex items-center gap-1.5"
            aria-hidden="true"
          >
            {steps.map((step, index) => (
              <span
                key={step.id}
                className={`h-1.5 flex-1 rounded-full transition-colors ${
                  index <= currentStepIndex ? "bg-primary" : "bg-muted"
                }`}
              />
            ))}
          </div>

          {errorMessage && (
            <p
              role="alert"
              data-testid="onboarding-guide-error"
              className="rounded-md border border-destructive/40 bg-destructive/10 px-2.5 py-1.5 text-[11px] text-destructive"
            >
              {errorMessage}
            </p>
          )}
        </div>

        <div className="flex items-center justify-between gap-2 border-t border-border/70 px-4 py-2.5">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-7 px-2 text-xs text-muted-foreground hover:text-foreground"
            disabled={isSaving}
            onClick={() => void skip()}
          >
            <SkipForward className="mr-1 size-3.5" aria-hidden="true" />
            スキップ
          </Button>

          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-7 px-2.5 text-xs"
              disabled={isFirstStep || isSaving}
              onClick={() => void prevStep()}
            >
              <ChevronLeft className="mr-0.5 size-3.5" aria-hidden="true" />
              戻る
            </Button>
            {isLastStep ? (
              <Button
                type="button"
                size="sm"
                className="h-7 px-3 text-xs"
                disabled={isSaving}
                onClick={() => void complete()}
              >
                <Check className="mr-1 size-3.5" aria-hidden="true" />
                完了
              </Button>
            ) : (
              <Button
                type="button"
                size="sm"
                className="h-7 px-3 text-xs"
                disabled={isSaving}
                onClick={() => void nextStep()}
              >
                次へ
                <ChevronRight className="ml-0.5 size-3.5" aria-hidden="true" />
              </Button>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
