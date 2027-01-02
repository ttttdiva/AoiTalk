/** Coalesce concurrent recovery requests for the same conversation. */
export function createResyncCoordinator() {
  const pending = new Map<string, { promise: Promise<boolean>; again: boolean }>();
  return {
    isRunning(sessionId: string): boolean { return pending.has(sessionId); },
    run(sessionId: string, operation: () => Promise<boolean>): Promise<boolean> {
      const current = pending.get(sessionId);
      if (current) {
        current.again = true;
        return current.promise;
      }
      const entry = { promise: null as unknown as Promise<boolean>, again: false };
      entry.promise = Promise.resolve().then(async () => {
        try {
          let result: boolean;
          do {
            entry.again = false;
            result = await operation();
          } while (entry.again);
          return result;
        } finally {
          if (pending.get(sessionId) === entry) pending.delete(sessionId);
        }
      });
      pending.set(sessionId, entry);
      return entry.promise;
    },
  };
}

export type StreamSnapshot = Record<string, {
  agent_run_id: string;
  response_content: string;
  stream_epoch: string;
  session_seq: number;
}>;

