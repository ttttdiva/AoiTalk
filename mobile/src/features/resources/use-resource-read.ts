import { useCallback, useRef, useState } from "react";
import { AppState } from "react-native";
import { useFocusEffect } from "expo-router";
import { getConfiguredApiServerFingerprint } from "../../lib/api-client";
import { operationsErrorMessage } from "../operations/use-operations";

/** Live reads are scoped to the focused screen and server; never overlap polls. */
export function useResourceRead<T>(
  scope: string,
  loader: (server: string, signal: AbortSignal) => Promise<T>,
) {
  const [snapshot, setSnapshot] = useState<{ scope: string; value: T } | null>(null);
  const data = snapshot?.scope === scope ? snapshot.value : null;
  const setData = (value: T | null) => setSnapshot(value === null ? null : { scope, value });
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const active = useRef(false);
  const pending = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const invalidate = useCallback(() => {
    generation.current++;
    pending.current?.abort();
    pending.current = null;
  }, []);
  const refresh = useCallback(async () => {
    if (!active.current || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    const revision = generation.current;
    setLoading(true);
    try {
      const server = await getConfiguredApiServerFingerprint();
      const value = await loader(server, controller.signal);
      if (
        controller.signal.aborted ||
        !active.current ||
        revision !== generation.current
      )
        return;
      if (server !== (await getConfiguredApiServerFingerprint())) {
        setData(null);
        setError("接続先が変わりました。再読み込みしてください。");
        return;
      }
      if (
        controller.signal.aborted ||
        !active.current ||
        revision !== generation.current
      )
        return;
      setData(value);
      setError(null);
    } catch (e) {
      if (
        !controller.signal.aborted &&
        active.current &&
        revision === generation.current
      ) {
        setData(null);
        setError(operationsErrorMessage(e));
      }
    } finally {
      if (pending.current === controller) {
        pending.current = null;
        setLoading(false);
      }
    }
  }, [loader, scope]);
  useFocusEffect(
    useCallback(() => {
      active.current = AppState.currentState === "active";
      setData(null);
      setError(null);
      if (active.current) void refresh();
      const timer = setInterval(() => {
        if (active.current) void refresh();
      }, 5000);
      const subscription = AppState.addEventListener("change", (state) => {
        active.current = state === "active";
        if (active.current) void refresh();
        else {
          invalidate();
          setData(null);
          setLoading(false);
        }
      });
      return () => {
        active.current = false;
        invalidate();
        clearInterval(timer);
        subscription.remove();
      };
    }, [scope, refresh, invalidate]),
  );
  return { data, error, loading, refresh };
}
