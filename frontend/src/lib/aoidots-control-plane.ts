"use client";

import { useState } from "react";
import useSWR from "swr";
import type { components } from "@/lib/api-types.gen";
import { withBasePath } from "@/lib/base-path";

// 個人版だけの経路の項目は共有のAPI仕様に載せないので、型はここで持つ。
type PersonalRoute = { adult_routing_enabled?: boolean | null };
export type ControlPlane = components["schemas"]["AoidotsControlPlaneOut"] & PersonalRoute;
export type ControlRole = ControlPlane["roles"][number];
export type ControlPlanePatch = Partial<components["schemas"]["AoidotsControlPlanePatch"] & { adult_routing_enabled?: boolean }>;
const path = "/api/python-proxy/aoidots/control-plane";
async function request(init?: RequestInit): Promise<ControlPlane> {
  const response = await fetch(withBasePath(path), { ...init, credentials: "include", cache: "no-store" });
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: unknown } | null;
    throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`);
  }
  return response.json() as Promise<ControlPlane>;
}
export function useControlPlane(enabled = true) {
  const { data, error, mutate } = useSWR(enabled ? path : null, () => request(), {
    refreshInterval: 5000, revalidateOnFocus: true, shouldRetryOnError: false,
  });
  const [pending, setPending] = useState(false);
  const [saveError, setSaveError] = useState("");
  async function update(patch: ControlPlanePatch): Promise<boolean> {
    setPending(true); setSaveError("");
    try {
      await mutate(() => request({ method: "PATCH", headers: { "content-type": "application/json" }, body: JSON.stringify(patch) }), { revalidate: false });
      return true;
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "保存できませんでした");
      void mutate();
      return false;
    } finally { setPending(false); }
  }
  return { data, error, pending, saveError, update, reload: mutate };
}
