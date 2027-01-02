"use client";

import { useEffect, useSyncExternalStore } from "react";
import {
  loadOpenAiFreeModels,
  openAiFreeModelsState,
  subscribeOpenAiFreeModels,
  type OpenAiFreeModelsState,
} from "@/lib/openai-free-models";

const serverSnapshot: OpenAiFreeModelsState = { status: "idle", models: null };

/**
 * The OpenAI models the free quota covers (see `lib/openai-free-models`). Reads the list while `active` and
 * re-renders the caller when it arrives, so every picker redraws its OpenAI 無料枠 rows.
 */
export function useOpenAiFreeModels(active = true): OpenAiFreeModelsState {
  const snapshot = useSyncExternalStore(subscribeOpenAiFreeModels, openAiFreeModelsState, () => serverSnapshot);
  useEffect(() => {
    if (active) void loadOpenAiFreeModels();
  }, [active, snapshot.status]);
  return snapshot;
}
