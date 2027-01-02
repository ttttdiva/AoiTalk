import { fetchApi } from "../../lib/api-client";
import type { UserSettingsResponse } from "../../types/api";
import {
  extractOnboardingGuideStateFromResponse,
  ONBOARDING_GUIDE_KEY,
  ONBOARDING_GUIDE_VERSION,
  type OnboardingGuidePatch,
  type OnboardingGuideState,
} from "./types";

/**
 * 認証済みユーザー別の初回操作ガイド状態をサーバー正本
 * (`GET /api/users/me/settings`) から取得する。
 *
 * 共有ローカルフラグで代用せず、必ず現在ログイン中のユーザーの Bearer 認証経由で
 * サーバー正本を取得する。
 */
export async function fetchOnboardingGuideState(): Promise<OnboardingGuideState | null> {
  const response = await fetchApi<UserSettingsResponse>("/api/users/me/settings");
  return extractOnboardingGuideStateFromResponse(response);
}

/**
 * 認証済みユーザー別の初回操作ガイド状態をサーバー正本
 * (`PATCH /api/users/me/settings`) へ部分更新する。
 *
 * `updated_at` はサーバー側で刻印するため送信ペイロードへ含めない。
 */
export async function patchOnboardingGuideState(
  guidePatch: OnboardingGuidePatch,
): Promise<OnboardingGuideState | null> {
  const payload: OnboardingGuidePatch = {
    version: guidePatch.version ?? ONBOARDING_GUIDE_VERSION,
  };
  if (typeof guidePatch.completed === "boolean") {
    payload.completed = guidePatch.completed;
  }
  if (typeof guidePatch.skipped === "boolean") {
    payload.skipped = guidePatch.skipped;
  }
  if (typeof guidePatch.current_step === "number") {
    payload.current_step = guidePatch.current_step;
  }

  const response = await fetchApi<UserSettingsResponse>("/api/users/me/settings", {
    method: "PATCH",
    body: JSON.stringify({
      [ONBOARDING_GUIDE_KEY]: payload,
    }),
  });
  return extractOnboardingGuideStateFromResponse(response);
}
