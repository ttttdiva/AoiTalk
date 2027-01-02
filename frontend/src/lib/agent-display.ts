import { effortLabel } from "@/lib/effort-labels";

/** What an Agent picker knows about an Agent; every field except the id is optional. */
export type AgentDisplayInput = {
  id: string;
  display_name?: string | null;
  slug?: string | null;
  job_title?: string | null;
  /** Primary Space / Project name, when the list carries it. */
  space_name?: string | null;
  is_default_chat_agent?: boolean | null;
  created_at?: string | null;
};

/**
 * 「… gemini-3.8-flash-medium」 (the model id with the effort glued on) reads as
 * 「… gemini-3.8-flash（推論の強さ 中）」, the same wording the chat page uses.
 */
export function readableAgentName(name: string): string {
  const match = /^(.*\S)-(none|minimal|low|medium|high|xhigh|max|ultra)$/.exec(name);
  return match ? `${match[1]}（推論の強さ ${effortLabel(match[2])}）` : name;
}

const dateOf = (value: string | null | undefined): string => {
  if (!value) return "";
  const time = Date.parse(value);
  if (!Number.isFinite(time)) return "";
  const d = new Date(time);
  return `${d.getFullYear()}/${String(d.getMonth() + 1).padStart(2, "0")}/${String(d.getDate()).padStart(2, "0")}`;
};

type HintPart = (agent: AgentDisplayInput) => string;
/** Priority: role / job title, project or space, default-chat flag, created date, slug, the id fragment last. */
const HINT_PARTS: readonly HintPart[] = [
  (agent) => agent.job_title?.trim() ?? "",
  (agent) => agent.space_name?.trim() ?? "",
  (agent) => (agent.is_default_chat_agent ? "既定のChat担当" : ""),
  (agent) => dateOf(agent.created_at),
  (agent) => agent.slug?.trim() ?? "",
  (agent) => agent.id.slice(-4),
];

/**
 * One label per Agent id. Agents with a unique name keep it; agents sharing a name get a muted
 * hint 「名前（…）」 from the first kind of information that tells every one of them apart
 * (all together when no single kind does). Built only from data the list already carries.
 */
export function agentDisambiguation(agents: readonly AgentDisplayInput[]): Map<string, string> {
  const nameOf = (agent: AgentDisplayInput) => readableAgentName(agent.display_name?.trim() || agent.slug?.trim() || agent.id);
  const groups = new Map<string, AgentDisplayInput[]>();
  for (const agent of agents) groups.set(nameOf(agent), [...(groups.get(nameOf(agent)) ?? []), agent]);
  const labels = new Map<string, string>();
  for (const [name, group] of groups) {
    if (group.length < 2) { labels.set(group[0].id, name); continue; }
    let chosen: ((agent: AgentDisplayInput) => string) | null = null;
    for (const part of HINT_PARTS) {
      const values = group.map(part);
      if (values.every(Boolean) && new Set(values).size === values.length) { chosen = part; break; }
    }
    for (const agent of group) {
      const hint = chosen ? chosen(agent) : HINT_PARTS.map((part) => part(agent)).filter(Boolean).join(" · ");
      labels.set(agent.id, hint ? `${name}（${hint}）` : name);
    }
  }
  return labels;
}
