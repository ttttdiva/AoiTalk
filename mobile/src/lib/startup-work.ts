import { InteractionManager } from "react-native";

/** Stagger non-critical startup work, preserving the first screen's input window.
 * Cancelling prevents both the timer and any queued interaction callback.
 * Required auth/schema initialization and explicit user actions stay outside.
 */
export function schedulePostStartupWork(delayMs: number, work: () => void): () => void {
  let cancelled = false;
  let interactionTask: ReturnType<typeof InteractionManager.runAfterInteractions> | undefined;
  const timer = setTimeout(() => {
    if (cancelled) return;
    interactionTask = InteractionManager.runAfterInteractions(() => {
      if (!cancelled) work();
    });
  }, delayMs);
  return () => {
    cancelled = true;
    clearTimeout(timer);
    interactionTask?.cancel();
  };
}
