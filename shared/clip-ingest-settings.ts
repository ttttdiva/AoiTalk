/** Clip destinations shared by the settings and capture surfaces. */
export interface ClipIngestTarget {
  node_id: string;
  node_system_key?: string;
  label: string;
  breadcrumb: string[];
  routing_hint: string;
  enabled: boolean;
  fallback: boolean;
}

function cleanString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

const FILM_ROOT_SYSTEM_KEY = "foam_source_grounded_v1:root.Film";
const INBOX_TITLES = new Set(["inbox", "クリップ受付箱"]);
const INBOX_SYSTEM_KEYS = new Set(["inbox", "clip_inbox", "clip_intake_inbox", "personal_clip_inbox"]);

function isInboxTitle(value: unknown): boolean {
  const normalized = cleanString(value).replace(/\s+/g, " ").toLocaleLowerCase();
  return normalized.length > 0 && INBOX_TITLES.has(normalized);
}

function isInboxSystemKey(value: unknown): boolean {
  const key = cleanString(value).toLocaleLowerCase();
  if (!key) return false;
  return INBOX_SYSTEM_KEYS.has(key) || key.endsWith(".inbox") || key.endsWith(":inbox") || key.endsWith("/inbox");
}

export function isAllowedClipIngestTarget(value: {
  title?: unknown;
  label?: unknown;
  breadcrumb?: unknown;
  node_system_key?: unknown;
  system_key?: unknown;
}): boolean {
  const breadcrumb = Array.isArray(value.breadcrumb)
    ? value.breadcrumb.map(cleanString).filter(Boolean)
    : [];
  const systemKey = cleanString(value.node_system_key ?? value.system_key);
  if (breadcrumb[0] === "Film" || systemKey === FILM_ROOT_SYSTEM_KEY) return false;
  if (isInboxTitle(value.title) || isInboxTitle(value.label) || isInboxSystemKey(systemKey)) return false;
  if (breadcrumb.some((part) => isInboxTitle(part))) return false;
  return true;
}

export function normalizeClipIngestTargets(value: unknown): ClipIngestTarget[] {
  if (!Array.isArray(value)) return [];

  const seen = new Set<string>();
  const targets: ClipIngestTarget[] = [];

  for (const item of value) {
    if (!item || typeof item !== "object") continue;
    const raw = item as Record<string, unknown>;
    if (!isAllowedClipIngestTarget(raw)) continue;
    const nodeId = cleanString(raw.node_id);
    if (!nodeId || seen.has(nodeId)) continue;
    seen.add(nodeId);

    const enabled = raw.enabled !== false;
    const nodeSystemKey = cleanString(raw.node_system_key);
    targets.push({
      node_id: nodeId,
      ...(nodeSystemKey ? { node_system_key: nodeSystemKey } : {}),
      label: cleanString(raw.label) || "Untitled",
      breadcrumb: Array.isArray(raw.breadcrumb)
        ? raw.breadcrumb.map(cleanString).filter(Boolean)
        : [],
      routing_hint: cleanString(raw.routing_hint),
      enabled,
      fallback: false,
    });
  }
  return targets;
}

export function parseClipIngestTargets(settings: unknown): ClipIngestTarget[] {
  if (!settings || typeof settings !== "object") return [];
  const clipIngest = (settings as Record<string, unknown>).clip_ingest;
  if (!clipIngest || typeof clipIngest !== "object") return [];
  return normalizeClipIngestTargets(
    (clipIngest as Record<string, unknown>).targets,
  );
}

export function setClipIngestTargetEnabled(
  targets: ClipIngestTarget[],
  nodeId: string,
  enabled: boolean,
): ClipIngestTarget[] {
  return targets.map((target) => target.node_id === nodeId
    ? { ...target, enabled, fallback: false }
    : target);
}

export function removeClipIngestTarget(
  targets: ClipIngestTarget[],
  nodeId: string,
): ClipIngestTarget[] {
  return targets.filter((target) => target.node_id !== nodeId);
}

export function formatClipIngestBreadcrumb(target: Pick<
  ClipIngestTarget,
  "breadcrumb" | "label"
>): string {
  const parts = target.breadcrumb.map(cleanString).filter(Boolean);
  const label = cleanString(target.label);
  const last = parts.at(-1);
  if (label && (!last || last.toLocaleLowerCase() !== label.toLocaleLowerCase())) {
    parts.push(label);
  }
  return parts.join(" / ") || label || "Docs";
}
