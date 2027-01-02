import type { WSMessage } from "../../types/api";
import type { GenerationIdentity } from "./generation-reducer";

function recordOf(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function normalizedId(value: unknown): string | null {
  const id = typeof value === "string" ? value.trim() : "";
  return id || null;
}

export function generationTransportId(event: WSMessage): string | null {
  return generationTransportIds(event)[0] ?? null;
}

function generationTransportIds(event: WSMessage): string[] {
  const data = recordOf(event.data);
  return [
    normalizedId(event.agent_run_id) ??
      normalizedId(data.agent_run_id),
    normalizedId(event.request_id) ??
      normalizedId(data.request_id),
    normalizedId(event.client_message_id) ??
      normalizedId(data.client_message_id),
  ].filter((value): value is string => Boolean(value));
}

function generationRunIds(event: WSMessage): string[] {
  const data = recordOf(event.data);
  return [
    normalizedId(event.agent_run_id) ??
      normalizedId(data.agent_run_id),
    normalizedId(event.request_id) ??
      normalizedId(data.request_id),
  ].filter((value): value is string => Boolean(value));
}

function sameGeneration(
  left: GenerationIdentity,
  right: GenerationIdentity,
): boolean {
  return (
    left.sessionId === right.sessionId &&
    left.lifecycleId === right.lifecycleId &&
    left.requestId === right.requestId
  );
}

type ActiveGenerationEvent = {
  transportIds: Set<string>;
  // Runs (agent_run_id / request_id) bound to this generation. Local
  // message ids bound via bindTransportId are matching keys only: they must
  // never keep a generation alive after its runs have all ended.
  runIds: Set<string>;
  generation: GenerationIdentity;
};

/**
 * Associates transport run/request identity with the reducer lifecycle. Late
 * terminal events may still refresh durable data, but can clear React stream
 * state only through a matching GenerationIdentity.
 */
export class ConversationGenerationEventGate {
  private active: ActiveGenerationEvent | null = null;
  private retiredIds = new Set<string>();

  acceptsStart(event: WSMessage): boolean {
    return !generationTransportIds(event).some((id) => this.retiredIds.has(id));
  }

  acceptsToken(event: WSMessage, current: GenerationIdentity | null): boolean {
    if (!current || !this.active || !sameGeneration(current, this.active.generation)) return false;
    const ids = generationTransportIds(event);
    return !ids.some((id) => this.retiredIds.has(id)) &&
      (ids.length === 0 || ids.some((id) => this.active!.transportIds.has(id)));
  }

  bind(event: WSMessage, generation: GenerationIdentity): void {
    this.bindTransportIds(
      generationTransportIds(event),
      generation,
      generationRunIds(event),
    );
  }

  bindTransportId(
    transportId: string | null | undefined,
    generation: GenerationIdentity,
  ): void {
    const normalized = normalizedId(transportId);
    this.bindTransportIds(normalized ? [normalized] : [], generation);
  }

  /** Bind the accepted REST run only while its original generation is active. */
  bindAcceptedRun(runId: string | null | undefined, generation: GenerationIdentity): void {
    const id = normalizedId(runId);
    if (!id || !this.active || !sameGeneration(this.active.generation, generation) || this.retiredIds.has(id)) return;
    this.bindTransportIds([id], generation, [id]);
  }

  matchingTerminal(
    event: WSMessage,
    currentGeneration: GenerationIdentity | null,
    options: { allowIdentityless: boolean },
  ): GenerationIdentity | null {
    const active = this.active;
    if (
      !active ||
      !currentGeneration ||
      !sameGeneration(active.generation, currentGeneration)
    ) {
      return null;
    }
    const terminalTransportIds = generationTransportIds(event);
    if (terminalTransportIds.length > 0) {
      return terminalTransportIds.some((id) => active.transportIds.has(id))
        ? { ...active.generation }
        : null;
    }
    if (active.transportIds.size > 0 || !options.allowIdentityless) return null;
    return { ...active.generation };
  }

  complete(expected: GenerationIdentity): void {
    if (this.active && sameGeneration(this.active.generation, expected)) {
      for (const id of this.active.transportIds) this.retiredIds.add(id);
      while (this.retiredIds.size > 256) this.retiredIds.delete(this.retiredIds.values().next().value!);
      this.active = null;
    }
  }

  /**
   * Retire only the runs named by one terminal event. Returns true when
   * other runs are still bound to this generation (the identity and the
   * stream buffer must stay alive); false when no runs remain and the
   * caller may tear the generation down. A terminal without any transport
   * identity ends the whole generation.
   */
  completeTransport(event: WSMessage, expected: GenerationIdentity): boolean {
    const active = this.active;
    if (!active || !sameGeneration(active.generation, expected)) return false;
    const endedIds = generationTransportIds(event);
    if (endedIds.length === 0) {
      for (const id of active.transportIds) this.retiredIds.add(id);
      this.active = null;
    } else {
      for (const id of endedIds) {
        active.transportIds.delete(id);
        this.retiredIds.add(id);
      }
      for (const id of generationRunIds(event)) active.runIds.delete(id);
      if (active.runIds.size === 0) {
        for (const id of active.transportIds) this.retiredIds.add(id);
        this.active = null;
      }
    }
    while (this.retiredIds.size > 256) {
      this.retiredIds.delete(this.retiredIds.values().next().value!);
    }
    return this.active !== null;
  }

  reset(): void {
    this.retiredIds.clear();
    this.active = null;
  }

  private bindTransportIds(
    transportIds: string[],
    generation: GenerationIdentity,
    runIds: string[] = [],
  ): void {
    if (this.active && sameGeneration(this.active.generation, generation)) {
      for (const id of transportIds) this.active.transportIds.add(id);
      for (const id of runIds) this.active.runIds.add(id);
      return;
    }
    this.active = {
      transportIds: new Set(transportIds),
      runIds: new Set(runIds),
      generation: { ...generation },
    };
  }
}
