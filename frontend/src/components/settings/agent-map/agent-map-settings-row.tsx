"use client";

import Link from "next/link";
import useSWR from "swr";
import { ChevronRight, Workflow } from "lucide-react";
import { Card } from "@/components/ui/card";
import { HelpPopover } from "@/components/ui/help-popover";
import { pyFetch } from "../llm-model-section-types";
import { AGENT_COMPOSITION_PATH } from "./agent-map-links";
import { AgentMapHelp } from "./agent-map-toolbar";
import { AgentMapSummary, summarizeTeam } from "./agent-map-summary";
import type { Team } from "./agent-map-model";
import "./agent-map.css";

type SettingsPayload = { job_team?: Team };
/** Same key and shape as the settings page's own `/settings` request, so the row adds no request of its own. */
const SETTINGS_KEY = "settings/page-settings";
/** The settings page's own options: the page loads `/settings`, the row only reads the shared cache. */
const SETTINGS_SWR_OPTIONS = { revalidateOnMount: false, revalidateOnFocus: false, revalidateOnReconnect: false, revalidateIfStale: false, keepPreviousData: true, dedupingInterval: 0 } as const;
const loadSettings = async () => {
  const raw = await pyFetch<Record<string, unknown>>("/settings");
  return (raw.settings ?? raw) as SettingsPayload;
};

/** 設定 › Agent Map: the state in one line and the way into the page (Agents and lines, routes and executors). */
export function AgentMapSettingsRow() {
  const { data, error } = useSWR<SettingsPayload>(SETTINGS_KEY, loadSettings, SETTINGS_SWR_OPTIONS);
  const team = data?.job_team;
  const summary = team ? summarizeTeam(team) : null;
  return <Card size="sm" className="rounded-md border-border dark:border-[#333335] bg-card dark:bg-[#1a1a1b] py-0" data-agent-map-row>
    <div className="flex min-h-10 items-stretch gap-1">
      <Link href={AGENT_COMPOSITION_PATH} data-settings-target-activation="agent-composition" className="am-row-link flex min-w-0 flex-1 items-center gap-2 px-3 py-2 text-left text-sm font-semibold transition-colors hover:bg-muted dark:bg-[#242426]">
        <Workflow className="size-4 shrink-0" aria-hidden="true" />
        <span className="shrink-0">Agent Map</span>
        {summary ? <AgentMapSummary {...summary} /> : <span className="am-sum">{error ? <span className="pill warn">状態を読み込めませんでした</span> : <span className="pill">読み込み中…</span>}</span>}
        <span className="am-row-open ml-auto">開く<ChevronRight className="size-3.5" aria-hidden="true" /></span>
      </Link>
      <span className="flex shrink-0 items-center self-center pr-2">
        <HelpPopover label="エージェント編成"><AgentMapHelp /></HelpPopover>
      </span>
    </div>
  </Card>;
}
