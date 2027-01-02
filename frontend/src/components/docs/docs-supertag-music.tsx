"use client";

import { useEffect, useState, type FormEvent } from "react";
import { withBasePath } from "@/lib/base-path";
import type { components, paths } from "@/lib/api-types.gen";
import { Input } from "@/components/ui/input";
import { AppSelect } from "@/components/ui/app-select";
import { Button } from "@/components/ui/button";

type MusicItem = components["schemas"]["MusicSearchResult"];
type LibraryItem = components["schemas"]["MusicLibraryItem"];

function isSpotifyLink(item: MusicItem): boolean {
  try {
    const url = new URL(item.external_url);
    return url.protocol === "https:" && url.hostname === "open.spotify.com" && url.pathname === `/${item.type}/${item.id}`;
  } catch { return false; }
}

const MUSIC_STATUS_PATH = "/api/docs/supertag-apps/music/status" satisfies keyof paths;
const MUSIC_SEARCH_PATH = "/api/docs/supertag-apps/music/search" satisfies keyof paths;
const MUSIC_LIBRARY_PATH = "/api/docs/supertag-apps/music/library" satisfies keyof paths;

export function SupertagMusic({ onOpenNode }: { onOpenNode: (id: string) => void }) {
  const [tab, setTab] = useState<"library" | "search">("library");
  const [library, setLibrary] = useState<LibraryItem[]>([]);
  const [libraryLoading, setLibraryLoading] = useState(true);
  const [libraryError, setLibraryError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    fetch(withBasePath(`/api/python-proxy${MUSIC_LIBRARY_PATH}`), { credentials: "include", cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error(`Docs ライブラリを読み込めませんでした (${response.status})`);
        return response.json() as Promise<components["schemas"]["MusicLibrary"]>;
      })
      .then((data) => setLibrary(data.items))
      .catch((error: unknown) => { if (!controller.signal.aborted) setLibraryError(error instanceof Error ? error.message : "Docs ライブラリを読み込めませんでした"); })
      .finally(() => { if (!controller.signal.aborted) setLibraryLoading(false); });
    return () => controller.abort();
  }, []);
  const [status, setStatus] = useState<"ready" | "disabled" | "unconfigured" | "error" | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    fetch(withBasePath(`/api/python-proxy${MUSIC_STATUS_PATH}`), { credentials: "include", cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error("接続状態を確認できませんでした");
        return response.json() as Promise<components["schemas"]["MusicStatus"]>;
      })
      .then((data) => setStatus(data.reason))
      .catch(() => { if (!controller.signal.aborted) setStatus("error"); });
    return () => controller.abort();
  }, []);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<"track" | "playlist">("track");
  const [items, setItems] = useState<MusicItem[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [searched, setSearched] = useState(false);
  async function search(event: FormEvent) {
    event.preventDefault();
    if (!query.trim() || loading) return;
    setLoading(true);
    setError("");
    setSearched(true);
    try {
      const params = new URLSearchParams({ q: query.trim(), type: kind });
      const response = await fetch(withBasePath(`/api/python-proxy${MUSIC_SEARCH_PATH}?${params}`), { credentials: "include", cache: "no-store" });
      const data = await response.json() as components["schemas"]["MusicSearchResultList"] & { detail?: unknown };
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : `音楽を検索できませんでした (${response.status})`);
      setItems(data.items);
    } catch (error) {
      setItems([]);
      setError(error instanceof Error ? error.message : "音楽を検索できませんでした");
    } finally { setLoading(false); }
  }
  return <div className="space-y-3">
    <div className="flex gap-2 border-b pb-2">
      <Button type="button" size="sm" variant={tab === "library" ? "secondary" : "ghost"} onClick={() => setTab("library")}>Docs ライブラリ</Button>
      <Button type="button" size="sm" variant={tab === "search" ? "secondary" : "ghost"} onClick={() => setTab("search")}>Spotify 検索</Button>
    </div>
    {tab === "library" ? <>
      {libraryError ? <p role="alert" className="text-sm text-destructive">{libraryError}</p> : null}
      {libraryLoading ? <p role="status" className="text-sm text-muted-foreground">読み込み中</p> : !libraryError && !library.length ? <p role="status" className="text-sm text-muted-foreground">Docs に音楽はありません</p> : null}
      <div className="grid gap-2">{library.map((item) => <div key={`${item.node_id}:${item.type}:${item.id}`} className="flex flex-wrap items-center gap-2 rounded-md border bg-card p-3 text-sm"><span className="min-w-0 flex-1"><span className="font-medium">{item.name}</span>{item.artists.length ? <span className="ml-2 text-muted-foreground">{item.artists.join(", ")}</span> : null}</span>{isSpotifyLink(item) ? <a href={item.external_url} target="_blank" rel="noopener noreferrer" className="text-xs text-primary underline">Spotifyで開く</a> : null}<Button type="button" variant="ghost" size="sm" onClick={() => onOpenNode(item.node_id)}>Docsで開く</Button></div>)}</div>
    </> : <>
    <p role="status" className="text-sm text-muted-foreground">{status === "ready" ? "Spotify の検索設定は有効です" : status === "disabled" ? "Spotify 連携は無効です" : status === "unconfigured" ? "Spotify 接続が設定されていません" : status === "error" ? "Spotify の接続状態を確認できませんでした" : "接続状態を確認中"}</p>
    <form onSubmit={search} className="flex flex-wrap gap-2">
      <Input aria-label="音楽を検索" placeholder="曲・プレイリストを検索" className="min-w-40 flex-1" value={query} onChange={(event) => setQuery(event.target.value)} />
      <AppSelect aria-label="検索対象" className="rounded border bg-background px-2 text-sm" value={kind} onChange={(event) => setKind(event.target.value as "track" | "playlist")}><option value="track">曲</option><option value="playlist">プレイリスト</option></AppSelect>
      <Button type="submit" disabled={loading || status !== "ready" || !query.trim()}>検索</Button>
    </form>
    {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
    {loading ? <p role="status" className="text-sm text-muted-foreground">検索中</p> : searched && !error && !items.length ? <p role="status" className="text-sm text-muted-foreground">見つかりませんでした</p> : null}
    <div className="grid gap-2">{items.filter(isSpotifyLink).map((item) => <a key={`${item.type}:${item.id}`} href={item.external_url} target="_blank" rel="noopener noreferrer" className="rounded-md border bg-card p-3 text-sm hover:bg-accent"><span className="font-medium">{item.name}</span>{item.artists?.length ? <span className="ml-2 text-muted-foreground">{item.artists.join(", ")}</span> : null}<span className="ml-2 text-xs text-muted-foreground">Spotifyで開く</span></a>)}</div>
    </>}
  </div>;
}
