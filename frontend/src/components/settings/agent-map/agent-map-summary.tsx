"use client";

import { getExecutorBadges, getExecutorState, needsAttention, specialtyMembers, type Team } from "./agent-map-model";

/** 「使える N」「▲ 要対応 N」. Shown on the page bar and on the settings row. */
export function AgentMapSummary({ readyCount, attentionCount }: { readyCount: number; attentionCount: number }) {
  return <span className="am-sum">
    <span className="pill">使える {readyCount}</span>
    {attentionCount > 0 && <span className="pill warn">▲ 要対応 {attentionCount}</span>}
  </span>;
}

/** The same counts as the page, from the saved composition only (no preview request). */
export function summarizeTeam(team: Team): { readyCount: number; attentionCount: number } {
  const routes = team.auto_routes ?? {};
  const context = { routes, specialtyMembers: team.specialty_teams?.nsfw ? specialtyMembers(team.specialty_teams.nsfw).map(([id]) => id) : undefined, billing: team.provider_billing ?? {} };
  return {
    readyCount: team.providers.filter(p => getExecutorState(p).key === "ready").length,
    attentionCount: team.providers.filter(p => needsAttention(getExecutorState(p), getExecutorBadges(p, context))).length,
  };
}
