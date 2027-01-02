import { useCallback, useEffect, useRef } from "react";
import type { View } from "react-native";
import type { RectBox } from "./positioning";
import type { OnboardingGuideTargetId } from "./types";

export type TargetMeasureFn = () => Promise<RectBox | null>;

type TargetRegistration = {
  id: number;
  targetId: OnboardingGuideTargetId;
  active: boolean;
  updatedAt: number;
  measure: TargetMeasureFn;
};

type RegistryListener = () => void;

let nextRegistrationId = 1;
const registrationsByTarget = new Map<
  OnboardingGuideTargetId,
  Map<number, TargetRegistration>
>();
const listeners = new Set<RegistryListener>();

function notifyListeners(): void {
  for (const listener of listeners) {
    try {
      listener();
    } catch {
      // Listener errors must never disrupt layout callbacks.
    }
  }
}

export function subscribeOnboardingGuideTargets(
  listener: RegistryListener,
): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function registerOnboardingGuideTarget(
  targetId: OnboardingGuideTargetId,
  measure: TargetMeasureFn,
  options: { active?: boolean } = {},
): () => void {
  const id = nextRegistrationId++;
  let bucket = registrationsByTarget.get(targetId);
  if (!bucket) {
    bucket = new Map();
    registrationsByTarget.set(targetId, bucket);
  }
  bucket.set(id, {
    id,
    targetId,
    active: options.active !== false,
    updatedAt: id,
    measure,
  });
  notifyListeners();

  return () => {
    const currentBucket = registrationsByTarget.get(targetId);
    if (!currentBucket) return;
    currentBucket.delete(id);
    if (currentBucket.size === 0) {
      registrationsByTarget.delete(targetId);
    }
    notifyListeners();
  };
}

export function notifyOnboardingGuideTargetLayout(): void {
  notifyListeners();
}

/**
 * フォーカス中（active=true）の登録を優先して対象要素のウィンドウ座標を計測する。
 */
export async function measureOnboardingGuideTarget(
  targetId: OnboardingGuideTargetId,
): Promise<RectBox | null> {
  const bucket = registrationsByTarget.get(targetId);
  if (!bucket || bucket.size === 0) {
    return null;
  }

  const ordered = Array.from(bucket.values()).sort((a, b) => {
    if (a.active !== b.active) return a.active ? -1 : 1;
    return b.updatedAt - a.updatedAt;
  });

  for (const entry of ordered) {
    try {
      const rect = await entry.measure();
      if (rect && rect.width > 0 && rect.height > 0) {
        return rect;
      }
    } catch {
      // Continue to the next registered candidate if measurement fails.
    }
  }
  return null;
}

export function resetOnboardingGuideTargets(): void {
  registrationsByTarget.clear();
  listeners.clear();
}

/**
 * React Native の View 要素を初回操作ガイドの強調対象として登録する軽量フック。
 * `measureInWindow` で実座標を取得し、レイアウト変化時にオーバーレイへ再計測を通知する。
 */
export function useOnboardingGuideTarget(
  targetId: OnboardingGuideTargetId,
  options: { active?: boolean; enabled?: boolean } = {},
) {
  const { active = true, enabled = true } = options;
  const viewRef = useRef<View | null>(null);

  const measure = useCallback<TargetMeasureFn>(() => {
    const node = viewRef.current;
    if (!node || typeof node.measureInWindow !== "function") {
      return Promise.resolve(null);
    }
    return new Promise<RectBox | null>((resolve) => {
      try {
        node.measureInWindow((x, y, width, height) => {
          if (
            Number.isFinite(x) &&
            Number.isFinite(y) &&
            Number.isFinite(width) &&
            Number.isFinite(height) &&
            width > 0 &&
            height > 0
          ) {
            resolve({ left: x, top: y, width, height });
          } else {
            resolve(null);
          }
        });
      } catch {
        resolve(null);
      }
    });
  }, []);

  useEffect(() => {
    if (!enabled) return;
    return registerOnboardingGuideTarget(targetId, measure, { active });
  }, [active, enabled, measure, targetId]);

  const onLayout = useCallback(() => {
    if (!enabled) return;
    notifyOnboardingGuideTargetLayout();
  }, [enabled]);

  return { ref: viewRef, onLayout };
}
