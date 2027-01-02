"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useUserSettings } from "@/contexts/user-settings-context";
import {
  clampGuideStep,
  extractOnboardingGuideState,
  ONBOARDING_GUIDE_KEY,
  ONBOARDING_GUIDE_VERSION,
  resolveInitialGuideStep,
  shouldShowOnboardingGuide,
  type OnboardingGuidePatch,
  type OnboardingGuideState,
  type OnboardingGuideStep,
} from "@/lib/onboarding-guide/types";
import { WEB_ONBOARDING_GUIDE_STEPS } from "@/lib/onboarding-guide/steps";
import {
  broadcastOnboardingGuideSync,
  createOnboardingGuideSyncNonce,
  OPEN_ONBOARDING_GUIDE_EVENT,
  subscribeOnboardingGuideSync,
} from "@/lib/onboarding-guide/sync";

export type UseOnboardingGuideOptions = {
  /** 現在の認証済みユーザー ID。null/未指定の間は自動表示しない。 */
  userId?: string | null;
  /** 初期パスワード変更必須セッション中はガイドを表示しない。 */
  passwordResetRequired?: boolean;
  /** ガイドステップ定義（省略時は WebUI 既定ステップを使用）。 */
  steps?: readonly OnboardingGuideStep[];
};

export type UseOnboardingGuideResult = {
  /** ガイドを表示すべきか */
  isOpen: boolean;
  /** 現在のステップ（0 始まり） */
  currentStepIndex: number;
  /** 総ステップ数 */
  totalSteps: number;
  /** 現在のステップ定義 */
  currentStep: OnboardingGuideStep | null;
  /** サーバーから取得した最新のガイド状態 */
  serverState: OnboardingGuideState | null;
  /** サーバーへの保存処理中か */
  isSaving: boolean;
  /** 保存失敗時のエラーメッセージ */
  errorMessage: string | null;
  /** 次へ進む（最終ステップでは完了扱い） */
  nextStep: () => Promise<void>;
  /** 前のステップへ戻る */
  prevStep: () => Promise<void>;
  /** 完了してサーバーへ永続化する */
  complete: () => Promise<void>;
  /** スキップしてサーバーへ永続化する */
  skip: () => Promise<void>;
  /** 今だけ閉じる（completed/skipped は立てず現在ステップのみ保存） */
  close: () => Promise<void>;
  /** ガイドを手動で再表示する */
  reopen: () => void;
};

function stateSignature(state: OnboardingGuideState | null): string {
  if (!state) return "none";
  return [
    state.version,
    state.completed ? "1" : "0",
    state.skipped ? "1" : "0",
    state.current_step,
    state.updated_at ?? "",
  ].join("|");
}

export function useOnboardingGuide(
  options: UseOnboardingGuideOptions = {},
): UseOnboardingGuideResult {
  const {
    userId: explicitUserId,
    passwordResetRequired = false,
    steps = WEB_ONBOARDING_GUIDE_STEPS,
  } = options;

  const {
    settings,
    userId: contextUserId,
    settingsReady,
    refresh,
    patch,
  } = useUserSettings();

  const effectiveUserId =
    explicitUserId !== undefined ? explicitUserId : (contextUserId ?? null);

  const isEligible = Boolean(effectiveUserId) && !passwordResetRequired && steps.length > 0;

  // settings は最後に取得・保存できたサーバー正本。保存失敗や再取得中に
  // 読込状態が error / loading になっても、ガイドとエラー表示を消さない。
  // 一度も取得できていない場合は onboarding_guide が無いため表示しない。
  const serverState = useMemo(
    () =>
      isEligible && settingsReady
        ? extractOnboardingGuideState(settings)
        : null,
    [isEligible, settings, settingsReady],
  );

  const serverSig = useMemo(() => stateSignature(serverState), [serverState]);

  // ユーザー ID に紐付けたセッション一時状態。userId が変わると自動的にリセットされる。
  const [closedForUserId, setClosedForUserId] = useState<string | null>(null);
  const [manualOpenForUserId, setManualOpenForUserId] = useState<string | null>(null);
  const [optimisticStepState, setOptimisticStepState] = useState<{
    userId: string;
    baseSig: string;
    step: number;
  } | null>(null);
  const [savingForUserId, setSavingForUserId] = useState<string | null>(null);
  const [errorState, setErrorState] = useState<{
    userId: string;
    message: string;
  } | null>(null);

  const activeUserIdRef = useRef<string | null>(effectiveUserId);
  const mutationSeqRef = useRef(0);
  const ownNoncesRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    activeUserIdRef.current = effectiveUserId;
    mutationSeqRef.current += 1;
  }, [effectiveUserId]);

  const closedForSession =
    Boolean(effectiveUserId) && closedForUserId === effectiveUserId;
  const manualOpen =
    Boolean(effectiveUserId) && manualOpenForUserId === effectiveUserId;
  const isSaving =
    Boolean(effectiveUserId) && savingForUserId === effectiveUserId;
  const errorMessage =
    effectiveUserId && errorState?.userId === effectiveUserId
      ? errorState.message
      : null;

  const shouldAutoOpen =
    isEligible &&
    !closedForSession &&
    shouldShowOnboardingGuide(serverState, ONBOARDING_GUIDE_VERSION);

  const isOpen = isEligible && (shouldAutoOpen || manualOpen);

  const resolvedServerStep = useMemo(() => {
    if (!serverState) return 0;
    return resolveInitialGuideStep(
      serverState,
      steps.length,
      ONBOARDING_GUIDE_VERSION,
    );
  }, [serverState, steps.length]);

  const currentStepIndex = useMemo(() => {
    if (
      effectiveUserId &&
      optimisticStepState &&
      optimisticStepState.userId === effectiveUserId &&
      optimisticStepState.baseSig === serverSig
    ) {
      return clampGuideStep(optimisticStepState.step, steps.length);
    }
    return resolvedServerStep;
  }, [effectiveUserId, optimisticStepState, resolvedServerStep, serverSig, steps.length]);

  const currentStep = isOpen ? (steps[currentStepIndex] ?? null) : null;

  const recordAndBroadcastSync = useCallback((targetUserId: string) => {
    const nonce = createOnboardingGuideSyncNonce();
    ownNoncesRef.current.add(nonce);
    if (ownNoncesRef.current.size > 32) {
      const first = ownNoncesRef.current.values().next().value;
      if (first) ownNoncesRef.current.delete(first);
    }
    broadcastOnboardingGuideSync(targetUserId, nonce);
  }, []);

  // 同時タブ更新シグナル（BroadcastChannel / storage）とタブ復帰時にサーバー正本を再取得する。
  useEffect(() => {
    if (!isEligible || !effectiveUserId) return;
    return subscribeOnboardingGuideSync({
      userId: effectiveUserId,
      ignoreNonce: (nonce) => ownNoncesRef.current.has(nonce),
      onRemoteUpdate: () => {
        refresh();
      },
      refreshOnVisibility: true,
    });
  }, [effectiveUserId, isEligible, refresh]);

  // 外部からの手動再表示イベント（テスト・将来のヘルプメニュー向け）
  useEffect(() => {
    if (!isEligible || !effectiveUserId || typeof window === "undefined") return;
    const onOpenGuide = () => {
      setClosedForUserId((prev) => (prev === effectiveUserId ? null : prev));
      setManualOpenForUserId(effectiveUserId);
      setErrorState(null);
      refresh();
    };
    window.addEventListener(OPEN_ONBOARDING_GUIDE_EVENT, onOpenGuide);
    return () => {
      window.removeEventListener(OPEN_ONBOARDING_GUIDE_EVENT, onOpenGuide);
    };
  }, [effectiveUserId, isEligible, refresh]);

  const persistPatch = useCallback(
    async (
      guidePatch: OnboardingGuidePatch,
      options?: { silentError?: boolean },
    ): Promise<boolean> => {
      const ownerUserId = activeUserIdRef.current;
      if (!ownerUserId || passwordResetRequired) return false;

      const seq = ++mutationSeqRef.current;
      setSavingForUserId(ownerUserId);
      if (!options?.silentError) {
        setErrorState(null);
      }

      try {
        await patch({
          [ONBOARDING_GUIDE_KEY]: {
            version: ONBOARDING_GUIDE_VERSION,
            ...guidePatch,
          },
        });
        if (activeUserIdRef.current !== ownerUserId) {
          return false;
        }
        recordAndBroadcastSync(ownerUserId);
        return true;
      } catch {
        if (
          activeUserIdRef.current === ownerUserId &&
          mutationSeqRef.current === seq &&
          !options?.silentError
        ) {
          setErrorState({
            userId: ownerUserId,
            message: "ガイド状態の保存に失敗しました。再試行してください。",
          });
        }
        return false;
      } finally {
        if (
          activeUserIdRef.current === ownerUserId &&
          mutationSeqRef.current === seq
        ) {
          setSavingForUserId(null);
        }
      }
    },
    [passwordResetRequired, patch, recordAndBroadcastSync],
  );

  const moveToStep = useCallback(
    async (targetStep: number) => {
      if (!effectiveUserId || steps.length === 0) return;
      const clamped = clampGuideStep(targetStep, steps.length);
      setOptimisticStepState({
        userId: effectiveUserId,
        baseSig: serverSig,
        step: clamped,
      });
      const ok = await persistPatch({ current_step: clamped });
      if (!ok && activeUserIdRef.current === effectiveUserId) {
        setOptimisticStepState(null);
      }
    },
    [effectiveUserId, persistPatch, serverSig, steps.length],
  );

  const complete = useCallback(async () => {
    if (!effectiveUserId || steps.length === 0) return;
    const lastStep = Math.max(0, steps.length - 1);
    const ok = await persistPatch({
      completed: true,
      skipped: false,
      current_step: lastStep,
    });
    if (ok && activeUserIdRef.current === effectiveUserId) {
      setManualOpenForUserId(null);
      setClosedForUserId(null);
      setOptimisticStepState(null);
    }
  }, [effectiveUserId, persistPatch, steps.length]);

  const nextStep = useCallback(async () => {
    if (steps.length === 0) return;
    if (currentStepIndex >= steps.length - 1) {
      await complete();
      return;
    }
    await moveToStep(currentStepIndex + 1);
  }, [complete, currentStepIndex, moveToStep, steps.length]);

  const prevStep = useCallback(async () => {
    if (currentStepIndex <= 0) return;
    await moveToStep(currentStepIndex - 1);
  }, [currentStepIndex, moveToStep]);

  const skip = useCallback(async () => {
    if (!effectiveUserId) return;
    const ok = await persistPatch({
      skipped: true,
      current_step: currentStepIndex,
    });
    if (ok && activeUserIdRef.current === effectiveUserId) {
      setManualOpenForUserId(null);
      setClosedForUserId(null);
      setOptimisticStepState(null);
    }
  }, [currentStepIndex, effectiveUserId, persistPatch]);

  const close = useCallback(async () => {
    if (!effectiveUserId) return;
    // 「閉じる」は現在セッションの表示だけを終了し、completed / skipped は変更しない。
    setClosedForUserId(effectiveUserId);
    setManualOpenForUserId(null);
    setErrorState(null);
    if (
      serverState &&
      !serverState.completed &&
      !serverState.skipped &&
      serverState.current_step !== currentStepIndex
    ) {
      await persistPatch(
        { current_step: currentStepIndex },
        { silentError: true },
      );
    }
  }, [currentStepIndex, effectiveUserId, persistPatch, serverState]);

  const reopen = useCallback(() => {
    if (!isEligible || !effectiveUserId) return;
    setClosedForUserId((prev) => (prev === effectiveUserId ? null : prev));
    setManualOpenForUserId(effectiveUserId);
    setErrorState(null);
    refresh();
  }, [effectiveUserId, isEligible, refresh]);

  return {
    isOpen,
    currentStepIndex,
    totalSteps: steps.length,
    currentStep,
    serverState,
    isSaving,
    errorMessage,
    nextStep,
    prevStep,
    complete,
    skip,
    close,
    reopen,
  };
}
