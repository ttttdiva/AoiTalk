import { docsRepo } from '../repositories/docs';
import type { ClipIngestDocBlockInput } from '../repositories/docs';
import type { DocsNode, DocsSupertag } from '../types/api';
import type { ClipIngestResult } from './docs-api';
import { sha256Hex } from './auth';
import { generateMobileLlmReply, getConfiguredClipIngestMobileLlmSettings } from './mobile-llm';
import { loadClipIngestTargets, getClipIngestTargetId, type ClipIngestTarget } from './clip-ingest-targets';
import { getSucceededLocalClipIngestResult, type ClipIngestOperationIdentity } from '../repositories/pending-clip-ingest';
import { redactSensitiveUrlsForPrompt } from './clip-url';
import { fieldTexts, isRedundantText, normalizeClipUrl, normalizePrompt, stripFieldLabel, sliceFieldRange, sliceSourceLines, validateClipIngestV5, type V5Plan } from './clip-ingest-v5';

export class LocalClipIngestUnavailableError extends Error {
  constructor(message: string) { super(message); this.name = 'LocalClipIngestUnavailableError'; }
}
export interface LocalClipIngestOptions {
  allowUnfetchedUrls?: boolean;
  allowWithoutLlm?: boolean;
  operation?: ClipIngestOperationIdentity;
  detailLevel?: 'brief' | 'detailed';
  quality?: 'auto' | 'high';
  targetNodeId?: string | null;
}
export function extractUrls(source: string): string[] {
  return [...new Set((source.match(/https?:\/\/[^\s<>"'`]+/g) ?? []).map((s) => normalizeClipUrl(s.replace(/[),.。、」』】\]]+$/, ''))).filter(Boolean))];
}
/** Input candidates are only compared to previously identified prompt keys. */
function promptKeyCandidates(source: string): string[] {
  const values: string[] = [];
  const lines = source.split('\n');
  for (let i = 0; i < lines.length; i += 1) {
    if (!/^[ \t]*(?:prompt|プロンプト)[ \t]*[:：]/i.test(lines[i])) continue;
    const block = [stripFieldLabel(lines[i])];
    for (let j = i + 1; j < lines.length && !/^[ \t]*(?:negative[ \t]*prompt|ネガティブ|parameters?|パラメータ|steps|model|モデル)[ \t]*[:：]/i.test(lines[j]); j += 1) block.push(lines[j]);
    values.push(block.join('\n').trim());
  }
  return [...new Set(values.map(normalizePrompt).filter(Boolean).map((value) => `prompt:${sha256Hex(value)}`))];
}
function generatedPromptKeys(plan: V5Plan, sources: Record<string, string>, fields: Array<{ id: string; name: string; options_json?: Record<string, unknown> | null }>): string[] {
  const ids = new Set(fields.filter((field) => field.options_json?.verbatim === true && /^(?:prompt|プロンプト)$/i.test(field.name.trim())).map((field) => field.id));
  const values = Object.entries(plan.fields).filter(([id]) => ids.has(id)).map(([, value]) => typeof value === 'object' && !Array.isArray(value) ? sliceFieldRange(sources, value) : '');
  for (const item of plan.items) if (item.type === 'verbatim' && item.kind === 'prompt') values.push(stripFieldLabel(sliceSourceLines(sources, item)));
  return [...new Set(values.map(normalizePrompt).filter(Boolean).map((value) => `prompt:${sha256Hex(value)}`))];
}
async function targetNode(target: ClipIngestTarget): Promise<DocsNode | null> {
  return target.nodeId ? docsRepo.getNode(target.nodeId) : docsRepo.getNodeBySystemKey(target.nodeSystemKey);
}
async function allowed(node: DocsNode): Promise<boolean> {
  const queue = [node]; const seen = new Set<string>();
  while (queue.length && seen.size < 64) {
    const current = queue.pop()!;
    if (seen.has(current.id)) continue;
    seen.add(current.id);
    if (current.archived_at || current.system_key === 'foam_source_grounded_v1:root.Film') return false;
    for (const id of new Set([current.parent_id, current.root_page_id].filter((v): v is string => Boolean(v) && !seen.has(v!)))) {
      const parent = await docsRepo.getNode(id);
      if (!parent || parent.workspace_id !== node.workspace_id) return false;
      queue.push(parent);
    }
  }
  return queue.length === 0;
}
const excludedSystem = /^(day|task|email|email_message|meeting|meeting_minutes|project_info|work_intake|person|device|recurring_cost|scenario_.*)$/;
async function candidates(targets: DocsNode[]): Promise<{ tags: DocsSupertag[]; names: Record<string, string> }> {
  const tags = await docsRepo.listSupertags();
  const byId = new Map(tags.map((tag) => [tag.id, tag]));
  const counts = new Map<string, number>();
  const queue = [...targets]; const seen = new Set<string>();
  while (queue.length) {
    const node = queue.shift()!;
    if (seen.has(node.id) || node.archived_at) continue;
    seen.add(node.id);
    for (const tag of await docsRepo.getNodeTags(node.id)) counts.set(tag.id, (counts.get(tag.id) ?? 0) + 1);
    queue.push(...await docsRepo.listChildren(node.id));
  }
  const names: Record<string, string> = {};
  for (const tag of tags) {
    const chain: string[] = []; const visited = new Set<string>(); let current: DocsSupertag | undefined = tag;
    while (current && !visited.has(current.id)) { visited.add(current.id); chain.unshift(current.name); current = current.parent_supertag_id ? byId.get(current.parent_supertag_id) : undefined; }
    names[tag.id] = chain.join(' > ');
  }
  return { tags: tags.filter((tag) => targets.some((node) => node.workspace_id === tag.workspace_id) && (tag.config_json?.clip_eligible === true || (tag.config_json?.clip_eligible !== false && !excludedSystem.test(tag.system_key ?? '') && (counts.get(tag.id) ?? 0) > 0))).sort((a, b) => (counts.get(b.id) ?? 0) - (counts.get(a.id) ?? 0)).slice(0, 200), names };
}
function fallbackPlan(source: string): V5Plan {
  return { schema_version: 5, decision: { target_id: null, supertag_id: 'none', preview: 'none', difficulty: 0 }, title: [...(source.split('\n').find((s) => s.trim())?.trim() || 'オフライン取り込み')].slice(0, 60).join(''), lead: '', fields: {}, items: [{ type: 'verbatim', kind: 'quote', label: '原文', source_id: 'source:0', start_line: 1, end_line: source.split('\n').length }] };
}
// Match the server's plain text labels. V5 is only the local writer's data format.
function readClipLines(text: string) {
  const records: [string, string][] = [];
  let section = '';
  let dropped = 0;
  let pending = false;
  for (const line of text.split(/\r?\n/).map((s) => s.trim())) {
    if (!line) continue;
    if (/^(?:```|~~~)/.test(line)) { if (!pending) section = ''; continue; }
    const body = line.replace(/^(?:[-－＊+•・●]|\*(?!\*)|[0-9０-９]+[.)．）])\s*/, '');
    const match = body.match(/^[#*`【\s]*(タイトル|要約|要点|原文項目|項目|原文|保存先|タグ)[*`】\s]*(?:[:：]\s*(?:\*\*)?\s*(.*))?$/);
    if (match) {
      if (pending) dropped++;
      const [, label, value] = match;
      if (value) records.push([label, value]);
      section = value ? '' : label;
      pending = !value;
    } else if (section && body && (body !== line || (pending && !/[:：]/.test(body)))) {
      records.push([section, body]);
      pending = false;
    } else if (body !== line || /[:：]/.test(body)) {
      dropped++;
    }
  }
  return { records, dropped: dropped + Number(pending) };
}

function boundedRows(rows: string[], limit: number) {
  const kept = [];
  for (const row of rows) {
    if (row.length + 1 > limit) continue;
    kept.push(row);
    limit -= row.length + 1;
  }
  return kept.join('\n');
}

function sourceRange(columns: string[], sources: Record<string, string>) {
  const [id = '', start = '', end = ''] = columns;
  const range = { source_id: id.replace('：', ':'), start_line: Number(start), end_line: Number(end || start) };
  sliceSourceLines(sources, range);
  return range;
}

async function runLocalClipIngestAttempt(input: string, options: LocalClipIngestOptions): Promise<ClipIngestResult> {
  if (options.operation) { const result = await getSucceededLocalClipIngestResult(options.operation); if (result) return result; }
  const source = input.replace(/\r\n?/g, '\n');
  const urls = extractUrls(source);
  if (urls.length && !options.allowUnfetchedUrls) throw new LocalClipIngestUnavailableError('URL本文は端末から安全に取得できないため、サーバー接続後に取り込みます');
  const targets = await loadClipIngestTargets({ allowRemote: false });
  const resolved: { setting: ClipIngestTarget; node: DocsNode }[] = [];
  for (const setting of targets) { const node = await targetNode(setting); if (node && await allowed(node)) resolved.push({ setting, node }); }
  let explicit: DocsNode | null = null;
  if (options.targetNodeId) { explicit = await docsRepo.getNode(options.targetNodeId); if (!explicit || !await allowed(explicit)) throw new LocalClipIngestUnavailableError('指定された保存先を確認できません'); }
  if (!resolved.length && !explicit) throw new LocalClipIngestUnavailableError('取り込み先設定のキャッシュがありません');
  const fallback = resolved.find((item) => item.setting.fallback) ?? resolved[0];
  const validTargets = explicit ? [explicit] : resolved.map((item) => item.node);
  const initialKeys = [...new Set([...urls.map((url) => `url:${sha256Hex(url)}`), ...promptKeyCandidates(source)])];
  const matches = await Promise.all(validTargets.map(async (target) => ({ target, match: await docsRepo.findClipIngestDuplicate(target.id, initialKeys, urls) })));
  const rank = (a: { match: { node: DocsNode } | null }, b: { match: { node: DocsNode } | null }) =>
    (b.match!.node.updated_at ?? '').localeCompare(a.match!.node.updated_at ?? '') || a.match!.node.id.localeCompare(b.match!.node.id);
  let found = matches.filter((entry) => entry.match).sort(rank)[0];
  let existing = found?.match ?? null;
  let expectedSnapshot: string | undefined;
  let existingFields: Awaited<ReturnType<typeof docsRepo.getQueryNodeFieldValues>> = [];
  let existingTags: DocsSupertag[] = [];
  const { tags, names } = await candidates(validTargets);
  let fieldsByTag: Awaited<ReturnType<typeof docsRepo.getClipSupertagFields>> = {};
  let allFields: (typeof fieldsByTag)[string] = [];
  const sources = { 'source:0': source };
  const loadExisting = async () => {
    if (existing) {
      expectedSnapshot = await docsRepo.getClipIngestSnapshot(existing.node.id);
      const [node, children, fields, nodeTags] = await Promise.all([
        docsRepo.getNode(existing.node.id), docsRepo.listChildren(existing.node.id),
        docsRepo.getQueryNodeFieldValues(existing.node.id), docsRepo.getNodeTags(existing.node.id),
      ]);
      if (!node || expectedSnapshot !== await docsRepo.getClipIngestSnapshot(existing.node.id)) throw new Error('CLIP_INGEST_DUPLICATE_CHANGED');
      existing = { node, children };
      existingFields = fields;
      existingTags = nodeTags;
    }
    fieldsByTag = await docsRepo.getClipSupertagFields([...new Set([...tags, ...existingTags].map((tag) => tag.id))]);
    allFields = Object.values(fieldsByTag).flat();
  };
  await loadExisting();
  let settings: Awaited<ReturnType<typeof getConfiguredClipIngestMobileLlmSettings>> = null;
  try { settings = await getConfiguredClipIngestMobileLlmSettings(options.quality === 'high' ? 'strong' : 'light'); } catch (error) { if (!options.allowWithoutLlm && !existing) throw new LocalClipIngestUnavailableError(`端末LLM設定を読み込めません: ${String(error)}`); }
  const compose = async (): Promise<V5Plan> => {
    if (!settings) throw new Error('モバイルLLMが未設定です');
    const limit = options.detailLevel === 'detailed' ? 8 : 3;
    const context = [
      ...(existing ? [
        { title: existing.node.title, lead: existing.node.description },
        ...existingFields.map(({ field, value }) => ({ id: field.id, value })),
        ...existing.children.map((child) => ({ title: child.title, body: child.body_json })),
      ] : resolved.map(({ setting }) => ({
        id: getClipIngestTargetId(setting), label: setting.label, breadcrumb: setting.breadcrumb, routing_hint: setting.routingHint,
      }))),
      ...(existing ? existingTags : tags).map((tag, index) => ({
        id: tag.id, name: names[tag.id] ?? tag.name, fields: fieldsByTag[tag.id],
        instructions: index < 30 ? tag.ai_instructions : undefined,
      })),
    ];
    const prompt = redactSensitiveUrlsForPrompt([
      existing ? '既存トピックに追記します。新しい要点と空の項目だけを補ってください。' : '入力を1件のカードに整理してください。',
      '次の形式で1項目1行。',
      'タイトル: 短い名称（60字以内）',
      '要約: 1文（120字以内）',
      `要点: 内容（各160字以内、最大${limit}件）`,
      '原文: 種類（prompt/code/quote） | source:0 | 開始行 | 終了行 | ラベル',
      ...(!existing && !explicit && resolved.length > 1 ? ['保存先: 保存先候補のID'] : []),
      ...(!existing && tags.length ? ['タグ: タグ候補のIDまたはnone'] : []),
      ...(allFields.length ? ['項目: field_id | 値（複数は行を繰り返す）', '原文項目: verbatim指定のfield_id | source:0 | 開始行 | 終了行'] : []),
      '資料:', boundedRows(context.map((entry) => JSON.stringify(entry)), 48_000),
      '入力 source:0:', boundedRows(source.split('\n').map((line, i) => `${i + 1}: ${line}`), 30_000),
    ].join('\n'));
    const reply = await generateMobileLlmReply(settings, [], prompt);
    const parsed = readClipLines(reply.content);
    let { dropped } = parsed;
    const targetIds = resolved.map(({ setting }) => getClipIngestTargetId(setting));
    const decision = { target_id: null as string | null, supertag_id: 'none', preview: 'none', difficulty: 0 };
    for (const [key, value] of parsed.records) {
      if (key === '保存先') {
        if (targetIds.includes(value)) decision.target_id = value;
        else if (value !== 'none' && value !== 'null') dropped++;
      } else if (key === 'タグ') {
        if (value === 'none' || tags.some((tag) => tag.id === value)) decision.supertag_id = value;
        else dropped++;
      }
    }
    const target = found?.target ?? explicit ?? resolved.find(({ setting }) => getClipIngestTargetId(setting) === decision.target_id)?.node ?? fallback?.node;
    if (tags.some((tag) => tag.id === decision.supertag_id && tag.workspace_id !== target?.workspace_id)) {
      decision.supertag_id = 'none';
      dropped++;
    }
    const selected = existing ? existingTags.flatMap((tag) => fieldsByTag[tag.id] ?? []) : fieldsByTag[decision.supertag_id] ?? [];
    const allowedFields = new Map(selected.map((field) => [field.id, field]));
    const fields: V5Plan['fields'] = {};
    const items: V5Plan['items'] = [];
    let title = '', lead = '', points = 0;
    for (const [key, value] of parsed.records) {
      if (key === 'タイトル') title = [...value].slice(0, 60).join('');
      if (key === '要約') lead = [...value].slice(0, 120).join('');
      if (key === '要点') {
        if (points++ < limit) items.push({ type: 'text', text: [...value].slice(0, 160).join('') });
        else dropped++;
      }
      if (!['原文', '項目', '原文項目'].includes(key)) continue;
      const [id, ...columns] = value.split(/[|｜]/).map((part) => part.trim());
      try {
        if (key === '原文') {
          if (id !== 'prompt' && id !== 'code' && id !== 'quote') { dropped++; continue; }
          const label = [...columns.slice(3).join('|')].slice(0, 40).join('');
          items.push({ type: 'verbatim', kind: id, label, ...sourceRange(columns, sources) });
        } else if (!allowedFields.has(id)) dropped++;
        else if (key === '原文項目') fields[id] = sourceRange(columns, sources);
        else {
          const entry = columns.join('|');
          const prior = fields[id];
          if (!entry || allowedFields.get(id)?.options_json?.verbatim === true || (typeof prior === 'object' && !Array.isArray(prior))) dropped++;
          else if (Array.isArray(prior)) prior.push(entry);
          else fields[id] = prior ? [prior, entry] : entry;
        }
      } catch { dropped++; }
    }
    if (dropped) console.warn('model reply job=clip_ingest_local dropped=' + dropped);
    if (!title && !lead && !items.length && !Object.keys(fields).length) throw new Error('利用できる項目がありません');
    return validateClipIngestV5({
      schema_version: 5, decision, title: title || fallbackPlan(source).title, lead, fields, items,
    }, {
      sources, detailLevel: options.detailLevel, targetIds, supertagIds: tags.map((tag) => tag.id),
      fieldIds: [...allowedFields.keys()], verbatimFieldIds: selected.filter((field) => field.options_json?.verbatim === true).map((field) => field.id),
    });
  };
  const noAdditionalText = source.replace(/https?:\/\/[^\s<>"'`]+/g, '').trim() === '';
  const allUrlsAlreadyPresent = Boolean(existing && urls.every((url) => existing!.children.some((child) => child.title === url)));
  let skipExisting = Boolean(existing && (!settings || (noAdditionalText && allUrlsAlreadyPresent)));
  let plan: V5Plan;
  if (skipExisting && existing) {
    plan = { schema_version: 5, decision: { target_id: null, supertag_id: 'none', preview: 'none', difficulty: 0 }, title: existing.node.title, lead: '', fields: {}, items: [] };
  } else if (!settings) {
    if (!options.allowWithoutLlm) throw new LocalClipIngestUnavailableError('モバイルLLMが未設定です');
    plan = fallbackPlan(source);
  } else {
    try { plan = await compose(); }
    catch (error) {
      if (!options.allowWithoutLlm && !existing) throw new LocalClipIngestUnavailableError(`端末LLMの応答を利用できません: ${String(error)}`);
      if (existing) skipExisting = true;
      plan = existing ? { schema_version: 5, decision: { target_id: null, supertag_id: 'none', preview: 'none', difficulty: 0 }, title: existing.node.title, lead: '', fields: {}, items: [] } : fallbackPlan(source);
    }
  }
  let lateFallback = false;
  const firstKeys = [...new Set([...urls.map((url) => `url:${sha256Hex(url)}`), ...generatedPromptKeys(plan, sources, allFields)])];
  const newlyIdentified = firstKeys.filter((key) => !initialKeys.includes(key));
  if (newlyIdentified.length) {
    const later = await Promise.all(validTargets.map(async (target) => ({ target, match: await docsRepo.findClipIngestDuplicate(target.id, [...new Set([...initialKeys, ...firstKeys])], urls) })));
    const best = later.filter((entry) => entry.match).sort(rank)[0];
    if (best && (!existing || (best.match!.node.id !== existing.node.id && rank(best, { match: existing }) < 0))) {
      const firstPlan = plan;
      found = best;
      existing = best.match;
      await loadExisting();
      // Only this late-discovery path may call the local composer a second time.
      try { plan = await compose(); }
      catch {
        // The first plan was generated without this topic: only text points can
        // be safely reused; the writer removes exact existing rows atomically.
        lateFallback = true;
        plan = { ...firstPlan, fields: {}, items: firstPlan.items.filter((item) => item.type === 'text') };
      }
      skipExisting = false;
    }
  }
  const chosen = found?.target ?? explicit ?? resolved.find(({ setting }) => getClipIngestTargetId(setting) === plan.decision.target_id)?.node ?? fallback?.node;
  if (!chosen) throw new LocalClipIngestUnavailableError('保存先を判定できません');
  const fieldValues: Record<string, string | string[]> = {};
  for (const [id, value] of Object.entries(plan.fields)) fieldValues[id] = typeof value === 'object' && !Array.isArray(value) ? sliceFieldRange(sources, value) : value;
  // Same writer rules as the server: the lead is also the first text row
  // (not re-added to an existing topic that already has a lead), and text
  // rows repeating the lead or a field value are dropped.
  const existingLead = existing?.node.description?.trim() ?? '';
  const leadRows = plan.lead.trim() && !existingLead ? [{ text: plan.lead }] : [];
  const knownTexts = [plan.lead, existingLead, ...fieldTexts(Object.values(fieldValues))];
  const items: Array<{ text: string } | { block: ClipIngestDocBlockInput }> = [...leadRows, ...plan.items.filter((item) => item.type !== 'text' || !isRedundantText(item.text, knownTexts)).map((item): { text: string } | { block: ClipIngestDocBlockInput } => {
    if (item.type === 'text') return { text: item.text };
    const content = sliceSourceLines(sources, item);
    return { block: { label: item.label || '原文', blockType: item.kind === 'code' ? 'code' : 'markdown', content, clipIngest: { schema_version: 5, source_id: item.source_id, start_line: item.start_line, end_line: item.end_line, kind: item.kind, source_type: 'input', sha256: sha256Hex(content), char_count: [...content].length, line_count: content.split('\n').length, blank_line_count: content.split('\n').filter((line) => !line).length } } };
  })];
  if (!lateFallback) items.push(...urls.map((text) => ({ text })));
  const children = await docsRepo.listChildren(chosen.id);
  const sortOrder = children.length ? Math.min(...children.map((node) => node.sort_order ?? 1024)) - 1024 : 1024;
  const title = plan.title === chosen.title ? `${plan.title}（Clip）` : plan.title;
  const keys = [...new Set([...firstKeys.filter((key) => !lateFallback || !key.startsWith('url:') || urls.some((url) => `url:${sha256Hex(url)}` === key && existing?.children.some((child) => child.title === url))), ...generatedPromptKeys(plan, sources, allFields)])];
  const selectedTag = tags.find((tag) => tag.id === plan.decision.supertag_id);
  if (!existing && selectedTag && selectedTag.workspace_id !== chosen.workspace_id) throw new LocalClipIngestUnavailableError('保存先とタグのワークスペースが一致しません');
  const decision = existing ? (skipExisting ? 'duplicate_skip' : 'append') : 'create';
  const base: ClipIngestResult = { target_id: chosen.id, target_label: chosen.title, action: 'create', changed_node_id: null, changed_node_title: null, open_node_id: '', open_node_title: '', direct_urls: [], supplemental_urls: [], failed_urls: [], used_urls: [], unconfirmed: urls.length ? ['URL本文は未取得です'] : [] };
  const node = await docsRepo.createClipIngestTree({ parentId: chosen.id, rootPageId: chosen.root_page_id ?? chosen.id, projectId: chosen.project_id ?? null, title, description: plan.lead, sortOrder, outline: [], items, dedupe: { keys: skipExisting ? [] : keys, lookupKeys: [...new Set([...initialKeys, ...keys])], lookupUrls: urls, expectedSnapshot, existingNodeId: existing?.node.id ?? null, decision }, supertagId: plan.decision.supertag_id === 'none' ? null : plan.decision.supertag_id, fieldValues, bodyJson: { clip_ingest: { schema_version: 5, ...(options.operation ? { operation_key: options.operation.operationKey } : {}) } }, sourceRefs: [{ source_id: 'source:0', source_type: 'input', used: true }, ...urls.map((url) => ({ source_id: 'source:0', source_type: 'input', url, used: true }))], ...(options.operation ? { operation: { ...options.operation, result: base as unknown as Record<string, unknown> } } : {}) });
  const action = node.clipIngestAction ?? decision;
  return { ...base, action, changed_node_id: action === 'duplicate_skip' ? null : node.id, changed_node_title: action === 'duplicate_skip' ? null : node.title, open_node_id: node.id, open_node_title: node.title };
}

/** A changed snapshot is rolled back; the user can retry after Docs sync. */
export async function runLocalClipIngest(input: string, options: LocalClipIngestOptions = {}): Promise<ClipIngestResult> {
  try { return await runLocalClipIngestAttempt(input, options); }
  catch (error) {
    if (error instanceof Error && error.message === 'CLIP_INGEST_DUPLICATE_CHANGED') {
      throw new Error('取り込み先が同時に更新されました。Docs の同期を確認してから、新しい操作として再実行してください');
    }
    throw error;
  }
}
