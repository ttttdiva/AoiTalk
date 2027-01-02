"use client";

import useSWR from "swr";
import { LlmModelSection } from "./llm-model-section";
import type { LlmModelPageTab } from "./llm-model-summary";

type AuthStatus = { authenticated?: boolean; user?: { role?: string | null } };
const readAuthStatus = async (): Promise<AuthStatus | null> => {
  const response = await fetch("/api/auth/status", { credentials: "include", cache: "no-store" });
  return response.ok ? ((await response.json().catch(() => null)) as AuthStatus | null) : null;
};

/**
 * The 言語モデル page. The server's session decides the first render; the same
 * `/api/auth/status` the settings list reads then keeps the role in step with it.
 */
export function LlmModelPage({ initialAdmin, initialTab }: { initialAdmin: boolean; initialTab: LlmModelPageTab }) {
  const { data } = useSWR("settings/llm-model-auth", readAuthStatus, { revalidateOnFocus: false, shouldRetryOnError: false });
  const role = data?.user?.role;
  const isAdmin = role === undefined ? initialAdmin : role === "admin";
  return <LlmModelSection isAdmin={isAdmin} initialSection={initialTab} />;
}
