"use client";

/* eslint-disable @next/next/no-img-element -- Album previews are already resized and served under the browser session. */
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, Download, Film, Images, Maximize, PanelRight, Pencil, Plus, Search, SlidersHorizontal, Upload as UploadIcon, X, ZoomIn, ZoomOut } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { createPortal } from "react-dom";
import type { components } from "@/lib/api-types.gen";
import { AppSelect } from "@/components/ui/app-select";
import { Checkbox } from "@/components/ui/checkbox";
import { withBasePath } from "@/lib/base-path";
import { PhotoImageCache } from "./photo-image-cache";

type Item = components["schemas"]["AlbumItem"];
type MediaPage = components["schemas"]["MediaPage"];
type AlbumPage = components["schemas"]["AlbumPage"];
type Upload = components["schemas"]["UploadResult"];
type UploadRow = {
  id: string;
  file: File;
  progress: number;
  status: "uploading" | "done" | "duplicate" | "error";
  error?: string;
};

function proxy(path: string) {
  return withBasePath(`/api/python-proxy${path}`);
}
async function albumFetch<T = void>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(proxy(path), {
    ...init,
    credentials: "include",
    cache: "no-store",
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(
      typeof body?.detail === "string" ? body.detail : `操作に失敗しました (${response.status})`,
    );
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}
function errorText(error: unknown) {
  return error instanceof Error ? error.message : "操作に失敗しました";
}
function queryString(values: Record<string, string | string[] | undefined>) {
  const query = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => {
    if (Array.isArray(value)) value.forEach((entry) => query.append(key, entry));
    else if (value) query.set(key, value);
  });
  return query.toString();
}

type SortOrder = "date_desc" | "date_asc" | "name_asc";

function SortSelect({ value, onChange }: { value: SortOrder; onChange: (value: SortOrder) => void }) {
  return <AppSelect aria-label="並び順" className="rounded border bg-background px-2 py-1" value={value} onChange={(event) => onChange(event.target.value as SortOrder)}>
    <option value="date_desc">新しい順</option><option value="date_asc">古い順</option><option value="name_asc">名前順</option>
  </AppSelect>;
}

function TagChips({ tags, selected, onToggle }: { tags: string[]; selected: string[]; onToggle: (tag: string) => void }) {
  if (!tags.length && !selected.length) return null;
  return <div className="flex flex-wrap gap-1" aria-label="タグで絞り込み">
    {Array.from(new Set([...selected, ...tags])).map((tag) => <button key={tag} type="button" aria-pressed={selected.includes(tag)} onClick={() => onToggle(tag)} className={`rounded-full border px-2 py-0.5 text-xs ${selected.includes(tag) ? "bg-primary text-primary-foreground" : "bg-background text-foreground"}`}>{tag}</button>)}
  </div>;
}

function toggleTag(current: string[], tag: string) {
  return current.includes(tag) ? current.filter((entry) => entry !== tag) : [...current, tag];
}

function useTagCandidates(nodeId?: string, tagId?: string, enabled = true) {
  const [tags, setTags] = useState<string[]>([]);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    let active = true;
    const controller = new AbortController();
    void albumFetch<components["schemas"]["AlbumTagSuggestions"]>(`/api/docs/album-media/tags?${queryString({ node_id: nodeId, supertag_id: tagId })}`, { signal: controller.signal })
      .then((result) => { if (active) setTags(result.tags ?? []); })
      .catch(() => { if (active) setTags([]); });
    return () => { active = false; controller.abort(); };
  }, [nodeId, tagId, revision, enabled]);
  return { tags, refresh: () => setRevision((value) => value + 1) };
}

// Pagination is an implementation detail; browsing never requires a button press.
function useAutoPage(cursor: string | null | undefined, loading: boolean, error: string, load: (cursor: string) => Promise<unknown>) {
  const sentinel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const target = sentinel.current;
    if (!target || !cursor || loading || error || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver((entries) => {
      if (!entries.some((entry) => entry.isIntersecting)) return;
      observer.disconnect();
      void load(cursor);
    }, { root: target.closest("[data-docs-history-main-scroll]"), rootMargin: "400px 0px" });
    observer.observe(target);
    return () => observer.disconnect();
  }, [cursor, loading, error, load]);
  return sentinel;
}

function usePhotoImage(cache: PhotoImageCache | undefined, url: string, kind: "thumb" | "preview", priority = 0) {
  const source = proxy(url);
  const [result, setResult] = useState<{ source: string; src?: string; failed?: boolean } | null>(null);
  useEffect(() => {
    if (!cache?.supported) return;
    let active = true;
    const request = cache.acquire(source, kind, priority);
    void request.promise.then((src) => {
      if (active) setResult({ source, src });
    }).catch(() => { if (active) setResult({ source, failed: true }); });
    return () => { active = false; request.release(); };
  }, [cache, source, kind, priority]);
  if (!cache?.supported) return { src: source, failed: false };
  const cached = cache.peek(source);
  return { src: cached, failed: !cached && result?.source === source && !!result.failed };
}

function Thumbnail({ url, onOpen, label, tile, cache, onWarm, priority = 0 }: {
  url: string; onOpen: () => void; label: string; tile?: boolean; cache?: PhotoImageCache; onWarm?: (warm: boolean) => void; priority?: number;
}) {
  const [state, setState] = useState<"loading" | "loaded" | "error">("loading");
  const [attempt, setAttempt] = useState(0);
  const image = usePhotoImage(cache, attempt ? `${url}${url.includes("?") ? "&" : "?"}retry=${attempt}` : url, "thumb", priority);
  const failed = state === "error" || image.failed;
  return <div className="relative h-full w-full bg-muted">
    <button type="button" aria-label={label} data-photo-tile={tile || undefined} onClick={onOpen}
      onPointerEnter={() => onWarm?.(true)} onPointerLeave={() => onWarm?.(false)}
      className="h-full w-full focus-visible:outline-2 focus-visible:outline-primary focus-visible:-outline-offset-2">
      {!failed && state === "loading" && <span className="absolute inset-0 flex items-center justify-center text-xs text-muted-foreground">読み込み中…</span>}
      {!failed && image.src && <img key={attempt} src={image.src} alt="" loading="lazy" decoding="async" className="h-full w-full object-cover" onLoad={() => setState("loaded")} onError={() => setState("error")} />}
    </button>
    {failed && <button type="button" aria-label="画像を再試行" className="absolute inset-0 text-xs text-muted-foreground" onClick={() => { setState("loading"); setAttempt((value) => value + 1); }}>画像を再試行</button>}
  </div>;
}

function ViewerImage({ item, cache }: { item: Item; cache: PhotoImageCache }) {
  const [attempt, setAttempt] = useState(0);
  const [painted, setPainted] = useState(false);
  const [broken, setBroken] = useState(false);
  const thumb = usePhotoImage(cache, item.thumbnail_url, "thumb", 2);
  const preview = usePhotoImage(cache, attempt ? `${item.preview_url}${item.preview_url.includes("?") ? "&" : "?"}retry=${attempt}` : item.preview_url, "preview", 2);
  const failed = preview.failed || broken;
  return <div className="relative h-full min-h-0 w-full min-w-0">
    {thumb.src && !painted && <img src={thumb.src} alt="" aria-hidden="true" draggable={false} className="absolute inset-0 h-full w-full select-none object-contain" />}
    {preview.src && !failed && <img src={preview.src} alt={item.filename} decoding="async" draggable={false} className="absolute inset-0 h-full w-full select-none object-contain" onLoad={() => setPainted(true)} onError={() => setBroken(true)} />}
    {!painted && <div className="pointer-events-none absolute inset-x-0 bottom-4 flex justify-center">
      {failed ? <button type="button" className="pointer-events-auto rounded bg-neutral-800 px-3 py-2 text-sm" onClick={() => { setBroken(false); setPainted(false); setAttempt((value) => value + 1); }}>画像を再試行</button>
        : <span role="status" className="rounded bg-black/70 px-2 py-1 text-xs text-white">高画質を読み込み中…</span>}
    </div>}
  </div>;
}

const GalleryTiles = memo(function GalleryTiles({ items, onOpen, cache }: {
  items: Item[]; onOpen: (id: string) => void; cache: PhotoImageCache;
}) {
  const grid = useRef<HTMLDivElement>(null);
  const scroll = useRef<HTMLElement | null>(null);
  const pendingFocus = useRef<string | null>(null);
  const hover = useRef<{ id: string; timer: number; release?: () => void } | null>(null);
  const [windowed, setWindowed] = useState<{ columns: number; rowHeight: number; first: number; last: number; visibleFirst: number; visibleLast: number } | null>(null);
  useLayoutEffect(() => {
    const node = grid.current;
    const root = node?.closest<HTMLElement>("[data-docs-history-main-scroll]");
    if (!node || !root || typeof ResizeObserver === "undefined") return;
    scroll.current = root;
    let frame = 0;
    const measure = () => {
      const width = node.clientWidth;
      const viewport = root.getBoundingClientRect();
      const top = node.getBoundingClientRect().top;
      if (width <= 0 || viewport.height <= 0) return;
      const columns = Math.max(1, Math.floor((width + 6) / 134));
      const rowHeight = (width + 6) / columns;
      const total = Math.ceil(items.length / columns);
      const visibleFirst = Math.max(0, Math.min(total, Math.floor((Math.max(0, viewport.top) - top) / rowHeight)));
      const visibleLast = Math.max(visibleFirst, Math.min(total, Math.ceil((Math.min(window.innerHeight, viewport.bottom) - top) / rowHeight)));
      const first = Math.max(0, visibleFirst - 2), last = Math.min(total, visibleLast + 2);
      setWindowed((old) => old && old.columns === columns && old.rowHeight === rowHeight && old.first === first && old.last === last && old.visibleFirst === visibleFirst && old.visibleLast === visibleLast ? old : { columns, rowHeight, first, last, visibleFirst, visibleLast });
    };
    const schedule = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(measure); };
    const observer = new ResizeObserver(schedule);
    observer.observe(node);
    observer.observe(root);
    window.addEventListener("scroll", schedule, { capture: true, passive: true });
    window.addEventListener("resize", schedule, { passive: true });
    measure();
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      window.removeEventListener("scroll", schedule, true);
      window.removeEventListener("resize", schedule);
      scroll.current = null;
    };
  }, [items.length]);
  useLayoutEffect(() => {
    if (!pendingFocus.current) return;
    const button = grid.current?.querySelector<HTMLButtonElement>(`[data-photo-id="${CSS.escape(pendingFocus.current)}"] button[data-photo-tile]`);
    if (button) { pendingFocus.current = null; button.focus({ preventScroll: true }); }
  }, [windowed, items]);
  useEffect(() => () => {
    const current = hover.current;
    if (current) { window.clearTimeout(current.timer); current.release?.(); hover.current = null; }
  }, []);
  const warm = (item: Item, enabled: boolean) => {
    const current = hover.current;
    if (current && (enabled || current.id === item.id)) {
      window.clearTimeout(current.timer); current.release?.(); hover.current = null;
    }
    if (!enabled || item.mime_type === "video/mp4" || !cache.supported) return;
    const job = { id: item.id, timer: 0, release: undefined as (() => void) | undefined };
    job.timer = window.setTimeout(() => {
      const request = cache.acquire(proxy(item.preview_url), "preview", 1);
      job.release = request.release;
    }, 110);
    hover.current = job;
  };
  const tile = (item: Item, index: number) => (
    <div key={item.id} data-photo-id={item.id} data-photo-index={index} className="relative aspect-square min-h-0 min-w-0 overflow-hidden bg-muted">
      <Thumbnail url={item.thumbnail_url} label={`${item.filename}を開く`} onOpen={() => onOpen(item.id)} tile cache={cache} priority={!windowed || (Math.floor(index / windowed.columns) >= windowed.visibleFirst && Math.floor(index / windowed.columns) < windowed.visibleLast) ? 1 : 0} onWarm={(enabled) => warm(item, enabled)} />
      {item.favorite && <span className="pointer-events-none absolute right-1 top-1 rounded bg-black/60 px-1 text-white">★</span>}
      {item.mime_type === "video/mp4" && <span className="pointer-events-none absolute bottom-1 right-1 rounded bg-black/60 p-1 text-white"><Film className="size-4" /></span>}
    </div>
  );
  return <div ref={grid} className={windowed ? "relative" : "grid grid-cols-[repeat(auto-fill,minmax(min(100%,128px),1fr))] gap-1.5"}
    style={windowed ? { height: Math.max(0, Math.ceil(items.length / windowed.columns) * windowed.rowHeight - 6) } : undefined}
    onKeyDown={(event) => {
      if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
      const target = (event.target as HTMLElement).closest<HTMLElement>("[data-photo-index]");
      if (!target) return;
      const columns = windowed?.columns ?? (getComputedStyle(event.currentTarget).gridTemplateColumns.split(" ").filter(Boolean).length || 1);
      const offset = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : event.key === "ArrowUp" ? -columns : columns;
      const index = Number(target.dataset.photoIndex) + offset;
      const item = items[index];
      event.preventDefault(); event.stopPropagation();
      if (!item) return;
      const next = event.currentTarget.querySelector<HTMLButtonElement>(`[data-photo-index="${index}"] button[data-photo-tile]`);
      if (next) { next.focus(); return; }
      if (windowed && scroll.current) {
        pendingFocus.current = item.id;
        const root = scroll.current;
        root.scrollTop += event.currentTarget.getBoundingClientRect().top - root.getBoundingClientRect().top + Math.floor(index / columns) * windowed.rowHeight;
      }
    }}>
    {windowed ? Array.from({ length: windowed.last - windowed.first }, (_, offset) => {
      const row = windowed.first + offset;
      const from = row * windowed.columns;
      return <div key={row} className="absolute inset-x-0 grid gap-1.5" style={{ top: row * windowed.rowHeight, height: windowed.rowHeight - 6, gridTemplateColumns: `repeat(${windowed.columns},minmax(0,1fr))` }}>
        {items.slice(from, from + windowed.columns).map((item, index) => tile(item, from + index))}
      </div>;
    }) : items.map(tile)}
  </div>;
});

function useDebouncedValue<T>(value: T, delay = 180): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}

const viewerButtonClass = "inline-flex size-9 shrink-0 items-center justify-center rounded-md text-white hover:bg-white/15 focus-visible:outline-2 focus-visible:outline-white disabled:opacity-35 disabled:pointer-events-none [&>svg]:size-5";
const emptyItems: Item[] = [];

export function AlbumList({
  onOpenNode,
  onCreate,
  readOnly,
  tagId,
  excludeId,
}: {
  onOpenNode: (id: string) => void;
  onCreate: (title: string) => Promise<unknown>;
  readOnly: boolean;
  tagId?: string;
  excludeId?: string;
}) {
  const [items, setItems] = useState<AlbumPage["items"]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const searchQuery = useDebouncedValue(q);
  const [sort, setSort] = useState<SortOrder>("date_desc");
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const candidates = useTagCandidates(undefined, tagId);
  const [showFilters, setShowFilters] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const requestRef = useRef(0);
  const load = useCallback(
    async (next?: string) => {
      const request = ++requestRef.current;
      setLoading(true);
      setError("");
      if (!next) setCursor(null);
      try {
        const page = await albumFetch<AlbumPage>(`/api/docs/albums?${queryString({ q: searchQuery, sort, supertag_id: tagId, tags: selectedTags, cursor: next })}`);
        if (request !== requestRef.current) return;
        setItems((old) => (next ? [...old, ...page.items] : page.items));
        setCursor(page.next_cursor ?? null);
      } catch (e) {
        if (request === requestRef.current) setError(errorText(e));
      } finally {
        if (request === requestRef.current) setLoading(false);
      }
    },
    [searchQuery, sort, selectedTags, tagId],
  );
  useEffect(() => {
    let active = true;
    queueMicrotask(() => { if (active) void load(); });
    return () => {
      active = false;
      requestRef.current += 1;
    };
  }, [load]);
  const sentinel = useAutoPage(cursor, loading, error, load);
  const visibleItems = items.filter((album) => album.node_id !== excludeId);
  return (
    <div className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-32 flex-1 sm:max-w-72">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input aria-label="アルバムを検索" placeholder="アルバムを検索" className="h-8 pl-8" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <SortSelect value={sort} onChange={setSort} />
        <Button size="sm" variant="outline" aria-expanded={showFilters} onClick={() => setShowFilters((value) => !value)}><SlidersHorizontal className="size-4" /> フィルター{selectedTags.length ? " (" + selectedTags.length + ")" : ""}</Button>
        {!readOnly && <Button size="sm" className="ml-auto" onClick={() => setCreating(true)}><Plus className="size-4" /> アルバムを作成</Button>}
      </div>
      {showFilters && <div className="rounded-md border p-3"><TagChips tags={candidates.tags} selected={selectedTags} onToggle={(tag) => setSelectedTags((old) => toggleTag(old, tag))} /></div>}
      {creating && !readOnly && <form className="flex flex-wrap items-center gap-2 rounded-md border p-3" onSubmit={(event) => {
        event.preventDefault();
        if (!newTitle.trim() || saving) return;
        setSaving(true);
        void onCreate(newTitle.trim()).then(() => { setCreating(false); setNewTitle(""); }).catch((e) => setError(errorText(e))).finally(() => setSaving(false));
      }}>
        <Input autoFocus aria-label="アルバム名" placeholder="アルバム名" className="h-8 min-w-32 flex-1" value={newTitle} onChange={(event) => setNewTitle(event.target.value)} />
        <Button size="sm" type="submit" disabled={saving || !newTitle.trim()}>作成</Button>
        <Button size="sm" type="button" variant="ghost" onClick={() => setCreating(false)}>キャンセル</Button>
      </form>}
      {error && <div role="alert" className="flex items-center gap-2 text-sm text-destructive">{error}<Button size="sm" variant="outline" onClick={() => void load(cursor ?? undefined)}>再試行</Button></div>}
      {!loading && !visibleItems.length && !cursor && <p className="py-8 text-center text-sm text-muted-foreground">アルバムはありません</p>}
      <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,164px),1fr))] gap-3">
        {visibleItems.map((album) => (
          <div key={album.node_id} className="overflow-hidden rounded border text-left">
            <div className="aspect-square bg-muted">
              {album.cover ? <Thumbnail url={album.cover.thumbnail_url} label={`${album.title}を開く`} onOpen={() => onOpenNode(album.node_id)} /> : <button type="button" aria-label={album.title + "を開く"} onClick={() => onOpenNode(album.node_id)} className="grid h-full w-full place-items-center text-muted-foreground"><Images className="size-8" /></button>}
            </div>
            <div className="p-2">
              <button className="block w-full truncate text-left font-medium hover:underline" onClick={() => onOpenNode(album.node_id)}>{album.title}</button>
              <div className="text-xs text-muted-foreground">{album.captured_at?.slice(0, 10) ?? "日付なし"} · {album.count}枚</div>
              {!!album.tags?.length && <div className="mt-1 flex flex-wrap gap-1">{album.tags.map((tag) => <button key={tag} type="button" aria-label={`${tag}で絞り込む`} aria-pressed={selectedTags.includes(tag)} className={`rounded-full border px-2 py-0.5 text-xs ${selectedTags.includes(tag) ? "bg-primary text-primary-foreground" : "bg-background text-foreground"}`} onClick={() => setSelectedTags((old) => toggleTag(old, tag))}>{tag}</button>)}</div>}
            </div>
          </div>
        ))}
      </div>
      {loading && <p role="status" className="py-2 text-center text-sm text-muted-foreground">読み込み中…</p>}
      {cursor && <div ref={sentinel} className="h-px" aria-hidden="true" />}
    </div>
  );
}

export function AlbumGallery({
  nodeId,
  tagId,
  readOnly = false,
  uploadNodeId,
}: {
  nodeId?: string;
  tagId?: string;
  readOnly?: boolean;
  uploadNodeId?: string;
}) {
  const [page, setPage] = useState<MediaPage | null>(null);
  // Reset the authenticated in-memory cache when its album/tag scope changes.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const imageCache = useMemo(() => new PhotoImageCache(), [nodeId, tagId]);
  useEffect(() => () => imageCache.clear(), [imageCache]);
  const [filters, setFilters] = useState({
    q: "",
    tag: "",
    date_from: "",
    date_to: "",
    place: "",
    favorites: false,
  });
  const [sort, setSort] = useState<SortOrder>("date_desc");
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const queryFilters = useDebouncedValue(filters);
  const [tagsRequested, setTagsRequested] = useState(false);
  const candidates = useTagCandidates(nodeId, tagId, tagsRequested);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [uploads, setUploads] = useState<UploadRow[]>([]);
  const [showFilters, setShowFilters] = useState(false);
  const [dragging, setDragging] = useState(false);
  const dragDepth = useRef(0);
  const fileInput = useRef<HTMLInputElement>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [zoom, setZoom] = useState(1);
  const [showDetails, setShowDetails] = useState(false);
  const [detailsVisitedId, setDetailsVisitedId] = useState<string | null>(null);
  const viewerRoot = useRef<HTMLDivElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const fullscreen = useRef({ wanted: false, owns: false, pending: false, generation: 0 });
  const pagingInViewer = useRef(false);
  const dragPan = useRef<{ pointerId: number; x: number; y: number; left: number; top: number } | null>(null);
  const openViewer = useCallback((id: string) => {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const state = fullscreen.current;
    state.wanted = true;
    const generation = ++state.generation;
    setSelectedId(id);
    setZoom(1);
    setShowDetails(false);
    setDetailsVisitedId(null);
    if (!document.fullscreenElement && document.documentElement.requestFullscreen) {
      state.pending = true;
      void document.documentElement.requestFullscreen({ navigationUI: "hide" }).then(() => {
        if (state.generation !== generation) {
          if (!state.wanted && document.fullscreenElement === document.documentElement)
            void document.exitFullscreen?.().catch(() => {});
          return;
        }
        state.pending = false;
        state.owns = document.fullscreenElement === document.documentElement;
        if (!state.wanted && state.owns) {
          state.owns = false;
          void document.exitFullscreen?.().catch(() => {});
        }
      }).catch(() => {
        if (state.generation === generation) state.pending = false;
      });
    }
  }, []);
  const closeViewer = useCallback(() => {
    const state = fullscreen.current;
    state.wanted = false;
    state.generation += 1;
    state.pending = false;
    setSelectedId(null);
    if (state.owns && document.fullscreenElement === document.documentElement)
      void document.exitFullscreen?.().catch(() => {});
    state.owns = false;
  }, []);
  const viewerOpen = selectedId !== null;
  useEffect(() => {
    if (!viewerOpen) return;
    viewerRoot.current?.focus({ preventScroll: true });
    const state = fullscreen.current;
    const previousFocus = opener.current;
    const onFullscreenChange = () => {
      if (state.pending && document.fullscreenElement === document.documentElement) {
        state.owns = true;
        state.pending = false;
      } else if (state.owns && !document.fullscreenElement) {
        state.owns = false;
        closeViewer();
      }
    };
    document.addEventListener("fullscreenchange", onFullscreenChange);
    return () => {
      document.removeEventListener("fullscreenchange", onFullscreenChange);
      state.wanted = false;
      if (state.owns && document.fullscreenElement === document.documentElement)
        void document.exitFullscreen?.().catch(() => {});
      state.owns = false;
      if (previousFocus?.isConnected) previousFocus.focus({ preventScroll: true });
    };
  }, [viewerOpen, closeViewer]);
  useLayoutEffect(() => {
    const node = stage.current;
    if (node) {
      node.scrollLeft = (node.scrollWidth - node.clientWidth) / 2;
      node.scrollTop = (node.scrollHeight - node.clientHeight) / 2;
    }
  }, [zoom, selectedId, showDetails]);
  const touchStart = useRef<number | null>(null);
  const pinchStart = useRef<{ distance: number; zoom: number } | null>(null);
  const uploadsRef = useRef(new Set<XMLHttpRequest>());
  const uploadSequence = useRef(0);
  useEffect(() => {
    const pending = uploadsRef.current;
    return () => {
      pending.forEach((xhr) => xhr.abort());
      pending.clear();
    };
  }, []);
  const requestRef = useRef(0);
  const pendingRequest = useRef<AbortController | null>(null);
  const nextPageRequest = useRef<{ cursor: string; promise: Promise<MediaPage | null> } | null>(null);
  const path = nodeId
    ? `/api/docs/nodes/${encodeURIComponent(nodeId)}/album-media`
    : "/api/docs/album-media";
  const load = useCallback(
    async (cursor?: string) => {
      const request = ++requestRef.current;
      pendingRequest.current?.abort();
      const controller = new AbortController();
      pendingRequest.current = controller;
      setLoading(true);
      setError("");
      if (!cursor) {
        nextPageRequest.current = null;
        setPage((old) => old ? { ...old, next_cursor: null } : old);
      }
      try {
        const data = await albumFetch<MediaPage>(
          `${path}?${queryString({ supertag_id: tagId, q: queryFilters.q, tag: queryFilters.tag, tags: selectedTags, sort, date_from: queryFilters.date_from, date_to: queryFilters.date_to, place: queryFilters.place, favorites: queryFilters.favorites ? "true" : undefined, cursor })}`,
          { signal: controller.signal },
        );
        if (request !== requestRef.current) return null;
        setPage((old) => (cursor && old ? { ...data, items: [...old.items, ...data.items] } : data));
        return data;
      } catch (e) {
        if (request === requestRef.current) setError(errorText(e));
        return null;
      } finally {
        if (request === requestRef.current) setLoading(false);
      }
    },
    [path, tagId, queryFilters, sort, selectedTags],
  );
  const loadMore = useCallback((cursor: string) => {
    const existing = nextPageRequest.current;
    if (existing?.cursor === cursor) return existing.promise;
    const promise = load(cursor).finally(() => {
      if (nextPageRequest.current?.promise === promise) nextPageRequest.current = null;
    });
    nextPageRequest.current = { cursor, promise };
    return promise;
  }, [load]);
  const latestLoad = useRef(load);
  useEffect(() => {
    latestLoad.current = load;
  }, [load]);
  useEffect(() => {
    let active = true;
    queueMicrotask(() => { if (active) void load(); });
    return () => {
      active = false;
      requestRef.current += 1;
      pendingRequest.current?.abort();
    };
  }, [load]);
  const items = page?.items ?? emptyItems;
  const selectedIndex = items.findIndex((item) => item.id === selectedId);
  const selected = items[selectedIndex] ?? null;
  useEffect(() => {
    if (!selectedId || selected || loading) return;
    let active = true;
    queueMicrotask(() => { if (active) closeViewer(); });
    return () => { active = false; };
  }, [selectedId, selected, loading, closeViewer]);
  useEffect(() => {
    const node = stage.current;
    if (!node || !selected || selected.mime_type === "video/mp4") return;
    const wheel = (event: WheelEvent) => {
      if (!event.deltaY) return;
      event.preventDefault();
      setZoom((value) => Math.max(1, Math.min(4, value + (event.deltaY < 0 ? 0.25 : -0.25))));
    };
    node.addEventListener("wheel", wheel, { passive: false });
    return () => node.removeEventListener("wheel", wheel);
  }, [selected]);
  useEffect(() => {
    if (selectedIndex < 0 || !imageCache.supported) return;
    const requests = [-1, 1, -2, 2].flatMap((offset) => {
      const item = items[selectedIndex + offset];
      if (!item || item.mime_type === "video/mp4") return [];
      return [imageCache.acquire(proxy(item.preview_url), "preview", Math.abs(offset) === 1 ? 1 : 0)];
    });
    return () => requests.forEach((request) => request.release());
  }, [selectedIndex, items, imageCache]);
  const uploadTarget = nodeId ?? uploadNodeId;
  const editable = !readOnly && !!uploadTarget && (nodeId ? !!page?.can_edit : true);
  const sentinel = useAutoPage(selectedId ? null : page?.next_cursor, loading, error, loadMore);
  useEffect(() => {
    if (selectedIndex < 0 || items.length - selectedIndex > 4 || !page?.next_cursor || loading || error) return;
    // Prepare the next page before the viewer hits the last loaded photo.
    void loadMore(page.next_cursor);
  }, [selectedIndex, items.length, page?.next_cursor, loading, error, loadMore]);
  const activeFilters = selectedTags.length + Number(!!filters.tag) + Number(!!filters.place) + Number(!!filters.date_from || !!filters.date_to) + Number(filters.favorites);
  const change = async (item: Item, patch: Record<string, unknown>) => {
    try {
      const updated = await albumFetch<Item>(`/api/docs/album-media/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      });
      setPage((old) =>
        old
          ? { ...old, items: old.items.map((entry) => (entry.id === item.id ? updated : entry)) }
          : old,
      );
      if (patch.tags) {
        candidates.refresh();
        if (filters.tag || filters.q || selectedTags.length) void load();
      }
      else if (filters.favorites && patch.favorite === false) void load();
    } catch (e) {
      setError(errorText(e));
    }
  };
  const send = (row: UploadRow) => {
    if (!uploadTarget || !editable) return;
    if (
      row.file.size > 20 * 1024 * 1024 ||
      (row.file.type && !row.file.type.startsWith("image/") && row.file.type !== "video/mp4")
    ) {
      setUploads((old) =>
        old.map((entry) =>
          entry.id === row.id
            ? {
                ...entry,
                status: "error",
                error:
                  row.file.size > 20 * 1024 * 1024
                    ? "20 MiB以下のファイルを選んでください"
                    : "画像またはMP4動画を選んでください",
              }
            : entry,
        ),
      );
      return;
    }
    setUploads((old) =>
      old.map((entry) =>
        entry.id === row.id ? { ...entry, progress: 0, status: "uploading", error: undefined } : entry,
      ),
    );
    const xhr = new XMLHttpRequest();
    uploadsRef.current.add(xhr);
    xhr.open("POST", proxy(`/api/docs/nodes/${encodeURIComponent(uploadTarget)}/album-media`));
    xhr.withCredentials = true;
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable)
        setUploads((old) =>
          old.map((entry) =>
            entry.id === row.id
              ? { ...entry, progress: Math.round((event.loaded / event.total) * 100) }
              : entry,
          ),
        );
    };
    xhr.onload = () => {
      uploadsRef.current.delete(xhr);
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          const result = JSON.parse(xhr.responseText) as Upload;
          setUploads((old) =>
            old.map((entry) =>
              entry.id === row.id
                ? { ...entry, progress: 100, status: result.duplicate ? "duplicate" : "done" }
                : entry,
            ),
          );
          void latestLoad.current();
          return;
        } catch {
          /* report invalid response */
        }
      }
      let detail = "";
      try {
        const body = JSON.parse(xhr.responseText) as { detail?: unknown };
        if (typeof body.detail === "string") detail = body.detail;
      } catch {
        /* response may not be JSON */
      }
      const message =
        xhr.status === 413
          ? "20 MiB以下のファイルを選んでください"
          : xhr.status === 422
            ? "対応していないファイルか、読み取れませんでした"
            : `アップロード失敗 (${xhr.status})${detail ? `: ${detail}` : ""}`;
      setUploads((old) =>
        old.map((entry) =>
          entry.id === row.id ? { ...entry, status: "error", error: message } : entry,
        ),
      );
    };
    xhr.onerror = () => {
      uploadsRef.current.delete(xhr);
      setUploads((old) =>
        old.map((entry) =>
          entry.id === row.id ? { ...entry, status: "error", error: "通信エラー" } : entry,
        ),
      );
    };
    const form = new FormData();
    form.append("file", row.file);
    xhr.send(form);
  };
  const openRelative = (offset: number) => {
    const item = items[selectedIndex + offset];
    if (item) {
      dragPan.current = null;
      setSelectedId(item.id);
      setZoom(1);
      return;
    }
    if (offset > 0 && page?.next_cursor && (!loading || nextPageRequest.current?.cursor === page.next_cursor) && !pagingInViewer.current) {
      const from = selectedId;
      pagingInViewer.current = true;
      void loadMore(page.next_cursor).then((next) => {
        if (next?.items[0] && fullscreen.current.wanted) {
          setSelectedId((current) => current === from ? next.items[0].id : current);
          setZoom(1);
        }
      }).finally(() => { pagingInViewer.current = false; });
    }
  };
  const enqueue = (files: FileList | File[]) => {
    if (!editable) return;
    const rows: UploadRow[] = Array.from(files).map((file) => ({ id: String(++uploadSequence.current), file, progress: 0, status: "uploading" }));
    setUploads((old) => [...old, ...rows]);
    rows.forEach(send);
  };
  return (
    <section
      className="relative min-h-[65vh] min-w-0 space-y-3 pb-4"
      aria-label={nodeId ? "アルバムの写真" : "すべての写真"}
      onDragEnter={(event) => { if (editable && Array.from(event.dataTransfer.types).includes("Files")) { event.preventDefault(); dragDepth.current += 1; setDragging(true); } }}
      onDragOver={(event) => { if (editable && Array.from(event.dataTransfer.types).includes("Files")) { event.preventDefault(); event.dataTransfer.dropEffect = "copy"; } }}
      onDragLeave={() => { dragDepth.current = Math.max(0, dragDepth.current - 1); if (!dragDepth.current) setDragging(false); }}
      onDrop={(event) => { if (!editable || !event.dataTransfer.files.length) return; event.preventDefault(); dragDepth.current = 0; setDragging(false); enqueue(event.dataTransfer.files); }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-32 flex-1 sm:max-w-72">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input aria-label="写真を検索" placeholder="写真を検索" className="h-8 pl-8" value={filters.q} onChange={(e) => setFilters((old) => ({ ...old, q: e.target.value }))} />
        </div>
        <SortSelect value={sort} onChange={setSort} />
        <Button size="sm" variant="outline" aria-expanded={showFilters} onClick={() => { setTagsRequested(true); setShowFilters((value) => !value); }}><SlidersHorizontal className="size-4" /> フィルター{activeFilters ? " (" + activeFilters + ")" : ""}</Button>
        {editable && <div className="ml-auto flex items-center gap-2">
          <span className="hidden text-xs text-muted-foreground xl:inline">ファイルをドロップ</span>
          <Button size="sm" onClick={() => fileInput.current?.click()}><UploadIcon className="size-4" /> アップロード</Button>
          <input ref={fileInput} aria-label="写真・動画をアップロード" type="file" accept="image/*,video/mp4,.mp4" multiple className="sr-only" tabIndex={-1} onChange={(event) => { if (event.target.files) enqueue(event.target.files); event.target.value = ""; }} />
        </div>}
      </div>
      {showFilters && <div className="space-y-3 rounded-md border p-3">
        <div className="flex flex-wrap items-end gap-2">
          {([["tag", "タグ", "text"], ["date_from", "開始日", "date"], ["date_to", "終了日", "date"], ["place", "場所", "text"]] as const).map(([key, label, type]) => (
            <label key={key} className="grid gap-1 text-xs text-muted-foreground">{label}<Input type={type} aria-label={label} placeholder={label} className="h-8 w-36" value={filters[key]} onChange={(e) => setFilters((old) => ({ ...old, [key]: e.target.value }))} /></label>
          ))}
          <label className="flex h-8 items-center gap-2 text-sm"><Checkbox checked={filters.favorites} onCheckedChange={(checked) => setFilters((old) => ({ ...old, favorites: checked === true }))} /> お気に入り</label>
          {activeFilters > 0 && <Button size="sm" variant="ghost" onClick={() => { setFilters((old) => ({ ...old, tag: "", place: "", date_from: "", date_to: "", favorites: false })); setSelectedTags([]); }}>解除</Button>}
        </div>
        <TagChips tags={candidates.tags} selected={selectedTags} onToggle={(tag) => setSelectedTags((old) => toggleTag(old, tag))} />
      </div>}
      {dragging && <div className="pointer-events-none absolute inset-0 z-10 rounded-md border-2 border-dashed border-primary bg-primary/10" aria-hidden="true"><div className="sticky top-4 mx-auto mt-4 w-fit rounded-md bg-background px-4 py-2 text-sm font-medium shadow-sm">ここにドロップしてアップロード</div></div>}
      {uploads.map((row) => (
        <div key={row.id} className="text-sm">
          {row.file.name}:{" "}
          {row.status === "uploading"
            ? `${row.progress}%`
            : row.status === "duplicate"
              ? "重複（追加済み）"
              : row.status === "done"
                ? "完了"
                : row.error}{" "}
          {row.status === "error" && (
            <button className="underline" onClick={() => send(row)}>
              再試行
            </button>
          )}
        </div>
      ))}
      {error && <div role="alert" className="flex items-center gap-2 text-sm text-destructive">{error}<Button size="sm" variant="outline" onClick={() => void load(page?.next_cursor ?? undefined)}>再試行</Button></div>}
      {!loading && !items.length && <div className="grid min-h-40 place-content-center justify-items-center gap-2 rounded-md border border-dashed text-sm text-muted-foreground"><Images className="size-8" />写真はありません{editable && <span className="text-xs">写真や動画をここにドロップ</span>}</div>}
      <GalleryTiles items={items} onOpen={openViewer} cache={imageCache} />
      {loading && <p role="status" className="py-2 text-center text-sm text-muted-foreground">読み込み中…</p>}
      {page?.next_cursor && <div ref={sentinel} className="h-px" aria-hidden="true" />}
      {selected && createPortal(
        <div
          ref={viewerRoot}
          role="dialog"
          aria-modal="true"
          aria-label="写真ビューア"
          tabIndex={-1}
          className="fixed inset-0 z-[120] flex overflow-hidden bg-black text-white outline-none"
          onKeyDownCapture={(event) => {
            if (event.key === "Escape") {
              event.preventDefault();
              event.stopPropagation();
              closeViewer();
              return;
            }
            if (event.key === "Tab") {
              const focusable = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(
                "button:not(:disabled),a[href],input:not(:disabled),textarea:not(:disabled),select:not(:disabled),video[controls]",
              )).filter((element) => !element.closest("[hidden]") && element.getClientRects().length > 0);
              const first = focusable[0], last = focusable.at(-1);
              if (first && last && (event.shiftKey ? document.activeElement === first || document.activeElement === event.currentTarget : document.activeElement === last)) {
                event.preventDefault();
                (event.shiftKey ? last : first).focus();
              }
              return;
            }
            if (event.nativeEvent.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
            const target = event.target instanceof Element ? event.target : null;
            if (target?.closest("input,textarea,select,video,[contenteditable]:not([contenteditable=false])")) return;
            if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
              event.preventDefault();
              event.stopPropagation();
              openRelative(event.key === "ArrowLeft" ? -1 : 1);
            }
          }}
        >
          <div className="relative min-w-0 flex-1">
            <div className="pointer-events-none absolute inset-x-0 top-0 z-10 flex items-start justify-between gap-2 p-2">
              <div className="pointer-events-auto min-w-0 rounded-md bg-black/75 px-3 py-2 text-xs shadow-sm">
                <p className="max-w-[40vw] truncate font-medium" title={selected.filename}>{selected.filename}</p>
                <p className="mt-0.5 tabular-nums text-neutral-300" aria-live="polite">{selectedIndex + 1} / {items.length}{page?.next_cursor ? "+" : ""}{loading ? " · 読み込み中…" : ""}</p>
              </div>
              <div role="toolbar" aria-label="写真の操作" className="pointer-events-auto flex shrink-0 items-center gap-0.5 rounded-md bg-black/75 p-1 shadow-sm">
                {selected.mime_type !== "video/mp4" && <>
                  <button type="button" className={viewerButtonClass} aria-label="縮小" title="縮小" disabled={zoom <= 1} onClick={() => setZoom((n) => Math.max(1, n - 0.5))}><ZoomOut /></button>
                  <span className="min-w-10 text-center text-xs tabular-nums text-neutral-200">{Math.round(zoom * 100)}%</span>
                  <button type="button" className={viewerButtonClass} aria-label="拡大" title="拡大" disabled={zoom >= 4} onClick={() => setZoom((n) => Math.min(4, n + 0.5))}><ZoomIn /></button>
                  <button type="button" className={viewerButtonClass} aria-label="画面に合わせる" title="画面に合わせる" onClick={() => setZoom(1)}><Maximize /></button>
                </>}
                <a className={viewerButtonClass} aria-label="ダウンロード" title="ダウンロード" href={proxy(selected.original_url)} download={selected.filename}><Download /></a>
                <button type="button" className={viewerButtonClass + (showDetails ? " bg-white/20" : "")} aria-label="詳細サイドバー" title="詳細サイドバー" aria-expanded={showDetails} aria-controls="photo-viewer-details" onClick={() => { if (!readOnly && selected.can_edit) setTagsRequested(true); setDetailsVisitedId(selected.id); setShowDetails((value) => !value); }}><PanelRight /></button>
                <button type="button" className={viewerButtonClass} aria-label="閉じる" title="閉じる (Esc)" onClick={closeViewer}><X /></button>
              </div>
            </div>
            <div
              ref={stage}
              className={`absolute inset-0 overflow-auto ${zoom > 1 && selected.mime_type !== "video/mp4" ? "cursor-grab active:cursor-grabbing" : ""}`}
              onPointerDown={(event) => {
                if (event.pointerType === "touch" || event.button !== 0 || zoom <= 1 || selected.mime_type === "video/mp4") return;
                const node = event.currentTarget;
                dragPan.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, left: node.scrollLeft, top: node.scrollTop };
                node.setPointerCapture(event.pointerId);
              }}
              onPointerMove={(event) => {
                const pan = dragPan.current;
                if (!pan || pan.pointerId !== event.pointerId) return;
                event.currentTarget.scrollLeft = pan.left - (event.clientX - pan.x);
                event.currentTarget.scrollTop = pan.top - (event.clientY - pan.y);
              }}
              onPointerUp={() => { dragPan.current = null; }}
              onPointerCancel={() => { dragPan.current = null; }}
              onLostPointerCapture={() => { dragPan.current = null; }}
              style={{ touchAction: selected.mime_type === "video/mp4" ? "auto" : "none" }}
              onTouchStart={(e) => {
                if (selected.mime_type === "video/mp4") return;
                touchStart.current = e.touches[0]?.clientX ?? null;
                if (e.touches.length === 2) {
                  touchStart.current = null;
                  pinchStart.current = {
                    distance: Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY),
                    zoom,
                  };
                }
              }}
              onTouchMove={(e) => {
                if (selected.mime_type === "video/mp4") return;
                if (e.touches.length === 2 && pinchStart.current?.distance) {
                  const distance = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
                  setZoom(Math.max(1, Math.min(4, (pinchStart.current.zoom * distance) / pinchStart.current.distance)));
                }
              }}
              onTouchEnd={(e) => {
                if (touchStart.current !== null && zoom === 1) {
                  const delta = e.changedTouches[0].clientX - touchStart.current;
                  if (Math.abs(delta) > 50) openRelative(delta < 0 ? 1 : -1);
                }
                touchStart.current = null;
                pinchStart.current = null;
              }}
              onTouchCancel={() => { touchStart.current = null; pinchStart.current = null; }}
            >
              {selected.mime_type === "video/mp4" ? (
                <div className="grid h-full w-full place-items-center">
                  <video key={selected.id} src={proxy(selected.preview_url)} controls playsInline preload="metadata" aria-label={selected.filename} className="max-h-full max-w-full" />
                </div>
              ) : (
                <div className="grid grid-cols-[minmax(0,1fr)] grid-rows-[minmax(0,1fr)] place-items-center" style={{ width: `${zoom * 100}%`, height: `${zoom * 100}%` }}>
                  <ViewerImage key={selected.id} item={selected} cache={imageCache} />
                </div>
              )}
            </div>
            {error && !showDetails && <p role="alert" className="absolute bottom-3 left-3 right-3 rounded-md bg-destructive/90 p-2 text-sm text-white">{error}</p>}
          </div>
          <aside id="photo-viewer-details" hidden={!showDetails} aria-label="写真の詳細" className={`w-[min(22rem,45vw)] shrink-0 flex-col overflow-hidden border-l border-neutral-700 bg-neutral-900 text-sm ${showDetails ? "flex" : "hidden"}`}>
            <div className="flex shrink-0 items-center justify-between border-b border-neutral-700 px-4 py-2">
              <h2 className="font-medium">写真の詳細</h2>
              <button type="button" className={viewerButtonClass} aria-label="詳細を隠す" title="詳細を隠す" onClick={() => { setDetailsVisitedId(selected.id); setShowDetails(false); viewerRoot.current?.focus({ preventScroll: true }); }}><PanelRight /></button>
            </div>
            {(showDetails || detailsVisitedId === selected.id) && <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
            {error && <p role="alert">{error}</p>}
            <p>
              {selected.captured_at || "撮影日時なし"}
              {selected.place ? ` · ${selected.place}` : ""}
              {selected.latitude != null && selected.longitude != null
                ? ` · ${selected.latitude}, ${selected.longitude}`
                : ""}
            </p>
            {selected.mime_type === "video/mp4" && <p>管理動画サイズ: {selected.size_bytes.toLocaleString()} バイト</p>}
            {selected.album_title && <p>{selected.album_title}</p>}
            <PhotoEditor
              key={selected.id}
              item={selected}
              candidates={candidates.tags}
              editable={!readOnly && !!selected.can_edit}
              onSave={(patch) => void change(selected, patch)}
            />
            {!readOnly && selected.can_edit && (
              <div className="flex flex-wrap gap-4">
                <button onClick={() => void change(selected, { favorite: !selected.favorite })}>
                  {selected.favorite ? "★ お気に入り解除" : "☆ お気に入り"}
                </button>
                {nodeId && (
                  <button
                    onClick={() =>
                      void albumFetch(`/api/docs/nodes/${nodeId}/album-cover`, {
                        method: "PUT",
                        body: JSON.stringify({
                          item_id: page?.cover_id === selected.id ? null : selected.id,
                        }),
                      })
                        .then(() =>
                          setPage((old) =>
                            old
                              ? { ...old, cover_id: old.cover_id === selected.id ? null : selected.id }
                              : old,
                          ),
                        )
                        .catch((e) => setError(errorText(e)))
                    }
                  >
                    {page?.cover_id === selected.id ? "カバーを解除" : "カバーに設定"}
                  </button>
                )}
                <button
                  onClick={() => {
                    if (window.confirm("この写真を削除しますか？"))
                      void albumFetch(`/api/docs/album-media/${selected.id}`, { method: "DELETE" })
                        .then(() => {
                          closeViewer();
                          return load();
                        })
                        .catch((e) => setError(errorText(e)));
                  }}
                >
                  削除
                </button>
              </div>
            )}
            </div>}
          </aside>
        </div>,
        document.body,
      )}
    </section>
  );
}

function PhotoEditor({
  item,
  candidates,
  editable,
  onSave,
}: {
  item: Item;
  candidates: string[];
  editable: boolean;
  onSave: (patch: Record<string, unknown>) => void;
}) {
  const [note, setNote] = useState(item.note ?? "");
  const [tags, setTags] = useState(item.tags.join(", "));
  const [place, setPlace] = useState(item.place ?? "");
  const [date, setDate] = useState(item.captured_at?.slice(0, 16) ?? "");
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [suggestionError, setSuggestionError] = useState("");
  const [suggesting, setSuggesting] = useState(false);
  const suggest = async () => {
    setSuggesting(true);
    setSuggestionError("");
    setSuggestions([]);
    try {
      const result = await albumFetch<components["schemas"]["AlbumTagSuggestions"]>(
        `/api/docs/album-media/${item.id}/suggest-tags`,
        { method: "POST" },
      );
      setSuggestions(result.tags);
    } catch (error) {
      setSuggestionError(errorText(error));
    } finally {
      setSuggesting(false);
    }
  };
  if (!editable)
    return (
      <p>
        {item.note} {item.tags.join(", ")}
      </p>
    );
  return (
    <div className="grid gap-2">
      <input
        className="min-w-0 rounded-md border border-neutral-600 bg-neutral-800 px-2 py-1.5"
        aria-label="メモ"
        placeholder="メモ"
        value={note}
        onChange={(e) => setNote(e.target.value)}
      />
      <input
        className="min-w-0 rounded-md border border-neutral-600 bg-neutral-800 px-2 py-1.5"
        aria-label="写真タグ"
        placeholder="タグ（カンマ区切り）"
        value={tags}
        onChange={(e) => setTags(e.target.value)}
      />
      <input
        className="min-w-0 rounded-md border border-neutral-600 bg-neutral-800 px-2 py-1.5"
        aria-label="場所"
        placeholder="場所"
        value={place}
        onChange={(e) => setPlace(e.target.value)}
      />
      <input
        className="min-w-0 rounded-md border border-neutral-600 bg-neutral-800 px-2 py-1.5"
        aria-label="撮影日時"
        type="datetime-local"
        value={date}
        onChange={(e) => setDate(e.target.value)}
      />
      <Button size="sm" variant="secondary" className="w-full"
        onClick={() => {
          const patch: Record<string, unknown> = {};
          if (note !== (item.note ?? "")) patch.note = note || null;
          if (tags !== item.tags.join(", "))
            patch.tags = tags
              .split(",")
              .map((tag) => tag.trim())
              .filter(Boolean);
          if (place !== (item.place ?? "")) patch.place = place || null;
          if (date !== (item.captured_at?.slice(0, 16) ?? "")) {
            patch.captured_at = date || null;
            if (!date) patch.utc_offset_minutes = null;
          }
          if (Object.keys(patch).length) onSave(patch);
        }}
      >
        保存
      </Button>
      {item.mime_type !== "video/mp4" && (
        <Button size="sm" variant="outline" disabled={suggesting} onClick={() => void suggest()}>
          {suggesting ? "候補を生成中…" : "AIタグ候補"}
        </Button>
      )}
      {candidates.length > 0 && (
        <div className="flex w-full flex-wrap gap-1" aria-label="既存の写真タグ">
          {candidates.map((tag) => {
            const selected = tags.split(",").map((value) => value.trim()).filter(Boolean).includes(tag);
            return <button key={tag} type="button" aria-label={`${tag}を${selected ? "解除" : "追加"}`} aria-pressed={selected} className={`shrink-0 rounded-full border px-2 py-0.5 ${selected ? "bg-white text-neutral-900" : "bg-neutral-800 text-white"}`} onClick={() => setTags((old) => toggleTag(old.split(",").map((value) => value.trim()).filter(Boolean), tag).join(", "))}>{tag}</button>;
          })}
        </div>
      )}
      {suggestionError && <span role="alert">タグ候補を取得できませんでした: {suggestionError}</span>}
      {suggestions.length > 0 && (
        <div className="w-full">
          候補:{" "}
          {suggestions.map((tag) => (
            <button
              key={tag}
              className="mr-2 underline"
              onClick={() => {
                setTags((old) =>
                  Array.from(
                    new Set([
                      ...old
                        .split(",")
                        .map((value) => value.trim())
                        .filter(Boolean),
                      tag,
                    ]),
                  ).join(", "),
                );
                setSuggestions((old) => old.filter((value) => value !== tag));
              }}
            >
              {tag} を追加
            </button>
          ))}
        </div>
      )}
    </div>
  );
}


/** One photo application, regardless of which Docs/Supertag entry opened it. */
export function PhotoLibrary({ tagId, cameraId, canUpload, readOnly, onOpenNode, onCreate }: {
  tagId?: string;
  cameraId?: string;
  canUpload: boolean;
  readOnly: boolean;
  onOpenNode: (id: string) => void;
  onCreate: (title: string) => Promise<unknown>;
}) {
  const [tab, setTab] = useState<"photos" | "albums" | "camera">("photos");
  // A lazy Docs tree may not have hydrated the uncategorized album yet.
  // Resolve it through the scoped album list, then verify its system identity.
  const [resolvedCamera, setResolvedCamera] = useState<{ tagId: string; id?: string; canEdit?: boolean; error?: string } | null>(null);
  const [cameraLookupRevision, setCameraLookupRevision] = useState(0);
  useEffect(() => {
    if (!tagId || cameraId) return;
    let active = true;
    void (async () => {
      for (const title of ["未分類", "カメラ"]) {
        const page = await albumFetch<AlbumPage>("/api/docs/albums?" + queryString({ q: title, supertag_id: tagId }));
        for (const album of page.items) {
          if (album.title !== title) continue;
          const detail = await albumFetch<{ node: { system_key: string | null } }>("/api/docs/nodes/" + encodeURIComponent(album.node_id));
          if (detail.node.system_key?.startsWith("docs_album_import:camera")) {
            if (active) setResolvedCamera({ tagId, id: album.node_id, canEdit: album.can_edit });
            return;
          }
        }
      }
      if (active) setResolvedCamera({ tagId });
    })().catch((error) => { if (active) setResolvedCamera({ tagId, error: errorText(error) }); });
    return () => { active = false; };
  }, [tagId, cameraId, cameraLookupRevision]);
  const resolved = resolvedCamera?.tagId === tagId ? resolvedCamera : null;
  const uncategorizedId = cameraId ?? resolved?.id;
  const canUploadToCamera = !readOnly && (cameraId ? canUpload : !!resolved?.canEdit);
  if (!tagId) return <div role="status" className="min-w-0 flex-1 p-4 text-sm text-muted-foreground">写真ライブラリを読み込めませんでした</div>;
  return <section className="min-h-0 min-w-0 flex-1 overflow-auto px-4 py-3" data-docs-history-main-scroll="main">
    <div className="mb-3 flex flex-wrap items-center gap-3 border-b pb-2">
      <h1 className="flex items-center gap-2 text-base font-semibold"><Images className="size-5" /> 写真</h1>
      <nav className="flex flex-wrap gap-1" aria-label="写真ライブラリ">
        {([["photos", "すべての写真"], ["albums", "アルバム"], ["camera", "未分類"]] as const).map(([id, label]) => <Button key={id} size="sm" variant={tab === id ? "secondary" : "ghost"} aria-pressed={tab === id} onClick={() => setTab(id)}>{label}</Button>)}
      </nav>
    </div>
    {tab === "photos" ? <AlbumGallery key="photos" tagId={tagId} readOnly={readOnly} uploadNodeId={canUploadToCamera ? uncategorizedId : undefined} />
      : tab === "albums" ? <AlbumList tagId={tagId} excludeId={uncategorizedId} readOnly={readOnly} onOpenNode={onOpenNode} onCreate={onCreate} />
      : uncategorizedId ? <AlbumGallery key={uncategorizedId} nodeId={uncategorizedId} readOnly={!canUploadToCamera} />
      : resolved?.error ? <div role="alert" className="flex items-center gap-2 text-sm text-destructive">{resolved.error}<Button size="sm" variant="outline" onClick={() => { setResolvedCamera(null); setCameraLookupRevision((value) => value + 1); }}>再試行</Button></div>
      : <p role="status" className="py-8 text-center text-sm text-muted-foreground">{resolved ? "未分類の写真はありません" : "読み込み中…"}</p>}
  </section>;
}

export function AlbumDetail({ nodeId, title, readOnly, onBack, onRename, onDetails }: {
  nodeId: string;
  title: string;
  readOnly: boolean;
  onBack?: () => void;
  onRename?: (title: string) => Promise<unknown>;
  onDetails?: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(title);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  return <section className="min-h-0 min-w-0 flex-1 overflow-auto px-4 py-3" data-docs-history-main-scroll="main">
    <div className="mb-3 flex flex-wrap items-center gap-2 border-b pb-2">
      {onBack && <Button size="sm" variant="ghost" onClick={onBack}><ArrowLeft className="size-4" /> 写真</Button>}
      {editing ? <form className="flex flex-1 items-center gap-2" onSubmit={(event) => {
        event.preventDefault();
        if (!draft.trim() || saving || !onRename) return;
        setSaving(true);
        setError("");
        void onRename(draft.trim()).then(() => setEditing(false)).catch((reason) => setError(errorText(reason))).finally(() => setSaving(false));
      }}><Input autoFocus aria-label="アルバム名" className="h-8 max-w-80" value={draft} onChange={(event) => setDraft(event.target.value)} /><Button size="sm" type="submit" disabled={saving || !draft.trim()}>保存</Button><Button size="sm" type="button" variant="ghost" onClick={() => setEditing(false)}>キャンセル</Button></form>
      : <><h1 className="min-w-0 truncate text-base font-semibold">{title}</h1>{!readOnly && onRename && <Button size="icon-sm" variant="ghost" aria-label="アルバム名を変更" onClick={() => { setDraft(title); setEditing(true); }}><Pencil className="size-4" /></Button>}</>}
      {onDetails && <Button size="sm" variant="ghost" className="ml-auto" onClick={onDetails}>アルバム詳細</Button>}
    </div>
    {error && <p role="alert" className="mb-2 text-sm text-destructive">{error}</p>}
    <AlbumGallery nodeId={nodeId} readOnly={readOnly} />
  </section>;
}
