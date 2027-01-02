import { getTokenSnapshot, getAuthScopeRevision } from "./auth";
import { getDocsPermissionReadEpoch } from "../repositories/docs";
import { docsRepo } from "../repositories/docs";
import type { DocsField, DocsFieldValue, DocsNode, DocsSupertag } from "../types/api";

type FieldPair = { field: DocsField; value: DocsFieldValue | null };
type Clause = { kind: "tag"; id: string; descendants: boolean } | { kind: "text"; text: string } | { kind: "field"; id: string; op: string; value: unknown };
export type LocalQueryCard = { id: string; title: string; description: string | null; tags: string[]; fields: string[] };
export type LocalQueryResult = { supported: false; cards: [] } | { supported: true; cards: LocalQueryCard[] };
const fieldOps = new Set(["contains", "=", "!=", "is_set", "not_set", "is_not_set", ">", "<", ">=", "<="]);
const record = (value: unknown): value is Record<string, unknown> => Boolean(value && typeof value === "object" && !Array.isArray(value));

/** Reject unknown conditions rather than silently returning an incomplete result. */
export function parseLocalDocsQuery(query: Record<string, unknown>): { clauses: Clause[]; limit: number; sort: string } | null {
  const allowed = new Set(["and", "limit", "sort", "group_by", "project_id"]);
  if (Object.keys(query).some((key) => !allowed.has(key))) return null;
  if (query.project_id != null && query.project_id !== "") return null;
  if (query.group_by != null && query.group_by !== "") return null;
  if (query.and !== undefined && !Array.isArray(query.and)) return null;
  if (query.limit !== undefined && (typeof query.limit !== "number" || !Number.isFinite(query.limit))) return null;
  const sort = query.sort ?? "updated_desc";
  if (typeof sort !== "string" || !["updated_desc", "updated_asc", "title_asc", "title_desc"].includes(sort)) return null;
  const clauses: Clause[] = [];
  for (const raw of (query.and ?? []) as unknown[]) {
    if (!record(raw)) return null;
    if (typeof (raw.tag ?? raw.tag_system_key ?? raw.supertag_system_key ?? raw.tag_name) === "string" && Object.keys(raw).every((k) => ["tag", "tag_system_key", "supertag_system_key", "tag_name", "include_descendants"].includes(k)) && (raw.include_descendants === undefined || typeof raw.include_descendants === "boolean")) {
      clauses.push({ kind: "tag", id: String(raw.tag ?? raw.tag_system_key ?? raw.supertag_system_key ?? raw.tag_name), descendants: raw.include_descendants !== false });
    } else if ((typeof raw.text === "string" || typeof raw.q === "string") && Object.keys(raw).every((k) => ["text", "q"].includes(k))) {
      clauses.push({ kind: "text", text: String(raw.text ?? raw.q).trim().toLocaleLowerCase() });
    } else if (typeof (raw.field_id ?? raw.field) === "string" && Object.keys(raw).every((k) => ["field_id", "field", "op", "operator", "value"].includes(k))) {
      const op = raw.op ?? raw.operator ?? "=";
      if (typeof op !== "string" || !fieldOps.has(op) || (record(raw.value))) return null;
      clauses.push({ kind: "field", id: String(raw.field_id ?? raw.field), op, value: raw.value });
    } else return null;
  }
  return { clauses, limit: Math.min(500, Math.max(1, Math.floor((query.limit as number | undefined) || 100))), sort };
}
function resolveTag(id: string, tags: DocsSupertag[]): string | null {
  const exact = tags.find((tag) => tag.id === id);
  if (exact) return exact.id;
  const matching = tags.filter((tag) => tag.name.toLocaleLowerCase() === id.toLocaleLowerCase() || tag.system_key?.toLocaleLowerCase() === id.toLocaleLowerCase());
  return matching.length === 1 ? matching[0].id : null;
}
function tagMatches(id: string, descendants: boolean, nodeTags: DocsSupertag[], allTags: DocsSupertag[]): boolean {
  const resolved = resolveTag(id, allTags);
  if (!resolved) return false;
  const ids = new Set([resolved]);
  if (descendants) {
    let changed = true;
    while (changed) { changed = false; for (const tag of allTags) if (tag.parent_supertag_id && ids.has(tag.parent_supertag_id) && !ids.has(tag.id)) { ids.add(tag.id); changed = true; } }
  }
  return nodeTags.some((tag) => ids.has(tag.id));
}
function valueString(value: DocsFieldValue): string {
  const v = value.value_text ?? value.target_node_id ?? value.value_number ?? value.value_datetime ?? value.value_json ?? "";
  return typeof v === "string" ? v : typeof v === "object" ? JSON.stringify(v) : String(v);
}
function fieldMatches(clause: Extract<Clause, { kind: "field" }>, pairs: FieldPair[]): boolean {
  const value = pairs.find(({ field }) => field.id === clause.id)?.value;
  if (clause.op === "not_set" || clause.op === "is_not_set") return !value;
  if (!value) return false;
  if (clause.op === "is_set") return true;
  const expected = String(clause.value ?? "");
  const actual = valueString(value);
  if (Array.isArray(value.value_json) && ["=", "contains"].includes(clause.op)) return value.value_json.some((v) => String(v) === expected);
  if (clause.op === "contains") return actual.toLocaleLowerCase().includes(expected.toLocaleLowerCase());
  if (clause.op === "=") return actual === expected;
  if (clause.op === "!=") return actual !== expected;
  if (value.value_number == null || !Number.isFinite(Number(expected))) return false;
  const n = Number(expected);
  return clause.op === ">" ? value.value_number > n : clause.op === "<" ? value.value_number < n : clause.op === ">=" ? value.value_number >= n : value.value_number <= n;
}
/** Field clauses are resolved to their canonical IDs by queryLocalDocs. */
export function matchesLocalDocsQuery(node: DocsNode, tags: DocsSupertag[], fields: FieldPair[], allTags: DocsSupertag[], clauses: Clause[]): boolean {
  return clauses.every((clause) => clause.kind === "tag" ? tagMatches(clause.id, clause.descendants, tags, allTags)
    : clause.kind === "text" ? [node.title, node.body_text].some((text) => (text ?? "").toLocaleLowerCase().includes(clause.text))
      : fieldMatches(clause, fields));
}
export async function queryLocalDocs(query: Record<string, unknown>, supertagId?: string): Promise<LocalQueryResult> {
  const parsed = parseLocalDocsQuery(query);
  if (!parsed) return { supported: false, cards: [] };
  if (supertagId) parsed.clauses.push({ kind: "tag", id: supertagId, descendants: true });
  const authRevision = getAuthScopeRevision();
  const auth = await getTokenSnapshot();
  if (!auth.token || getAuthScopeRevision() !== authRevision) throw new Error("Authentication changed");
  const permissionEpoch = getDocsPermissionReadEpoch();
  const [nodes, allTags] = await Promise.all([docsRepo.listQueryCandidates(), docsRepo.listSupertags()]);
  const candidates = await Promise.all(nodes.map(async (node) => {
    const [tags, fields] = await Promise.all([docsRepo.getNodeTags(node.id), docsRepo.getQueryNodeFieldValues(node.id)]);
    return { node, tags, fields };
  }));
  const currentAuth = await getTokenSnapshot();
  if (currentAuth.token !== auth.token || currentAuth.revision !== auth.revision
    || getAuthScopeRevision() !== authRevision || getDocsPermissionReadEpoch() !== permissionEpoch) {
    throw new Error("Authentication or permissions changed");
  }
  // Resolve names across visible libraries; ambiguous names are unsupported.
  const allFields = new Map(candidates.flatMap(({ fields }) => fields.map(({ field }) => [field.id, field] as const)));
  for (const clause of parsed.clauses) {
    if (clause.kind !== "field") continue;
    const exact = allFields.get(clause.id);
    const matches = exact ? [exact] : [...allFields.values()].filter((field) => field.system_key?.toLocaleLowerCase() === clause.id.toLocaleLowerCase() || field.name.toLocaleLowerCase() === clause.id.toLocaleLowerCase());
    if (matches.length !== 1) return { supported: false, cards: [] };
    clause.id = matches[0].id;
  }
  const rows = candidates.map(({ node, tags, fields }) => {
    if (!matchesLocalDocsQuery(node, tags, fields, allTags, parsed.clauses)) return null;
    return { node, card: { id: node.id, title: node.title, description: node.description, tags: tags.map((tag) => tag.name), fields: fields.flatMap(({ value }) => value ? [valueString(value)] : []) } };
  });
  const matched = rows.filter((row): row is NonNullable<typeof row> => row !== null);
  matched.sort((a, b) => {
    const value = parsed.sort.startsWith("title") ? a.node.title.localeCompare(b.node.title) : (a.node.updated_at ?? "").localeCompare(b.node.updated_at ?? "");
    return parsed.sort.endsWith("desc") ? -value : value;
  });
  return { supported: true, cards: matched.slice(0, parsed.limit).map((row) => row.card) };
}
