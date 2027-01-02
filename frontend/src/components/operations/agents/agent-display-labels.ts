import type { AgentRecord } from "@/lib/agents-api";

/** Names and slugs are user-facing; IDs are used only to keep duplicate numbering stable. */
export function agentDisplayLabels(agents: AgentRecord[]): Map<string, string> {
 const base = (agent: AgentRecord) => `${agent.display_name}${agent.slug?.trim() ? ` · ${agent.slug.trim()}` : ""}`;
 const groups = new Map<string, string[]>();
 for (const agent of agents) groups.set(base(agent), [...(groups.get(base(agent)) ?? []), agent.id]);
 for (const ids of groups.values()) ids.sort();
 return new Map(agents.map(agent => {
  const name = base(agent); const ids = groups.get(name)!;
  return [agent.id, ids.length > 1 ? `${name} · ${ids.indexOf(agent.id) + 1}` : name];
 }));
}
