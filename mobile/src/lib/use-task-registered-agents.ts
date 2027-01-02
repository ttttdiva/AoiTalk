import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { normalizeTaskAssignmentProjection, registeredTaskAgents, type TaskAssignmentProjection } from "./task-agent-assignees";

class SupersededProjectionRead extends Error {}

// Retain uncertain writes by identity even across Task navigation/remounts.
// Other identities remain usable while a slow request is still in flight.
const pendingWrites = new Set<string>();
const pendingListeners = new Set<() => void>();
function subscribePending(listener: () => void) {
  pendingListeners.add(listener);
  return () => { pendingListeners.delete(listener); };
}
function notifyPending() { for (const listener of pendingListeners) listener(); }

// Serialize writes per key, including writes from different mounted hook instances.
const cacheWrites = new Map<string, Promise<void>>();
function writeProjectionCache(key: string, value: string) {
  const previous = cacheWrites.get(key) ?? Promise.resolve();
  const next = previous.catch(() => undefined).then(() => AsyncStorage.setItem(key, value));
  cacheWrites.set(key, next);
  void next.finally(() => { if (cacheWrites.get(key) === next) cacheWrites.delete(key); }).catch(() => undefined);
}

/** A read cache, scoped to the authenticated human, server and Task. Canonical
 * writes stay online and never enter the ordinary Task metadata outbox. */
export function useTaskRegisteredAgents({ server, actor, taskId, revision, online, expanded }: {
  server: string | null; actor: string | null; taskId: string; revision?: string | null;
  online: boolean; expanded: boolean;
}) {
  const scope = JSON.stringify([server, actor, taskId]);
  const cacheKey = `task-agent-assignments:${scope}`;
  // A fresh token on every committed identity/connectivity revision prevents a
  // pre-disconnect response from restoring authority after reconnecting.
  const epochKey = useMemo(() => ({ scope, online, revision }), [scope, online, revision]);
  const [state, setState] = useState<{ scope: string; epochKey: object; projection: TaskAssignmentProjection; verified: boolean } | null>(null);
  const [failed, setFailed] = useState(false);
  const saving = useSyncExternalStore(subscribePending, () => pendingWrites.has(scope), () => false);
  const epoch = useRef<object | null>(epochKey);
  useLayoutEffect(() => {
    epoch.current = epochKey;
    return () => { if (epoch.current === epochKey) epoch.current = null; };
  }, [epochKey]);
  const mounted = useRef(true);
  const readVersion = useRef(0);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const read = useCallback(async () => {
    if (!mounted.current || epoch.current !== epochKey) throw new SupersededProjectionRead();
    if (!server || !actor || !taskId || !online) throw new Error("オンラインで確認してください");
    const version = ++readVersion.current;
    let projection: TaskAssignmentProjection;
    try { projection = await registeredTaskAgents.read(server, taskId); }
    catch (error) { if (!mounted.current || epoch.current !== epochKey || version !== readVersion.current) throw new SupersededProjectionRead(); throw error; }
    if (projection.task_id !== taskId) throw new Error("Task scope mismatch");
    if (mounted.current && epoch.current === epochKey && version === readVersion.current) {
      setState({ scope, epochKey, projection, verified: true }); setFailed(false);
      // A failed cache write must not turn a successful server read into failure.
      writeProjectionCache(cacheKey, JSON.stringify(projection));
    }
    return projection;
  }, [server, actor, taskId, online, scope, cacheKey, epochKey]);
  useEffect(() => {
    let cancelled = false;
    setFailed(false);
    void (async () => {
      try {
        const raw = await AsyncStorage.getItem(cacheKey);
        if (raw && !cancelled) {
          const projection = normalizeTaskAssignmentProjection(JSON.parse(raw), taskId);
          setState((previous) => previous?.scope === scope && previous.epochKey === epochKey && previous.verified ? previous : { scope, epochKey, projection, verified: false });
        }
      } catch { /* Missing or corrupt cache is not an authoritative empty list. */ }
      if (!cancelled && online && server && actor) {
        try { await read(); }
        catch (error) { if (!cancelled && !(error instanceof SupersededProjectionRead)) { setFailed(true); setState((old) => old?.scope === scope ? { ...old, verified: false } : null); } }
      }
    })();
    return () => { cancelled = true; };
  }, [scope, cacheKey, server, actor, taskId, revision, online, expanded, refresh, read]);
  const scoped = state?.scope === scope ? state : null;
  const canManage = online && scoped?.epochKey === epochKey && scoped.verified === true && scoped.projection.can_manage;
  const mutate = async (action: () => Promise<unknown>) => {
    if (!canManage || !server || pendingWrites.has(scope)) return false;
    pendingWrites.add(scope); notifyPending();
    let success = false;
    try { await action(); success = true; }
    catch { if (mounted.current && epoch.current === epochKey) setFailed(true); }
    finally {
      try { await read(); }
      catch (error) { if (!(error instanceof SupersededProjectionRead) && mounted.current && epoch.current === epochKey) {
        setFailed(true); setState((old) => old?.scope === scope ? { ...old, verified: false } : null);
      } }
      pendingWrites.delete(scope); notifyPending();
    }
    return success;
  };
  return {
    projection: scoped?.projection ?? null, verified: online && scoped?.epochKey === epochKey && scoped.verified === true,
    failed, saving, canManage,
    reload: () => setRefresh((value) => value + 1),
    assign: (agentId: string) => mutate(() => registeredTaskAgents.assign(server!, taskId, agentId)),
    revoke: (agentId: string, assignmentId: string) => mutate(() => registeredTaskAgents.revoke(server!, agentId, assignmentId)),
  };
}
