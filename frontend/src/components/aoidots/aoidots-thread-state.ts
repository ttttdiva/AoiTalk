import type { AoiDotsMessage } from "@/lib/aoidots-api";

export function pendingAoiDotsRequests(
  messages: ReadonlyArray<AoiDotsMessage & { deliveryState?: string }>,
): number {
  const receipts = new Map<string, string[]>();
  const results = new Map<string, Set<string>>();
  for (const message of messages) {
    const request = message.reply_to_client_message_id;
    if (message.role !== "assistant" || !request) continue;
    if (message.action_id) {
      const completed = results.get(request) ?? new Set<string>();
      completed.add(message.action_id);
      results.set(request, completed);
    } else if (message.kind !== "report") {
      receipts.set(request, message.pending_action_ids ?? []);
    }
  }

  // Historical replies have no request key. Only these replies consume the
  // older chronological queue, leaving identified actions independent.
  let legacyPending = 0;
  let resultBeforeReceipt = 0;
  for (const message of messages) {
    const request = message.client_message_id;
    if (message.role === "user" && request && message.deliveryState !== "failed" && !receipts.has(request)) {
      if (results.has(request)) resultBeforeReceipt += 1;
      else legacyPending += 1;
    } else if (message.role === "assistant" && message.kind !== "report" && !message.reply_to_client_message_id) {
      legacyPending = Math.max(0, legacyPending - 1);
    }
  }
  let pending = legacyPending + resultBeforeReceipt;
  for (const [request, actions] of receipts) {
    if (actions.some((action) => !results.get(request)?.has(action))) pending += 1;
  }
  return pending;
}
