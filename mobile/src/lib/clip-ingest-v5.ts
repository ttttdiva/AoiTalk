/** Pure v5 ClipIngest validation and source normalization. */
export type V5Range = { source_id: string; start_line: number; end_line: number };
export type V5FieldValue = string | string[] | V5Range;
export type V5Item = { type: 'text'; text: string } | ({ type: 'verbatim'; kind: 'prompt' | 'code' | 'quote'; label: string } & V5Range);
export type V5Plan = {
  schema_version: 5;
  decision: { target_id: string | null; supertag_id: string; preview: string; difficulty: number };
  title: string;
  lead: string;
  fields: Record<string, V5FieldValue>;
  items: V5Item[];
};
export type V5ValidationOptions = {
  sources: Record<string, string>;
  fieldIds?: string[];
  verbatimFieldIds?: string[];
  supertagIds?: string[];
  targetIds?: string[];
  detailLevel?: 'brief' | 'detailed';
};

const object = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value);
const fail = (message: string): never => { throw new Error(`Invalid ClipIngest v5: ${message}`); };
const bounded = (value: unknown, max: number, name: string): string => {
  if (typeof value !== 'string' || [...value].length > max) return fail(name);
  return value;
};

export function sliceSourceLines(sources: Record<string, string>, range: V5Range): string {
  const source = sources[range.source_id];
  if (typeof source !== 'string' || !Number.isInteger(range.start_line) || !Number.isInteger(range.end_line) || range.start_line < 1 || range.end_line < range.start_line) return fail('source range');
  const lines = source.replace(/\r\n?/g, '\n').split('\n');
  if (range.end_line > lines.length) return fail('source range');
  return lines.slice(range.start_line - 1, range.end_line).join('\n');
}

// A label written before a prompt in pasted text ("Negative prompt: ...").
// Only the label at the very start of the range is removed; the body is kept.
const FIELD_LABEL = /^[ \t]*(?:negative[ \t]*prompt|prompt|ネガティブ(?:[ \t]*プロンプト)?|プロンプト)[ \t]*[:：][ \t]*/i;

export function stripFieldLabel(value: string): string {
  return value.replace(FIELD_LABEL, '');
}

/** Field value from a line range (typed blocks keep the raw range). */
export function sliceFieldRange(sources: Record<string, string>, range: V5Range): string {
  return stripFieldLabel(sliceSourceLines(sources, range));
}

function rangeValue(value: unknown, sources: Record<string, string>): V5Range {
  if (!object(value) || typeof value.source_id !== 'string' || typeof value.start_line !== 'number' || typeof value.end_line !== 'number') return fail('source range');
  const range = { source_id: value.source_id, start_line: value.start_line, end_line: value.end_line };
  sliceSourceLines(sources, range);
  return range;
}

/** Invalid folded decisions fall back to the caller's target and no tag/preview. */
export function validateClipIngestV5(value: unknown, options: V5ValidationOptions): V5Plan {
  if (!object(value) || value.schema_version !== 5 || !object(value.decision) || !object(value.fields) || !Array.isArray(value.items)) return fail('schema');
  const decision = value.decision;
  const fields: Record<string, V5FieldValue> = {};
  for (const [id, raw] of Object.entries(value.fields)) {
    if (options.fieldIds && !options.fieldIds.includes(id)) return fail('field id');
    if (object(raw)) fields[id] = rangeValue(raw, options.sources);
    else if (options.verbatimFieldIds?.includes(id)) return fail('verbatim field');
    else if (typeof raw === 'string') fields[id] = raw;
    else if (Array.isArray(raw) && raw.every((entry) => typeof entry === 'string')) fields[id] = raw;
    else return fail('field value');
  }
  let textCount = 0;
  const items: V5Item[] = value.items.map((raw): V5Item => {
    if (!object(raw)) return fail('item');
    if (raw.type === 'text') {
      textCount += 1;
      return { type: 'text', text: bounded(raw.text, 160, 'text') };
    }
    if (raw.type === 'verbatim') {
      if (raw.kind !== 'prompt' && raw.kind !== 'code' && raw.kind !== 'quote') return fail('verbatim kind');
      return { type: 'verbatim', kind: raw.kind, label: bounded(raw.label, 40, 'label'), ...rangeValue(raw, options.sources) };
    }
    return fail('item type');
  });
  if (textCount > (options.detailLevel === 'detailed' ? 8 : 3)) return fail('text count');
  return {
    schema_version: 5,
    decision: {
      target_id: typeof decision.target_id === 'string' && decision.target_id && (!options.targetIds || options.targetIds.includes(decision.target_id)) ? decision.target_id : null,
      supertag_id: typeof decision.supertag_id === 'string' && decision.supertag_id && (decision.supertag_id === 'none' || !options.supertagIds || options.supertagIds.includes(decision.supertag_id)) ? decision.supertag_id : 'none',
      // Mobile has no image candidates.
      preview: 'none',
      difficulty: typeof decision.difficulty === 'number' && Number.isFinite(decision.difficulty) ? decision.difficulty : 0,
    },
    title: bounded(value.title, 60, 'title'),
    lead: bounded(value.lead, 120, 'lead'),
    fields,
    items,
  };
}

/** Canonical form matching the existing ingest URL normalization. */
export function normalizeClipUrl(input: string): string {
  const raw = input.trim();
  try {
    const parsed = new URL(raw);
    if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname || parsed.username || parsed.password) return '';
    const params: [string, string][] = [];
    parsed.searchParams.forEach((value, key) => {
      if (/token|secret|password|passwd|api[_-]?key|credential|authorization/i.test(key)) throw new Error('secret');
      if (!/^utm_/i.test(key) && !/^(fbclid|gclid)$/i.test(key)) params.push([key, value]);
    });
    const compare = (a: string, b: string): number => {
      const left = Array.from(a, (c) => c.codePointAt(0)!);
      const right = Array.from(b, (c) => c.codePointAt(0)!);
      for (let i = 0; i < Math.min(left.length, right.length); i += 1) {
        if (left[i] !== right[i]) return left[i] - right[i];
      }
      return left.length - right.length;
    };
    params.sort(([ak, av], [bk, bv]) => compare(ak, bk) || compare(av, bv));
    const quotePlus = (value: string) => encodeURIComponent(value).replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`).replace(/%20/g, '+');
    const query = params.map(([key, value]) => `${quotePlus(key)}=${quotePlus(value)}`).join('&');
    // urlsplit retains the original path rather than percent-encoding it.
    const parts = raw.match(/^https?:\/\/([^/?#]+)([^?#]*)/i);
    if (!parts || parts[1].includes('@')) return '';
    const path = parts[2].replace(/\/+$/, '') || '/';
    const authority = parts[1];
    const hostPart = authority.startsWith('[') ? authority.slice(0, authority.indexOf(']') + 1) : authority.replace(/:\d*$/, '');
    const host = hostPart.toLowerCase().replace(/\.+$/, '');
    return `${parsed.protocol}//${host}${parsed.port ? `:${parsed.port}` : ''}${path}${query ? `?${query}` : ''}`;
  } catch { return ''; }
}

export function normalizePrompt(input: string): string {
  return input.normalize('NFKC').trim().replace(/\s+/gu, ' ').toLowerCase();
}


/** Compare ignoring whitespace, punctuation/symbols, width and case. */
export function comparableText(value: string): string {
  return value.normalize('NFKC').replace(/[^\p{L}\p{N}]+/gu, '').toLowerCase();
}

export function fieldTexts(values: Iterable<V5FieldValue | string>): string[] {
  const result: string[] = [];
  for (const value of values) {
    if (Array.isArray(value)) result.push(...value, value.join('; '));
    else if (typeof value === 'string') result.push(value);
  }
  return result;
}

/** A text row repeating the lead or a field value adds nothing. */
export function isRedundantText(text: string, known: string[]): boolean {
  const key = comparableText(text);
  return Boolean(key) && known.some((item) => Boolean(item) && comparableText(item) === key);
}

export type V5StoredChild =
  | { type: 'text'; text: string }
  | { type: 'verbatim'; kind: 'prompt' | 'code' | 'quote'; label: string; content: string }
  | { type: 'url'; text: string };

/** Stored structure: lead row first, non-redundant items, then URL rows (same as the server writer). */
export function materializeClipIngestV5(plan: V5Plan, sources: Record<string, string>, urls: string[] = []): {
  title: string; description: string; supertag_id: string; fields: Record<string, string | string[]>; children: V5StoredChild[];
} {
  const fields: Record<string, string | string[]> = {};
  for (const [id, value] of Object.entries(plan.fields)) fields[id] = typeof value === 'object' && !Array.isArray(value) ? sliceFieldRange(sources, value) : value;
  const children: V5StoredChild[] = [];
  if (plan.lead.trim()) children.push({ type: 'text', text: plan.lead });
  const known = [plan.lead, ...fieldTexts(Object.values(fields))];
  for (const item of plan.items) {
    if (item.type === 'text') { if (!isRedundantText(item.text, known)) children.push({ type: 'text', text: item.text }); continue; }
    children.push({ type: 'verbatim', kind: item.kind, label: item.label, content: sliceSourceLines(sources, item) });
  }
  for (const url of [...new Set(urls.map(normalizeClipUrl))]) children.push({ type: 'url', text: url });
  return { title: plan.title, description: plan.lead, supertag_id: plan.decision.supertag_id, fields, children };
}
