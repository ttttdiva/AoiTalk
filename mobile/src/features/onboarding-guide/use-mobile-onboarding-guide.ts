import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AppState } from "react-native";
import { usePathname } from "expo-router";
import { useAuth } from "../../contexts/AuthContext";
import { hasAoiTalkNetworkPath, useNetworkStore } from "../../stores/network";
import {
  fetchOnboardingGuideState,
  patchOnboardingGuideState,
} from "./api";
import { MOBILE_ONBOARDING_GUIDE_STEPS } from "./steps";
import {
  clampGuideStep,
  ONBOARDING_GUIDE_VERSION,
  resolveInitialGuideStep,
  shouldShowOnboardingGuide,
  type OnboardingGuidePatch,
  type OnboardingGuideState,
  type OnboardingGuideStep,
} from "./types";

export type OnboardingGuideLoadStatus =
  | "idle"
  | "loading"
  | "ready"
  | "offline"
  | "error";

export type UseMobileOnboardingGuideOptions = {
  /** 初期パスワード変更必須セッション中はガイドを表示しない */
  passwordResetRequired?: boolean;
  /** ガイドステップ定義（省略時は Native Mobile 既定ステップを使用） */
  steps?: readonly OnboardingGuideStep[];
};

export type UseMobileOnboardingGuideResult = {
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
  /** サーバー状態取得ステータス */
  loadStatus: OnboardingGuideLoadStatus;
  /** サーバーへの保存処理中か */
  isSaving: boolean;
  /** 保存失敗・オフライン時のエラーメッセージ */
  errorMessage: string | null;
  /** サーバー正本を再取得する */
  refresh: () => Promise<void>;
  /** 次へ進む（最終ステップでは完了扱い） */
  nextStep: () => Promise<void>;
  /** 前のステップへ戻る */
  prevStep: () => Promise<void>;
  /** 完了してサーバーへ永続化する */
  complete: () => Promise<void>;
  /** スキップしてサーバーへ永続化する */
  skip: () => Promise<void>;
  /** 今だけ閉じる（completed/skipped は立てず現在ステップのみ可能な範囲で保存） */
  close: () => Promise<void>;
  /** ガイドを手動で再表示する */
  reopen: () => void;
};

const OFFLINE_SAVE_ERROR_MESSAGE =
  "オフラインのためガイド状態をサーバーへ保存できません。接続回復後に再試行するか、「閉じる」で一時的に閉じてください。";
const SAVE_ERROR_MESSAGE =
  "ガイド状態の保存に失敗しました。再試行するか、「閉じる」で一時的に閉じてください。";

function isAuthRoute(pathname: string | null | undefined): boolean {
  if (!pathname) return false;
  return /^\/(?:\(auth\)(?:\/|$)|login(?:\/|$))/.test(pathname);
}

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

function buildAuthScopeKey(
  isAuthenticated: boolean,
  isLoading: boolean,
  reauthRequired: boolean,
  userId: string | null | undefined,
  serverFingerprint: string | null | undefined,
): string | null {
  if (isLoading || !isAuthenticated || reauthRequired) return null;
  const normalizedUserId = typeof userId === "string" ? userId.trim() : "";
  if (!normalizedUserId) return null;
  const normalizedServer =
    typeof serverFingerprint === "string" ? serverFingerprint.trim() : "";
  return normalizedServer
    ? `${normalizedServer}::${normalizedUserId}`
    : normalizedUserId;
}

export function useMobileOnboardingGuide(
  options: UseMobileOnboardingGuideOptions = {},
): UseMobileOnboardingGuideResult {
  const {
    passwordResetRequired = false,
    steps = MOBILE_ONBOARDING_GUIDE_STEPS,
  } = options;

  const {
    isLoading,
    isAuthenticated,
    reauthRequired,
    user,
    authServerFingerprint,
  } = useAuth();
  const pathname = usePathname();
  const connected = useNetworkStore((state) => state.connected !== false);
  const serverReachable = useNetworkStore((state) => state.serverReachable === true);

  const scopeKey = buildAuthScopeKey(
    isAuthenticated,
    isLoading,
    reauthRequired,
    user?.user_id,
    authServerFingerprint,
  );
  const routeBlocked = isAuthRoute(pathname);
  const isEligible =
    Boolean(scopeKey) && !passwordResetRequired && !routeBlocked && steps.length > 0;

  // すべてのセッション状態を scopeKey（ユーザー＋接続先）に紐付け、
  // ログアウトや別ユーザー切替で前のユーザーの状態が一切残らないようにする。
  const [serverSnapshot, setServerSnapshot] = useState<{
    scopeKey: string;
    state: OnboardingGuideState | null;
    status: OnboardingGuideLoadStatus;
  } | null>(null);
  const [closedForScope, setClosedForScope] = useState<string | null>(null);
  const [manualOpenForScope, setManualOpenForScope] = useState<string | null>(null);
  const [optimisticStepState, setOptimisticStepState] = useState<{
    scopeKey: string;
    baseSig: string;
    step: number;
  } | null>(null);
  const [savingForScope, setSavingForScope] = useState<string | null>(null);
  const [errorState, setErrorState] = useState<{
    scopeKey: string;
    message: string;
  } | null>(null);

  const activeScopeRef = useRef<string | null>(scopeKey);
  const fetchSeqRef = useRef(0);
  const mutationSeqRef = useRef(0);

  useEffect(() => {
    activeScopeRef.current = scopeKey;
    fetchSeqRef.current += 1;
    mutationSeqRef.current += 1;
    // ログアウト・別ユーザー切替時は即座にメモリ上の全状態を破棄する
    setServerSnapshot((prev) => (prev?.scopeKey === scopeKey ? prev : null));
    setClosedForScope((prev) => (prev === scopeKey ? prev : null));
    setManualOpenForScope((prev) => (prev === scopeKey ? prev : null));
    setOptimisticStepState((prev) => (prev?.scopeKey === scopeKey ? prev : null));
    setSavingForScope((prev) => (prev === scopeKey ? prev : null));
    setErrorState((prev) => (prev?.scopeKey === scopeKey ? prev : null));
  }, [scopeKey]);

  const serverState =
    scopeKey && serverSnapshot?.scopeKey === scopeKey
      ? serverSnapshot.state
      : null;
  const loadStatus: OnboardingGuideLoadStatus =
    scopeKey && serverSnapshot?.scopeKey === scopeKey
      ? serverSnapshot.status
      : "idle";
  const serverSig = useMemo(() => stateSignature(serverState), [serverState]);

  const refresh = useCallback(async () => {
    const ownerScope = activeScopeRef.current;
    if (!ownerScope || passwordResetRequired || steps.length === 0) return;

    if (!hasAoiTalkNetworkPath()) {
      setServerSnapshot((prev) => {
        if (prev && prev.scopeKey === ownerScope && prev.state !== null) {
          return prev;
        }
        return { scopeKey: ownerScope, state: null, status: "offline" };
      });
      return;
    }

    const seq = ++fetchSeqRef.current;
    setServerSnapshot((prev) => {
      if (prev && prev.scopeKey === ownerScope && prev.state !== null) {
        return prev;
      }
      return { scopeKey: ownerScope, state: null, status: "loading" };
    });

    try {
      const nextState = await fetchOnboardingGuideState();
      if (
        activeScopeRef.current !== ownerScope ||
        fetchSeqRef.current !== seq
      ) {
        return;
      }
      setServerSnapshot({
        scopeKey: ownerScope,
        state: nextState,
        status: "ready",
      });
    } catch {
      if (
        activeScopeRef.current !== ownerScope ||
        fetchSeqRef.current !== seq
      ) {
        return;
      }
      setServerSnapshot((prev) => {
        if (prev && prev.scopeKey === ownerScope && prev.state !== null) {
          return prev;
        }
        return {
          scopeKey: ownerScope,
          state: null,
          status: hasAoiTalkNetworkPath() ? "error" : "offline",
        };
      });
    }
  }, [passwordResetRequired, steps.length]);

  // 認証済みユーザー確定時およびオフライン→オンライン復帰時にサーバー正本を取得する
  useEffect(() => {
    if (!scopeKey || passwordResetRequired || steps.length === 0) return;
    if (!connected) {
      setServerSnapshot((prev) => {
        if (prev && prev.scopeKey === scopeKey && prev.state !== null) {
          return prev;
        }
        return { scopeKey, state: null, status: "offline" };
      });
      return;
    }
    void refresh();
  }, [connected, passwordResetRequired, refresh, scopeKey, steps.length]);

  // サーバー一時到達不可からの疎通回復時に、未取得だったガイド状態を再取得する
  const prevServerReachableRef = useRef(serverReachable);
  useEffect(() => {
    const becameReachable = serverReachable && !prevServerReachableRef.current;
    prevServerReachableRef.current = serverReachable;
    if (!becameReachable) return;
    if (!scopeKey || passwordResetRequired || steps.length === 0) return;
    if (loadStatus === "error" || loadStatus === "offline") {
      void refresh();
    }
  }, [loadStatus, passwordResetRequired, refresh, scopeKey, serverReachable, steps.length]);

  // 別端末・Web 側での完了/スキップをフォアグラウンド復帰時に反映する
  useEffect(() => {
    if (!scopeKey || passwordResetRequired || steps.length === 0) return;
    let wasActive = AppState.currentState === "active";
    const subscription = AppState.addEventListener("change", (nextState) => {
      const isNowActive = nextState === "active";
      if (isNowActive && !wasActive) {
        void refresh();
      }
      wasActive = isNowActive;
    });
    return () => subscription.remove();
  }, [passwordResetRequired, refresh, scopeKey, steps.length]);

  const closedForSession = Boolean(scopeKey) && closedForScope === scopeKey;
  const manualOpen = Boolean(scopeKey) && manualOpenForScope === scopeKey;
  const isSaving = Boolean(scopeKey) && savingForScope === scopeKey;
  const errorMessage =
    scopeKey && errorState?.scopeKey === scopeKey ? errorState.message : null;

  const shouldAutoOpen =
    isEligible &&
    loadStatus === "ready" &&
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
      scopeKey &&
      optimisticStepState &&
      optimisticStepState.scopeKey === scopeKey &&
      optimisticStepState.baseSig === serverSig
    ) {
      return clampGuideStep(optimisticStepState.step, steps.length);
    }
    return resolvedServerStep;
  }, [optimisticStepState, resolvedServerStep, scopeKey, serverSig, steps.length]);

  const currentStep = isOpen ? (steps[currentStepIndex] ?? null) : null;

  const persistPatch = useCallback(
    async (
      guidePatch: OnboardingGuidePatch,
      patchOptions?: { silentError?: boolean },
    ): Promise<boolean> => {
      const ownerScope = activeScopeRef.current;
      if (!ownerScope || passwordResetRequired) return false;

      if (!hasAoiTalkNetworkPath()) {
        if (!patchOptions?.silentError) {
          setErrorState({
            scopeKey: ownerScope,
            message: OFFLINE_SAVE_ERROR_MESSAGE,
          });
        }
        return false;
      }

      const seq = ++mutationSeqRef.current;
      setSavingForScope(ownerScope);
      if (!patchOptions?.silentError) {
        setErrorState(null);
      }

      try {
        const updated = await patchOnboardingGuideState(guidePatch);
        if (activeScopeRef.current !== ownerScope) {
          return false;
        }
        if (updated) {
          // このパッチより古い GET 応答で上書きされないよう fetch シーケンスを進める
          fetchSeqRef.current += 1;
          setServerSnapshot({
            scopeKey: ownerScope,
            state: updated,
            status: "ready",
          });
        }
        return true;
      } catch {
        if (
          activeScopeRef.current === ownerScope &&
          mutationSeqRef.current === seq &&
          !patchOptions?.silentError
        ) {
          setErrorState({
            scopeKey: ownerScope,
            message: hasAoiTalkNetworkPath()
              ? SAVE_ERROR_MESSAGE
              : OFFLINE_SAVE_ERROR_MESSAGE,
          });
        }
        return false;
      } finally {
        if (
          activeScopeRef.current === ownerScope &&
          mutationSeqRef.current === seq
        ) {
          setSavingForScope(null);
        }
      }
    },
    [passwordResetRequired],
  );

  const moveToStep = useCallback(
    async (targetStep: number) => {
      if (!scopeKey || steps.length === 0) return;
      const clamped = clampGuideStep(targetStep, steps.length);
      if (!hasAoiTalkNetworkPath()) {
        setErrorState({
          scopeKey,
          message: OFFLINE_SAVE_ERROR_MESSAGE,
        });
        return;
      }
      setOptimisticStepState({
        scopeKey,
        baseSig: serverSig,
        step: clamped,
      });
      const ok = await persistPatch({ current_step: clamped });
      if (!ok && activeScopeRef.current === scopeKey) {
        setOptimisticStepState((prev) =>
          prev && prev.scopeKey === scopeKey && prev.baseSig === serverSig
            ? null
            : prev,
        );
      }
    },
    [persistPatch, scopeKey, serverSig, steps.length],
  );

  const complete = useCallback(async () => {
    if (!scopeKey || steps.length === 0) return;
    const lastStep = Math.max(0, steps.length - 1);
    const ok = await persistPatch({
      completed: true,
      skipped: false,
      current_step: lastStep,
    });
    if (ok && activeScopeRef.current === scopeKey) {
      setManualOpenForScope(null);
      setClosedForScope(null);
      setOptimisticStepState(null);
    }
  }, [persistPatch, scopeKey, steps.length]);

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
    if (!scopeKey) return;
    const ok = await persistPatch({
      skipped: true,
      current_step: currentStepIndex,
    });
    if (ok && activeScopeRef.current === scopeKey) {
      setManualOpenForScope(null);
      setClosedForScope(null);
      setOptimisticStepState(null);
    }
  }, [currentStepIndex, persistPatch, scopeKey]);

  const close = useCallback(async () => {
    if (!scopeKey) return;
    // 「閉じる」は現在セッションの表示だけを終了し、completed / skipped は変更しない。
    // オフラインでも即座に閉じて操作を阻害しない。
    setClosedForScope(scopeKey);
    setManualOpenForScope(null);
    setErrorState(null);
    if (
      hasAoiTalkNetworkPath() &&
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
  }, [currentStepIndex, persistPatch, scopeKey, serverState]);

  const reopen = useCallback(() => {
    if (!isEligible || !scopeKey) return;
    setClosedForScope((prev) => (prev === scopeKey ? null : prev));
    setManualOpenForScope(scopeKey);
    setErrorState(null);
    void refresh();
  }, [isEligible, refresh, scopeKey]);

  return {
    isOpen,
    currentStepIndex,
    totalSteps: steps.length,
    currentStep,
    serverState,
    loadStatus,
    isSaving,
    errorMessage,
    refresh,
    nextStep,
    prevStep,
    complete,
    skip,
    close,
    reopen,
  };
}
