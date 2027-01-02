"use client";

import useSWR from "swr";

type AuthStatus = { authenticated?: boolean; user?: { role?: string | null } };

const readAuthStatus = async (): Promise<AuthStatus | null> => {
  const response = await fetch("/api/auth/status", { credentials: "include", cache: "no-store" });
  return response.ok ? ((await response.json().catch(() => null)) as AuthStatus | null) : null;
};

/**
 * Whether the signed-in user is an administrator: `true` / `false`, or `null`
 * while it is not known yet. Admin-only reads (Agent catalog, CrowdWorks
 * automation status) wait for `true` so a regular user never triggers a 403.
 */
export function useIsAdmin(): boolean | null {
  const { data, error } = useSWR("auth/is-admin", readAuthStatus, { revalidateOnFocus: false, shouldRetryOnError: false });
  if (data === undefined) return error ? false : null;
  return data?.user?.role === "admin";
}
