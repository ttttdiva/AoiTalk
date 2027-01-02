import { createSignal, onSettled, untrack, type Accessor, type Setter } from 'solid-js';
import { browse, describe, root } from './api';
import type { Attachment, Branch } from './model';

// All reads belong to a mounted screen. A late response, including a failed
// request after supersession, can never replace another route's results.
export function createRequest<T>() {
  const [state, setState] = createSignal<{ loading: boolean; error: string; value?: T }>({
    loading: false, error: '',
  });
  let controller: AbortController | undefined;
  function clear() {
    controller?.abort();
    setState({ loading: false, error: '' });
  }
  onSettled(() => () => controller?.abort());

  async function run(fetcher: (signal: AbortSignal) => Promise<T>, retain = false) {
    controller?.abort();
    controller = new AbortController();
    const signal = controller.signal;
    const previous = retain ? untrack(state) : {};
    setState({ ...previous, loading: true, error: '' });
    try {
      const value = await fetcher(signal);
      if (!signal.aborted) setState({ loading: false, error: '', value });
    } catch (error) {
      if (!signal.aborted) setState({ ...previous, loading: false, error: describe(error) });
    }
  }
  return { state, clear, run };
}

export interface Status {
  page?: Branch;
  loading: boolean;
  error: string;
}

type LoadIntent = 'expand' | 'refresh' | 'more' | 'prefetch';

interface InFlight {
  controller: AbortController;
  promise: Promise<void>;
  intent: LoadIntent;
}

const PREFETCH_DEBOUNCE_MS = 80;
const MAX_CONCURRENT_PREFETCH = 2;

function append(before: Branch, next: Branch): Branch {
  const ids = new Set(before.nodes.map((node) => node.id));
  return {
    ...next,
    // The library catalog is delivered only with the first root page.
    supertags: before.supertags ?? next.supertags ?? [],
    nodes: [...before.nodes, ...next.nodes.filter((node) => !ids.has(node.id))],
    has_children_ids: [...new Set([...before.has_children_ids, ...next.has_children_ids])],
  };
}

export function createTree() {
  // Per-branch fine-grained signals so expanding one node never invalidates
  // unrelated sidebar branches or outline rows.
  const entries = new Map<string, [Accessor<Status | undefined>, Setter<Status | undefined>]>();
  const latestPages = new Map<string, Branch>();
  const [loadedVersion, setLoadedVersion] = createSignal(0);

  // Tree-wide attachment cache populated directly from browse responses so
  // expanding a branch needs zero follow-up /attachments/for-nodes calls.
  const attachmentCache = new Map<string, Attachment[]>();
  const [attachmentVersion, setAttachmentVersion] = createSignal(0);

  const inFlight = new Map<string, InFlight>();
  const prefetchTimers = new Map<string, number>();
  const activePrefetches = new Set<string>();
  const [sidebar, setSidebar] = createSignal(new Set<string>());
  let disposed = false;

  function ensureEntry(id: string) {
    let pair = entries.get(id);
    if (!pair) {
      const [get, set] = createSignal<Status | undefined>(undefined);
      pair = [get, set];
      entries.set(id, pair);
    }
    return pair;
  }

  function peek(id: string): Status | undefined {
    const pair = entries.get(id);
    return pair ? untrack(pair[0]) : undefined;
  }

  function status(id: string): Status | undefined {
    return ensureEntry(id)[0]();
  }

  function record(id: string, value: Status | undefined) {
    const [, setStatus] = ensureEntry(id);
    const prevPage = latestPages.get(id);
    if (value?.page) latestPages.set(id, value.page);
    else latestPages.delete(id);
    setStatus(value);
    if (prevPage !== value?.page) setLoadedVersion((v) => v + 1);
  }

  function mergeAttachments(records: Record<string, Attachment[]> | ReadonlyMap<string, Attachment[]>) {
    let changed = false;
    const iter = records instanceof Map ? records.entries() : Object.entries(records);
    for (const [nodeId, items] of iter) {
      const prev = attachmentCache.get(nodeId);
      if (
        prev &&
        prev.length === items.length &&
        prev.every((item, i) => item.id === items[i]?.id && item.caption === items[i]?.caption && item.file_name === items[i]?.file_name)
      ) {
        continue;
      }
      attachmentCache.set(nodeId, items);
      changed = true;
    }
    if (changed) setAttachmentVersion((v) => v + 1);
  }

  function hasAttachments(id: string): boolean {
    return attachmentCache.has(id);
  }

  function allAttachments(): ReadonlyMap<string, Attachment[]> {
    return attachmentCache;
  }

  function cancelPrefetch(id: string) {
    const timer = prefetchTimers.get(id);
    if (timer !== undefined) {
      clearTimeout(timer);
      prefetchTimers.delete(id);
    }
  }

  function expandSidebar(id: string, value: boolean) {
    cancelPrefetch(id);
    setSidebar((previous) => {
      const next = new Set(previous);
      if (value) next.add(id); else next.delete(id);
      return next;
    });
    if (value) void load(id);
  }

  onSettled(() => () => {
    disposed = true;
    for (const timer of prefetchTimers.values()) clearTimeout(timer);
    prefetchTimers.clear();
    for (const req of inFlight.values()) req.controller.abort();
    inFlight.clear();
    activePrefetches.clear();
  });

  // Tree and document share a single in-flight request per parent, never a
  // whole-library pull. Concurrent callers (e.g. prefetch + click/move) share
  // the same Promise instead of returning early with an empty branch.
  function load(id: string, intent: LoadIntent = 'expand'): Promise<void> {
    if (disposed) return Promise.resolve();
    if (intent !== 'prefetch') cancelPrefetch(id);

    const existing = inFlight.get(id);
    const previous = intent === 'refresh' ? undefined : peek(id)?.page;

    if (intent === 'prefetch') {
      if (previous || existing) return existing?.promise ?? Promise.resolve();
      if (activePrefetches.size >= MAX_CONCURRENT_PREFETCH) return Promise.resolve();
    } else if (intent === 'expand') {
      if (previous) return Promise.resolve();
      if (existing) {
        // Promote an in-flight prefetch so loading UI appears immediately
        // while reusing the ongoing network request.
        if (existing.intent === 'prefetch') {
          existing.intent = 'expand';
          activePrefetches.delete(id);
          record(id, { loading: true, error: '' });
        }
        return existing.promise;
      }
    } else if (intent === 'more') {
      if (!previous?.next_cursor) return Promise.resolve();
      if (existing) return existing.promise;
    } else if (intent === 'refresh') {
      if (existing) {
        existing.controller.abort();
        inFlight.delete(id);
        activePrefetches.delete(id);
      }
    }

    const extending = intent === 'more' && previous;
    const controller = new AbortController();
    const request: InFlight = {
      controller,
      intent,
      promise: Promise.resolve(),
    };

    if (intent === 'prefetch') {
      activePrefetches.add(id);
    } else {
      record(id, { loading: true, error: '', ...(extending && { page: previous }) });
    }

    const run = (async () => {
      try {
        const next = await browse(id, extending ? previous.next_cursor : null, controller.signal);
        if (controller.signal.aborted || disposed) return;
        if (next.attachments) mergeAttachments(next.attachments);
        record(id, { loading: false, error: '', page: extending ? append(previous, next) : next });
      } catch (error) {
        if (!controller.signal.aborted && !disposed && request.intent !== 'prefetch') {
          record(id, { loading: false, error: describe(error), ...(extending && { page: previous }) });
        }
      } finally {
        if (inFlight.get(id) === request) inFlight.delete(id);
        activePrefetches.delete(id);
      }
    })();

    request.promise = run;
    inFlight.set(id, request);
    return run;
  }

  function schedulePrefetch(id: string) {
    if (!id || disposed) return;
    if (latestPages.has(id) || inFlight.has(id) || prefetchTimers.has(id)) return;
    const timer = window.setTimeout(() => {
      prefetchTimers.delete(id);
      if (!disposed && !latestPages.has(id) && !inFlight.has(id)) {
        void load(id, 'prefetch');
      }
    }, PREFETCH_DEBOUNCE_MS);
    prefetchTimers.set(id, timer);
  }

  // Merge a committed mutation into the visible window without losing expanded
  // children, the editor caret, or pages already fetched via a cursor.
  function update(id: string, change: (page: Branch) => Branch) {
    cancelPrefetch(id);
    const existing = inFlight.get(id);
    if (existing) {
      existing.controller.abort();
      inFlight.delete(id);
      activePrefetches.delete(id);
    }
    const pair = entries.get(id);
    if (!pair) return;
    const [, setStatus] = pair;
    setStatus((previous) => {
      if (!previous) return previous;
      if (!previous.page) {
        // Never leave a cancelled unpopulated request stuck in loading: true.
        return previous.loading ? { loading: false, error: previous.error } : previous;
      }
      const nextPage = change(previous.page);
      latestPages.set(id, nextPage);
      setLoadedVersion((v) => v + 1);
      return { page: nextPage, loading: false, error: '' };
    });
  }

  function invalidate(ids: string[]) {
    let attachmentChanged = false;
    for (const id of ids) {
      cancelPrefetch(id);
      const existing = inFlight.get(id);
      if (existing) {
        existing.controller.abort();
        inFlight.delete(id);
        activePrefetches.delete(id);
      }
      if (entries.has(id)) record(id, undefined);
      if (attachmentCache.delete(id)) attachmentChanged = true;
    }
    if (attachmentChanged) setAttachmentVersion((v) => v + 1);
  }

  onSettled(() => { void load(root, 'refresh'); });

  function loaded() {
    loadedVersion();
    return [...latestPages.values()];
  }

  return {
    status,
    load,
    schedulePrefetch,
    cancelPrefetch,
    invalidate,
    update,
    sidebar,
    expandSidebar,
    loaded,
    hasAttachments,
    allAttachments,
    mergeAttachments,
    attachmentVersion,
  };
}

export type Tree = ReturnType<typeof createTree>;
