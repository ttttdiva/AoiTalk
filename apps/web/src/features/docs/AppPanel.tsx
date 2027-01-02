import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { hashFor } from '../../shell/routes';
import { browse, describe, properties } from './api';
import { fieldInput, label, type Branch, type Doc, type Field, type FieldValue, type Properties, type Tag } from './model';
import { follow, type OpenPage } from './navigation';
import css from './tables.module.css';

/**
 * Supertagアプリ・レコード表埋め込み:
 * 1. display_props.supertag_app（system_key）指定ページ: 従来の表＋グラフ表示（見出しセクション配下の孫と直下子の両方に対応）
 * 2. registry_root_id でこのページを指す Supertag、または default_layout が table / dashboard の同名 Supertag があり、
 *    直下の子がそのレコードと型付きフィールドを持つページ（例: アプリケーション台帳）: 本文上部に表形式で表示する。
 *    表示形式の指定がない同名 Supertag（資料・感想など）は、従来どおりアウトラインで読む。
 * レコードでない通常の子（運用ルールなど）は表に混ぜず下のアウトラインへ残す。
 */
export interface AppRow {
  node: Doc;
  details: Properties;
}

export type TableTarget =
  | { tag: Tag; mode: 'app'; appKey: string }
  | { tag: Tag; mode: 'records' };

const MAX_BROWSE_PAGES = 25;
const FETCH_CONCURRENCY = 6;
const PROGRESSIVE_STEP = 12;
const CACHE_LIMIT = 500;
const HEX_COLOR = /^#[0-9a-fA-F]{3,8}$/;
// 表のない通常ページで再計算しても同じ参照を返す（購読側の無駄な再実行を防ぐ）
const NO_CONFIG: NonNullable<Tag['config_json']> = {};
const NO_ROWS: AppRow[] = [];
const NO_CHART: ReturnType<typeof aggregateAppChart> = [];

export type PropertiesCache = Map<string, Properties>;

export function createPropertiesCache(): PropertiesCache {
  return new Map<string, Properties>();
}

function cacheKey(node: Pick<Doc, 'id' | 'updated_at'>): string {
  return `${node.id}:${node.updated_at || ''}`;
}

function readCachedProperties(cache: PropertiesCache | undefined, node: Pick<Doc, 'id' | 'updated_at'>): Properties | undefined {
  if (!cache || !node.updated_at) return undefined;
  const key = cacheKey(node);
  const hit = cache.get(key);
  if (!hit) return undefined;
  cache.delete(key);
  cache.set(key, hit);
  return hit;
}

function writeCachedProperties(cache: PropertiesCache | undefined, node: Pick<Doc, 'id' | 'updated_at'>, value: Properties) {
  if (!cache || !node.updated_at) return;
  const key = cacheKey(node);
  cache.delete(key);
  cache.set(key, value);
  while (cache.size > CACHE_LIMIT) {
    const oldest = cache.keys().next().value;
    if (oldest === undefined) break;
    cache.delete(oldest);
  }
}

export function resolveTableTarget(node: Doc, supertags: readonly Tag[] | undefined): TableTarget | null {
  if (!supertags?.length) return null;
  const rawAppKey = node.display_props?.supertag_app;
  if (typeof rawAppKey === 'string' && rawAppKey.trim()) {
    const appKey = rawAppKey.trim();
    const matched = supertags.find((item) => item.system_key === appKey);
    return matched ? { tag: matched, mode: 'app', appKey } : null;
  }
  if (node.node_type === 'search') return null;
  const byRoot = supertags.find((item) => item.config_json?.registry_root_id === node.id);
  if (byRoot) return { tag: byRoot, mode: 'records' };

  const title = node.title.trim();
  if (!title) return null;
  const byName = supertags.find((item) => {
    if (item.name.trim() !== title) return false;
    const layout = item.config_json?.default_layout;
    return layout === 'table' || layout === 'dashboard';
  });
  return byName ? { tag: byName, mode: 'records' } : null;
}

export function aggregateAppChart(
  rows: AppRow[],
  categoryKey: string | undefined,
  amountKey: string | undefined,
  aggregation: string | undefined,
): Array<{ label: string; value: number; count: number }> {
  if (!categoryKey || !amountKey) return [];
  const groups = new Map<string, { sum: number; count: number }>();
  for (const row of rows) {
    const categoryField = row.details.fields.find((field) => field.system_key === categoryKey);
    const amountField = row.details.fields.find((field) => field.system_key === amountKey);
    const labelText = categoryField
      ? fieldInput(row.details.field_values.find((value) => value.field_id === categoryField.id)).trim()
      : '';
    const amount = amountField
      ? row.details.field_values.find((value) => value.field_id === amountField.id)?.value_number
      : undefined;
    if (typeof amount !== 'number' || !Number.isFinite(amount)) continue;
    const key = labelText || row.node.title;
    const group = groups.get(key) ?? { sum: 0, count: 0 };
    group.sum += amount;
    group.count += 1;
    groups.set(key, group);
  }
  return Array.from(groups.entries())
    .map(([labelText, group]) => ({
      label: labelText,
      value: aggregation === 'average' ? group.sum / group.count : group.sum,
      count: group.count,
    }))
    .sort((a, b) => b.value - a.value);
}

function formatGroupedNumber(value: number): string {
  return value.toLocaleString('ja-JP', { maximumFractionDigits: 3 });
}

function formatPlainNumber(value: number): string {
  if (Number.isInteger(value)) return String(value);
  return String(Number(value.toFixed(3)));
}

export function formatCellValue(
  field: Field,
  value: FieldValue | undefined,
  options?: { groupNumber?: boolean },
): string {
  if (!value) return '';
  if (value.target_node_id) return '参照先';
  if (field.field_type === 'number' && typeof value.value_number === 'number' && Number.isFinite(value.value_number)) {
    return options?.groupNumber ? formatGroupedNumber(value.value_number) : formatPlainNumber(value.value_number);
  }
  if (field.field_type === 'date') {
    const raw = (value.value_datetime || value.value_text || '').trim();
    return raw ? raw.slice(0, 10) : '';
  }
  if (field.field_type === 'checkbox') {
    const raw = fieldInput(value);
    if (raw === 'true') return 'はい';
    if (raw === 'false') return 'いいえ';
    return '';
  }
  if (field.field_type === 'options') {
    if (Array.isArray(value.value_json)) {
      return value.value_json.map((item) => String(item ?? '').trim()).filter(Boolean).join('、');
    }
    return fieldInput(value).trim();
  }
  if (typeof value.value_number === 'number' && Number.isFinite(value.value_number)) {
    return options?.groupNumber ? formatGroupedNumber(value.value_number) : formatPlainNumber(value.value_number);
  }
  return fieldInput(value).trim();
}

export function collectColumns(tag: Tag, rows: AppRow[], appKey?: string): Field[] {
  const fieldMap = new Map<string, Field>();
  const linkOrder = new Map<string, number>();
  const firstSeen = new Map<string, number>();
  let orderCounter = 0;

  if (appKey) {
    for (const row of rows) {
      for (const field of row.details.fields) {
        if (field.system_key?.startsWith(appKey + '_')) {
          if (!fieldMap.has(field.id)) firstSeen.set(field.id, orderCounter++);
          fieldMap.set(field.id, field);
        }
      }
    }
  }

  if (fieldMap.size === 0) {
    for (const row of rows) {
      const onlyThisTag = row.details.supertags.length === 1 && row.details.supertags[0]?.id === tag.id;
      const linkedIds = new Set<string>();
      for (const link of row.details.supertag_fields) {
        if (link.supertag_id === tag.id || (link.supertag_id == null && onlyThisTag)) {
          linkedIds.add(link.field_id);
          if (typeof link.sort_order === 'number' && !linkOrder.has(link.field_id)) {
            linkOrder.set(link.field_id, link.sort_order);
          }
        }
      }
      const explicitMatch = row.details.fields.filter(
        (field) => field.supertag_id === tag.id || linkedIds.has(field.id),
      );
      const chosen = explicitMatch.length > 0
        ? explicitMatch
        : (onlyThisTag && row.details.supertag_fields.length === 0 ? row.details.fields : []);
      for (const field of chosen) {
        if (!fieldMap.has(field.id)) firstSeen.set(field.id, orderCounter++);
        fieldMap.set(field.id, field);
      }
    }
  }

  const pinned = tag.pinned_field_ids ?? [];
  return Array.from(fieldMap.values()).sort((a, b) => {
    const pa = pinned.indexOf(a.id);
    const pb = pinned.indexOf(b.id);
    if (pa !== -1 || pb !== -1) return (pa === -1 ? 999 : pa) - (pb === -1 ? 999 : pb);
    const la = linkOrder.get(a.id);
    const lb = linkOrder.get(b.id);
    if (la !== undefined || lb !== undefined) {
      const diff = (la ?? Number.MAX_SAFE_INTEGER) - (lb ?? Number.MAX_SAFE_INTEGER);
      if (diff !== 0) return diff;
    }
    const sa = a.sort_order ?? Number.MAX_SAFE_INTEGER;
    const sb = b.sort_order ?? Number.MAX_SAFE_INTEGER;
    if (sa !== sb) return sa - sb;
    return (firstSeen.get(a.id) ?? 0) - (firstSeen.get(b.id) ?? 0);
  });
}

async function fetchAllChildren(
  parentId: string,
  initial: Branch,
  signal: AbortSignal,
): Promise<{ nodes: Doc[]; hasChildrenIds: Set<string> }> {
  const nodes: Doc[] = [];
  const seen = new Set<string>();
  const hasChildrenIds = new Set<string>(initial.has_children_ids);
  const push = (items: Doc[]) => {
    for (const item of items) {
      if (seen.has(item.id)) continue;
      seen.add(item.id);
      nodes.push(item);
    }
  };
  push(initial.nodes);
  let cursor = initial.next_cursor;
  for (let pageIndex = 1; cursor && pageIndex < MAX_BROWSE_PAGES; pageIndex++) {
    signal.throwIfAborted();
    const next = await browse(parentId, cursor, signal);
    push(next.nodes);
    for (const id of next.has_children_ids) hasChildrenIds.add(id);
    if (!next.next_cursor || next.next_cursor === cursor) break;
    cursor = next.next_cursor;
  }
  return { nodes, hasChildrenIds };
}

function statusTone(text: string): 'ok' | 'info' | 'warn' | 'danger' | 'neutral' | undefined {
  const normalized = text.trim();
  if (!normalized) return undefined;
  if (/^(稼働確認|稼働中|完了|有効|正常|OK|active|done)$/i.test(normalized)) return 'ok';
  if (/^(予約済|予定|進行中|保留|reserved|planned)$/i.test(normalized)) return 'info';
  if (/^(要確認|注意|警告|pending|warning)$/i.test(normalized)) return 'warn';
  if (/^(設定競合候補|競合|エラー|失敗|障害|error|conflict)$/i.test(normalized)) return 'danger';
  if (/^(解放済|停止|廃止|無効|closed|archived)$/i.test(normalized)) return 'neutral';
  return undefined;
}

function fieldValueOf(row: AppRow, field: Field): FieldValue | undefined {
  return row.details.field_values.find(
    (item) => item.field_id === field.id && (!item.node_id || item.node_id === row.node.id),
  );
}

function formatRowCell(row: AppRow, field: Field, groupedKey: string | undefined): string {
  const raw = fieldValueOf(row, field);
  return formatCellValue(field, raw, { groupNumber: !!groupedKey && field.system_key === groupedKey });
}

interface AppData {
  target: TableTarget;
  rows: AppRow[];
  columns: Field[];
  hiddenIds: string[];
  loadedCount: number;
  totalCandidates: number;
  failedCount: number;
  loadingMore: boolean;
}

type SortState = { fieldId: string; direction: 'asc' | 'desc' } | null;

function sortRecordRows(
  rows: AppRow[],
  columns: Field[],
  activeSort: SortState,
  mode: TableTarget['mode'],
  amountField: Field | undefined,
  groupedKey: string | undefined,
): AppRow[] {
  if (activeSort) {
    const factor = activeSort.direction === 'asc' ? 1 : -1;
    if (activeSort.fieldId === '__title') {
      return [...rows].sort((a, b) => label(a.node).localeCompare(label(b.node), 'ja') * factor);
    }
    const targetField = columns.find((field) => field.id === activeSort.fieldId);
    if (!targetField) return rows;
    return [...rows].sort((a, b) => {
      const va = fieldValueOf(a, targetField);
      const vb = fieldValueOf(b, targetField);
      if (targetField.field_type === 'number') {
        const na = typeof va?.value_number === 'number' && Number.isFinite(va.value_number) ? va.value_number : null;
        const nb = typeof vb?.value_number === 'number' && Number.isFinite(vb.value_number) ? vb.value_number : null;
        if (na === null && nb === null) return 0;
        if (na === null) return 1;
        if (nb === null) return -1;
        return (na - nb) * factor;
      }
      const ta = formatRowCell(a, targetField, groupedKey);
      const tb = formatRowCell(b, targetField, groupedKey);
      if (!ta && !tb) return 0;
      if (!ta) return 1;
      if (!tb) return -1;
      return ta.localeCompare(tb, 'ja', { numeric: true }) * factor;
    });
  }
  if (mode === 'app' && amountField) {
    const amountOf = (row: AppRow) => fieldValueOf(row, amountField)?.value_number ?? -Infinity;
    return [...rows].sort((a, b) => amountOf(b) - amountOf(a));
  }
  return rows;
}

async function loadTableData(params: {
  node: Doc;
  initialPage: Branch;
  preloadedTags: readonly Tag[] | undefined;
  cache: PropertiesCache | undefined;
  signal: AbortSignal;
  onEager: () => void;
  onSnapshot: (snapshot: AppData | null) => void;
}) {
  const { node, initialPage, preloadedTags, cache, signal, onEager, onSnapshot } = params;
  let supertags = preloadedTags;
  if (!supertags?.length) {
    const rootPage = await browse('', null, signal);
    supertags = rootPage.supertags;
  }
  if (signal.aborted) return;

  const target = resolveTableTarget(node, supertags);
  if (!target) {
    onSnapshot(null);
    return;
  }

  // このページ自身が明示的に表ページと指定されている場合のみ読み込み枠を先出しする
  // （default_layout のみ一致するフォルダページでのガクつきを防ぐ）
  const eager = target.mode === 'app' || target.tag.config_json?.registry_root_id === node.id;
  if (eager) onEager();

  const direct = await fetchAllChildren(node.id, initialPage, signal);
  const candidates: Doc[] = [];
  const seenCandidate = new Set<string>();
  const sectionChildren = new Map<string, string[]>();

  if (target.mode === 'app') {
    for (const section of direct.nodes) {
      if (!direct.hasChildrenIds.has(section.id)) continue;
      const firstBranch = await browse(section.id, null, signal);
      const allInSection = await fetchAllChildren(section.id, firstBranch, signal);
      if (!allInSection.nodes.length) continue;
      sectionChildren.set(section.id, allInSection.nodes.map((item) => item.id));
      for (const item of allInSection.nodes) {
        if (!seenCandidate.has(item.id)) {
          seenCandidate.add(item.id);
          candidates.push(item);
        }
      }
    }
  }
  for (const child of direct.nodes) {
    if (sectionChildren.has(child.id)) continue;
    if (!seenCandidate.has(child.id)) {
      seenCandidate.add(child.id);
      candidates.push(child);
    }
  }

  if (!candidates.length) {
    onSnapshot(null);
    return;
  }

  const matchedByIndex = new Map<number, AppRow>();
  let loadedCount = 0;
  let failedCount = 0;

  const buildSnapshot = (loadingMore: boolean): AppData | null => {
    const orderedRows = Array.from(matchedByIndex.entries())
      .sort((a, b) => a[0] - b[0])
      .map(([, row]) => row);
    if (!orderedRows.length) return null;
    const columns = collectColumns(
      target.tag,
      orderedRows,
      target.mode === 'app' ? target.appKey : undefined,
    );
    if (!columns.length) return null;
    const recordIds = new Set(orderedRows.map((row) => row.node.id));
    const hiddenSections = Array.from(sectionChildren.entries())
      .filter(([, ids]) => ids.length > 0 && ids.every((id) => recordIds.has(id)))
      .map(([sectionId]) => sectionId);
    return {
      target,
      rows: orderedRows,
      columns,
      hiddenIds: [...recordIds, ...hiddenSections],
      loadedCount,
      totalCandidates: candidates.length,
      failedCount,
      loadingMore,
    };
  };

  const uncachedIndices: number[] = [];
  for (let i = 0; i < candidates.length; i++) {
    const candidate = candidates[i]!;
    const cached = readCachedProperties(cache, candidate);
    if (cached) {
      loadedCount += 1;
      if (cached.supertags.some((item) => item.id === target.tag.id)) {
        matchedByIndex.set(i, { node: candidate, details: cached });
      }
    } else {
      uncachedIndices.push(i);
    }
  }
  if (uncachedIndices.length === 0) {
    onSnapshot(buildSnapshot(false));
    return;
  }
  if (matchedByIndex.size > 0) {
    onSnapshot(buildSnapshot(true));
  }

  let cursor = 0;
  let dirtySincePublish = 0;
  let publishedOnce = matchedByIndex.size > 0;
  let firstError: unknown;
  const worker = async () => {
    while (!signal.aborted) {
      const pos = cursor++;
      if (pos >= uncachedIndices.length) return;
      const index = uncachedIndices[pos]!;
      const candidate = candidates[index]!;
      try {
        const details = await properties(candidate.id, signal);
        if (signal.aborted) return;
        writeCachedProperties(cache, candidate, details);
        loadedCount += 1;
        if (details.supertags.some((item) => item.id === target.tag.id)) {
          matchedByIndex.set(index, { node: candidate, details });
        }
      } catch (reason) {
        if (signal.aborted) return;
        failedCount += 1;
        if (firstError === undefined) firstError = reason;
        loadedCount += 1;
      }
      dirtySincePublish += 1;
      const threshold = publishedOnce ? PROGRESSIVE_STEP : FETCH_CONCURRENCY;
      if (uncachedIndices.length > FETCH_CONCURRENCY && dirtySincePublish >= threshold) {
        dirtySincePublish = 0;
        const snap = buildSnapshot(loadedCount < candidates.length);
        if (snap) {
          publishedOnce = true;
          onSnapshot(snap);
        }
      }
    }
  };

  const workerCount = Math.min(FETCH_CONCURRENCY, uncachedIndices.length);
  await Promise.all(Array.from({ length: workerCount }, () => worker()));
  if (signal.aborted) return;
  const finalSnap = buildSnapshot(false);
  if (!finalSnap && failedCount === candidates.length && firstError !== undefined) {
    throw firstError;
  }
  onSnapshot(finalSnap);
}

export function SupertagAppPanel(props: {
  node: Doc;
  page: Branch;
  rootTags?: readonly Tag[] | undefined;
  cache?: PropertiesCache | undefined;
  online: boolean;
  open: OpenPage;
  onHidden: (ids: string[]) => void;
  onWide?: (wide: boolean) => void;
}) {
  const [state, setState] = createSignal<{
    eager: boolean;
    loading: boolean;
    error: string;
    value: AppData | null;
  }>({ eager: false, loading: false, error: '', value: null });
  const [filterText, setFilterText] = createSignal('');
  const [sort, setSort] = createSignal<SortState>(null);

  const effectInput = createMemo(() => {
    const node = props.node;
    const initialPage = props.page;
    const preloadedTags = props.rootTags;
    const cache = props.cache;
    const sig = [
      node.id,
      node.title,
      node.updated_at,
      String(node.display_props?.supertag_app ?? ''),
      initialPage.next_cursor ?? '',
      initialPage.nodes.map((item) => `${item.id}:${item.updated_at}`).join(','),
      preloadedTags?.map((item) => item.id).join(',') ?? '',
      props.online ? '1' : '0',
    ].join('|');
    return { node, initialPage, preloadedTags, cache, onHidden: props.onHidden, onWide: props.onWide, sig };
  }, { equals: (a, b) => a.sig === b.sig });

  createEffect(effectInput, ({ node, initialPage, preloadedTags, cache, onHidden, onWide }) => {
    const controller = new AbortController();
    const signal = controller.signal;

    setFilterText('');
    setSort(null);
    onWide?.(false);

    void loadTableData({
      node,
      initialPage,
      preloadedTags,
      cache,
      signal,
      onEager: () => {
        onWide?.(true);
        setState({ eager: true, loading: true, error: '', value: null });
      },
      onSnapshot: (snapshot) => {
        if (signal.aborted) return;
        if (snapshot) {
          onHidden(snapshot.hiddenIds);
          onWide?.(true);
          setState({ eager: true, loading: false, error: '', value: snapshot });
        } else {
          onHidden([]);
          onWide?.(false);
          setState({ eager: false, loading: false, error: '', value: null });
        }
      },
    }).catch((reason) => {
      if (signal.aborted) return;
      const errText = describe(reason);
      setState((prev) => ({
        ...prev,
        loading: false,
        value: prev.value ? { ...prev.value, loadingMore: false } : null,
        error: prev.eager || prev.value ? errText : '',
      }));
    });

    return () => {
      controller.abort();
      onWide?.(false);
    };
  });

  const value = () => state().value;
  const config = createMemo(() => value()?.target.tag.config_json ?? NO_CONFIG);
  const amountKey = createMemo(() => {
    const raw = config().amount_field_key;
    return typeof raw === 'string' && raw ? raw : undefined;
  });
  const chart = createMemo(() => {
    const current = value();
    if (!current) return NO_CHART;
    const category = config().category_field_key;
    return aggregateAppChart(
      current.rows,
      typeof category === 'string' ? category : undefined,
      amountKey(),
      typeof config().dashboard_aggregation === 'string' ? config().dashboard_aggregation as string : undefined,
    );
  });
  const chartMax = createMemo(() => chart().reduce((max, item) => Math.max(max, item.value), 0));
  const amountField = createMemo(() =>
    value()?.columns.find((field) => field.system_key && field.system_key === amountKey()));

  const cellText = (row: AppRow, field: Field): string => formatRowCell(row, field, amountKey());

  const filteredRows = createMemo(() => {
    const current = value();
    if (!current) return NO_ROWS;
    const q = filterText().trim().toLowerCase();
    if (!q) return current.rows;
    const groupedKey = amountKey();
    return current.rows.filter((row) => {
      if (row.node.title.toLowerCase().includes(q)) return true;
      return current.columns.some((field) => formatRowCell(row, field, groupedKey).toLowerCase().includes(q));
    });
  });

  const sortedRows = createMemo(() => {
    const current = value();
    if (!current) return NO_ROWS;
    return sortRecordRows(
      filteredRows(),
      current.columns,
      sort(),
      current.target.mode,
      amountField(),
      amountKey(),
    );
  });

  const toggleSort = (fieldId: string) => {
    setSort((prev) => {
      if (!prev || prev.fieldId !== fieldId) return { fieldId, direction: 'asc' };
      if (prev.direction === 'asc') return { fieldId, direction: 'desc' };
      return null;
    });
  };

  const sortAttr = (fieldId: string): 'ascending' | 'descending' | 'none' => {
    const active = sort();
    if (!active || active.fieldId !== fieldId) return 'none';
    return active.direction === 'asc' ? 'ascending' : 'descending';
  };

  const sortMark = (fieldId: string) => {
    const active = sort();
    if (!active || active.fieldId !== fieldId) return '';
    return active.direction === 'asc' ? ' ↑' : ' ↓';
  };

  const accent = createMemo(() => {
    const raw = config().accent_color;
    return typeof raw === 'string' && HEX_COLOR.test(raw.trim()) ? raw.trim() : 'var(--primary)';
  });

  const visible = () => state().eager || !!state().value || !!state().error;
  // 台帳（registry_root_id）のレコード名は列の値の連結なので省く。それ以外は名前を出さないと何の行か分からない
  const showTitleColumn = () => !!value() && value()!.target.tag.config_json?.registry_root_id !== props.node.id;

  return <Show when={visible()}>
    <section class={css.appPanel} aria-label="Supertagレコード表" data-testid="docs-supertag-app-panel">
      <Show when={state().loading && !value()}>
        <div class={css.panelLoading} role="status">
          <span>レコードを読み込み中…</span>
        </div>
      </Show>
      <Show when={state().error}>
        <p role="alert">{state().error}</p>
      </Show>
      <Show when={value()}>{(data) => <>
        <div class={css.panelHeader}>
          <div class={css.panelMeta}>
            <strong>{data().target.tag.name}</strong>
            <span class={css.countBadge}>
              {filterText().trim()
                ? `${sortedRows().length} / ${data().rows.length}件`
                : `${data().rows.length}件`}
            </span>
            <Show when={data().loadingMore}>
              <span class={css.progressNote} role="status">
                読み込み中 {data().loadedCount} / {data().totalCandidates}…
              </span>
            </Show>
            <Show when={!data().loadingMore && data().failedCount > 0}>
              <span class={css.progressNote} role="status">
                （一部 {data().failedCount} 件を取得できませんでした）
              </span>
            </Show>
          </div>
          <div class={css.panelControls}>
            <input
              type="search"
              class={css.filterInput}
              aria-label="表を絞り込む"
              placeholder="キーワードで絞り込み…"
              value={filterText()}
              onInput={(event) => setFilterText(event.currentTarget.value)}
            />
          </div>
        </div>
        <Show when={chart().length > 0 && amountField()}>
          <div class={css.chart} aria-label={`${amountField()!.name}の比較グラフ`}>
            <div class={css.chartLabel}>
              {amountField()!.name}{config().dashboard_aggregation === 'average' ? '（モデル別平均）' : ''}
            </div>
            <For each={chart()}>{(item) =>
              <div class={css.chartRow}>
                <span class={css.chartName} title={item.label}>{item.label}</span>
                <span class={css.barTrack}>
                  <span class={css.bar} style={{
                    width: `${chartMax() > 0 ? Math.max(1, (item.value / chartMax()) * 100) : 0}%`,
                    background: accent(),
                  }} />
                </span>
                <span class={css.chartValue}>
                  {formatGroupedNumber(item.value)}{item.count > 1 ? ` (${item.count}件)` : ''}
                </span>
              </div>
            }</For>
          </div>
        </Show>
        <div class={css.wrap}>
          <table class={[css.table, css.recordTable]}>
            <thead>
              <tr>
                <Show when={showTitleColumn()}>
                  <th scope="col" aria-sort={sortAttr('__title')}>
                    <button type="button" class={css.sortButton} onClick={() => toggleSort('__title')}>
                      <span>レコード</span>
                      <Show when={sortMark('__title')}>{(m) => <span aria-hidden="true">{m()}</span>}</Show>
                    </button>
                  </th>
                </Show>
                <For each={data().columns}>{(field) =>
                  <th
                    scope="col"
                    class={field.field_type === 'number' ? css.numCol : undefined}
                    aria-sort={sortAttr(field.id)}
                  >
                    <button type="button" class={css.sortButton} onClick={() => toggleSort(field.id)}>
                      <span>{field.name}</span>
                      <Show when={sortMark(field.id)}>{(m) => <span aria-hidden="true">{m()}</span>}</Show>
                    </button>
                  </th>
                }</For>
                <Show when={!showTitleColumn()}>
                  <th scope="col" class={css.actionCol}>詳細</th>
                </Show>
              </tr>
            </thead>
            <tbody>
              <For each={sortedRows()} keyed={(row) => row.node.id}>{(row) =>
                <tr>
                  <Show when={showTitleColumn()}>
                    <td class={css.textCell}>
                      <a href={hashFor('docs', row().node.id)}
                        onClick={(event) => follow(event, row().node.id, props.open)}>
                        {label(row().node)}
                      </a>
                    </td>
                  </Show>
                  <For each={data().columns}>{(field, colIndex) => {
                    const text = () => cellText(row(), field);
                    const raw = () => fieldValueOf(row(), field);
                    const tone = () => field.field_type === 'options' ? statusTone(text()) : undefined;
                    const isLeadLink = () => !showTitleColumn() && colIndex() === 0;
                    const cellClass = () => {
                      if (field.field_type === 'number') return css.numCell;
                      if (field.field_type === 'date') return css.dateCell;
                      if (field.field_type === 'options') return css.optCell;
                      return css.textCell;
                    };
                    return <td class={cellClass()} title={raw()?.target_node_id ? undefined : (text() || undefined)}>
                      <Show when={raw()?.target_node_id} fallback={
                        <Show when={isLeadLink() && text()} fallback={
                          <Show when={tone()} fallback={text()}>{(t) =>
                            <span class={css.statusPill} data-tone={t()}>{text()}</span>
                          }</Show>
                        }>
                          <a class={css.leadLink} href={hashFor('docs', row().node.id)}
                            onClick={(event) => follow(event, row().node.id, props.open)}>
                            {text()}
                          </a>
                        </Show>
                      }>{(targetId) =>
                        <a href={hashFor('docs', targetId())}
                          onClick={(event) => follow(event, targetId(), props.open)}>
                          参照先を開く
                        </a>
                      }</Show>
                    </td>;
                  }}</For>
                  <Show when={!showTitleColumn()}>
                    <td class={css.actionCell}>
                      <a class={css.jump} href={hashFor('docs', row().node.id)}
                        aria-label={`${label(row().node)}を開く`}
                        onClick={(event) => follow(event, row().node.id, props.open)}>
                        開く
                      </a>
                    </td>
                  </Show>
                </tr>
              }</For>
            </tbody>
          </table>
          <Show when={sortedRows().length === 0 && filterText().trim()}>
            <p class={css.emptyFilter}>絞り込み条件に一致するレコードがありません。</p>
          </Show>
        </div>
      </>}</Show>
    </section>
  </Show>;
}
