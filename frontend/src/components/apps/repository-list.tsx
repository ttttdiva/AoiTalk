"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { FolderPlus, MoreHorizontal, Plus, RefreshCw, Search } from "lucide-react";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator } from "@/components/ui/dropdown-menu";
import useSWR from "swr";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { appsApi } from "@/lib/apps-api";
import {
  repositoriesApi,
  REPOSITORIES_KEY,
  REPOSITORIES_DASHBOARD_KEY,
  type RepositoryWork,
} from "@/lib/apps-repositories-api";
type Repository = Pick<
  RepositoryWork,
  | "id"
  | "name"
  | "path"
  | "kind"
  | "source"
  | "parent_id"
  | "parent_path"
  | "app_id"
  | "scan_error"
>;
const states = [
  ["working", "作業中"],
  ["awaiting_integration", "反映待ち"],
  ["awaiting_cleanup", "片付け待ち"],
] as const;
function source(r: Repository) {
  return r.kind === "app"
    ? "AoiTalk の App"
    : r.parent_id && r.source !== "manual"
      ? "親フォルダから"
      : "外のリポジトリ";
}
function count(w: RepositoryWork | undefined, state: string) {
  return w ? (w.counts.states[state] ?? 0) : "未取得";
}
const columns =
  "@min-[68rem]/repositories:grid-cols-[minmax(180px,2fr)_minmax(100px,1fr)_repeat(4,minmax(66px,.55fr))_minmax(82px,.7fr)_minmax(130px,1fr)]";
const colors: Record<string, string> = {
  working: "text-primary",
  awaiting_integration: "text-warning",
  awaiting_cleanup: "text-info",
};
function relativeDate(value: string) {
  const time = Date.parse(value);
  if (!Number.isFinite(time)) return "未取得";
  const seconds = Math.round((time - Date.now()) / 1000);
  const units: [Intl.RelativeTimeFormatUnit, number][] = [
    ["year", 31536000],
    ["month", 2592000],
    ["day", 86400],
    ["hour", 3600],
    ["minute", 60],
  ];
  const [unit, size] = units.find(([, n]) => Math.abs(seconds) >= n) || [
    "second",
    1,
  ];
  return new Intl.RelativeTimeFormat("ja-JP", { numeric: "auto" }).format(
    Math.round(seconds / size),
    unit,
  );
}
function RepositoryRow({
  repo,
  work: w,
  onOpen,
  parentPath,
}: {
  repo: Repository;
  work?: RepositoryWork;
  onOpen: () => void;
  parentPath?: string;
}) {
  const shortPath = parentPath
    ? repo.path
        .slice(parentPath.replace(/[\\/]+$/, "").length)
        .replace(/^[\\/]+/, "")
    : repo.path;
  const agents = [
    ...new Set(
      w?.items.flatMap((i) =>
        [...i.jobs, ...i.external_work]
          .map((j) => j.agent_name)
          .filter((a): a is string => !!a),
      ) || [],
    ),
  ];
  const badge =
    source(repo) === "AoiTalk の App"
      ? "text-primary border-primary/50"
      : source(repo) === "親フォルダから"
        ? "text-info border-info/50"
        : "text-info border-info/50";
  const hash = Array.from(repo.name).reduce(
    (n, c) => (n * 31 + c.codePointAt(0)!) >>> 0,
    0,
  );
  const backgrounds = [
    "bg-teal-800",
    "bg-blue-900",
    "bg-violet-900",
    "bg-amber-900",
    "bg-rose-900",
  ];
  return (
    <Link
      onClick={onOpen}
      href={`/apps/repositories/${encodeURIComponent(repo.id)}`}
      className={`mx-3 my-2 grid grid-cols-[minmax(0,1fr)_auto] gap-x-2 gap-y-1 rounded-lg border border-border bg-card px-3 py-2 hover:bg-muted/40 focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary @min-[68rem]/repositories:mx-0 @min-[68rem]/repositories:my-0 @min-[68rem]/repositories:items-center @min-[68rem]/repositories:gap-y-0 @min-[68rem]/repositories:rounded-none @min-[68rem]/repositories:border-x-0 @min-[68rem]/repositories:border-t-0 @min-[68rem]/repositories:bg-transparent @min-[68rem]/repositories:px-4 ${columns}`}
    >
      <span className="flex min-w-0 items-center gap-2">
        <span
          aria-hidden="true"
          className={`flex h-7 w-7 shrink-0 items-center justify-center rounded text-xs font-semibold text-white ${backgrounds[hash % backgrounds.length]}`}
        >
          {Array.from(
            repo.name.replace(/^\d+[_-]*/, ""),
          )[0]?.toLocaleUpperCase() || "?"}
        </span>
        <span className="min-w-0">
          <strong className="block truncate">{repo.name}</strong>
          <span
            className="hidden truncate font-mono text-xs text-muted-foreground @min-[68rem]/repositories:block"
            title={repo.path}
          >
            {shortPath}
          </span>
          <span
            className={`inline-block rounded border px-1 text-xs @min-[68rem]/repositories:hidden ${badge}`}
          >
            {source(repo)}
          </span>
        </span>
      </span>
      <span
        className={`hidden w-fit rounded border px-1 text-xs @min-[68rem]/repositories:block ${badge}`}
      >
        {source(repo)}
      </span>
      <span className="flex items-center justify-end @min-[68rem]/repositories:col-start-7 @min-[68rem]/repositories:row-start-1 @min-[68rem]/repositories:justify-start">
        {agents.slice(0, 3).map((a) => (
          <span
            key={a}
            title={a}
            aria-label={a}
            className="-ml-1 flex h-5 w-5 items-center justify-center rounded-full border border-background bg-teal-800 text-[10px] text-white"
          >
            {Array.from(a)[0]?.toLocaleUpperCase()}
          </span>
        ))}
        {agents.length > 3 && (
          <span className="text-xs">+{agents.length - 3}</span>
        )}
      </span>
      <span className="col-span-2 flex flex-wrap gap-x-2 text-xs @min-[68rem]/repositories:contents">
        {states.map(([key, label]) => {
          const value = count(w, key);
          return (
            <span
              key={key}
              className={`${value === 0 || value === "未取得" ? "text-muted-foreground" : colors[key]} @min-[68rem]/repositories:text-center`}
            >
              <span className="@min-[68rem]/repositories:hidden">{label} </span>
              {value}
            </span>
          );
        })}
        <span className="text-muted-foreground @min-[68rem]/repositories:text-center">
          <span className="@min-[68rem]/repositories:hidden">未commit </span>
          {w?.status.available && w.status.files
            ? w.status.files.length
            : "未取得"}
        </span>
      </span>
      <span className="col-span-2 text-xs text-muted-foreground @min-[68rem]/repositories:col-start-8 @min-[68rem]/repositories:row-start-1">
        {w?.latest_commit
          ? `${relativeDate(w.latest_commit.date)} ${w.latest_commit.sha.slice(0, 7)}`
          : "最終変更 未取得"}
      </span>
    </Link>
  );
}
function ParentGroup({
  parent,
  rows,
  repos,
  query,
  work,
  refresh,
}: {
  parent: Repository;
  rows: Repository[];
  repos: Repository[];
  query: string;
  work: Map<string, RepositoryWork>;
  refresh: () => Promise<unknown>;
}) {
  const [showExcluded, setShowExcluded] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const {
    data: children,
    error: loadError,
    mutate,
  } = useSWR([REPOSITORIES_KEY, parent.id, "children"], () =>
    repositoriesApi.children(parent.id),
  );
  const active = (children || []).filter(
    (child) =>
      !child.excluded &&
      repos.some((r) => r.id === child.id && r.source !== "manual"),
  );
  const visible = active.filter((child) => rows.some((r) => r.id === child.id));
  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await action();
      await Promise.all([mutate(), refresh()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作できませんでした");
    } finally {
      setBusy(false);
    }
  };
  return (
    <details open className="border-b border-border">
      <summary className="cursor-pointer bg-muted/30 px-4 py-2 text-xs">
        {parent.name} · {parent.path} · {children ? active.length : "…"} 件
      </summary>
      <div className="flex flex-wrap gap-3 px-4 py-2 text-xs">
        <button
          type="button"
          disabled={busy}
          className="underline"
          onClick={() => void run(() => repositoriesApi.rescan(parent.id))}
        >
          再走査
        </button>
        <button
          type="button"
          className="underline"
          onClick={() => setShowExcluded(!showExcluded)}
        >
          {showExcluded ? "除外を隠す" : "除外を見る"}
        </button>
      </div>
      {(parent.scan_error || loadError || error) && (
        <p role="alert" className="px-4 text-destructive">
          {error || parent.scan_error || "子の一覧を取得できませんでした"}
        </p>
      )}
      {visible.map((child) => (
        <div key={child.id} className="border-t border-border">
          <RepositoryRow
            repo={repos.find((r) => r.id === child.id)!}
            parentPath={parent.path}
            work={work.get(child.id)}
            onOpen={() =>
              sessionStorage.setItem(
                "apps-repository-list-filter",
                JSON.stringify({
                  filter: "親フォルダから",
                  query,
                  workState: "",
                }),
              )
            }
          />
          <div className="flex justify-end gap-3 px-4 pb-2">
            <button
              type="button"
              disabled={busy}
              className="text-xs underline"
              onClick={() =>
                void run(() =>
                  repositoriesApi.updateChild(parent.id, child.id, true),
                )
              }
            >
              除外
            </button>
            <button
              type="button"
              disabled={busy}
              className="text-xs underline"
              onClick={() =>
                void run(() =>
                  repositoriesApi.create({
                    kind: "external",
                    path: child.path,
                  }),
                )
              }
            >
              個別登録へ変更
            </button>
          </div>
        </div>
      ))}
      {showExcluded &&
        (children || [])
          .filter((child) => child.excluded)
          .map((child) => (
            <div
              key={child.id}
              className="flex items-center gap-3 border-t border-border px-4 py-2 text-xs"
            >
              <span className="flex-1">
                {child.name} ·{" "}
                {child.path
                  .slice(parent.path.replace(/[\\/]+$/, "").length)
                  .replace(/^[\\/]+/, "")}
              </span>
              <button
                type="button"
                disabled={busy}
                className="underline"
                onClick={() =>
                  void run(() =>
                    repositoriesApi.updateChild(parent.id, child.id, false),
                  )
                }
              >
                元に戻す
              </button>
            </div>
          ))}
    </details>
  );
}
export function RepositoryList() {
  const isAdmin = useIsAdmin() === true;
  const [kind, setKind] = useState<"external" | "parent" | null>(null);
  const [path, setPath] = useState("");
  const [message, setMessage] = useState("");
  const [result, setResult] = useState<Repository | null>(null);
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState("すべて");
  const [query, setQuery] = useState("");
  const [workState, setWorkState] = useState("");
  useEffect(() => {
    const saved = sessionStorage.getItem("apps-repository-list-filter");
    if (saved) {
      try {
        const value = JSON.parse(saved);
        // Restore navigation state saved when the user opened a repository.
        // eslint-disable-next-line react-hooks/set-state-in-effect
        setFilter(value.filter || "すべて");
        setQuery(value.query || "");
        setWorkState(value.workState || "");
      } catch {
        /* Ignore invalid saved state. */
      }
    }
  }, []);
  const saveListState = () =>
    sessionStorage.setItem(
      "apps-repository-list-filter",
      JSON.stringify({ filter, query, workState }),
    );
  const {
    data: dashboard,
    error: dashboardError,
    mutate: refreshDashboard,
  } = useSWR(REPOSITORIES_DASHBOARD_KEY, repositoriesApi.dashboard);
  const {
    data: apps,
    error: appsError,
    mutate: refreshApps,
  } = useSWR("/apps/workspace", () => appsApi.list());
  const repos: Repository[] | undefined = dashboard && [
    ...dashboard.repos,
    ...(dashboard.parents || []).map((p) => ({
      ...p,
      kind: "parent",
      source: "parent",
    })),
  ];
  const work = new Map(dashboard?.repos.map((r) => [r.id, r]));
  const normalized = query.trim().toLocaleLowerCase();
  const rows = (repos || [])
    .filter(
      (r) =>
        r.kind !== "parent" &&
        (filter === "すべて" || source(r) === filter) &&
        `${r.name} ${r.path} ${r.parent_path || ""} ${(repos || []).find((p) => p.id === r.parent_id)?.name || ""}`
          .toLocaleLowerCase()
          .includes(normalized),
    )
    .sort((a, b) =>
      (work.get(b.id)?.latest_commit?.date || "").localeCompare(
        work.get(a.id)?.latest_commit?.date || "",
      ),
    );
  const registeredAppIds = new Set(
    (repos || []).map((r) => r.app_id).filter(Boolean),
  );
  const sharedApps = (apps?.apps || []).filter(
    (a) =>
      !a.archived_at &&
      !registeredAppIds.has(a.id) &&
      (filter === "すべて" || filter === "AoiTalk の App") &&
      `${a.name} ${a.slug}`.toLocaleLowerCase().includes(normalized),
  );
  return (
    <main className="@container/repositories min-w-0 w-full text-sm">
      <header className="space-y-2 border-b border-border bg-background px-3 py-3 md:px-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h1 className="text-base font-semibold">リポジトリ</h1>
          <div className="flex items-center gap-1.5">
            <Button type="button" variant="ghost" size="icon-sm" title="一覧を更新" aria-label="一覧を更新" onClick={() => { void refreshDashboard(); void refreshApps(); }}><RefreshCw aria-hidden="true" /></Button>
            <Link href="/apps?create=1" className={buttonVariants({ size: "sm" })}><Plus aria-hidden="true" /> 新しい App</Link>
            <DropdownMenu>
              <DropdownMenuTrigger render={<Button variant="outline" size="icon-sm" aria-label="一覧のその他の操作" title="一覧のその他の操作" />}><MoreHorizontal aria-hidden="true" /></DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-56">
                {isAdmin && <>
                  <DropdownMenuItem onClick={() => { setKind("external"); setMessage(""); }}><FolderPlus aria-hidden="true" /> ＋ リポジトリを足す</DropdownMenuItem>
                  <DropdownMenuItem onClick={() => { setKind("parent"); setMessage(""); }}><FolderPlus aria-hidden="true" /> ＋ 親フォルダを足す</DropdownMenuItem>
                  <DropdownMenuSeparator />
                </>}
                <DropdownMenuItem render={<a href="/story/" />}>Story / Novel Studio</DropdownMenuItem>
                <DropdownMenuItem render={<a href="/hf/" />}>Hugging Face</DropdownMenuItem>
                <DropdownMenuItem render={<a href="/hydrus/" />}>Hydrus</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="リポジトリの種類" className="flex min-w-0 flex-wrap items-center gap-1">
            {["すべて", "AoiTalk の App", "外のリポジトリ", "親フォルダから"].map(f => (
              <button key={f} type="button" aria-pressed={filter === f} onClick={() => setFilter(f)}
                className={"rounded px-2.5 py-1.5 text-xs focus-visible:outline-2 focus-visible:outline-ring " + (filter === f ? "bg-primary-container font-semibold text-on-primary-container" : "text-muted-foreground hover:bg-accent hover:text-foreground")}>{f}</button>
            ))}
          </div>
          <div className="relative ml-auto min-w-40 flex-1 sm:max-w-80"><Search className="pointer-events-none absolute left-2 top-2 size-4 text-muted-foreground" aria-hidden="true" /><Input aria-label="名前・パスで絞る" placeholder="名前・パスで絞る" value={query} onChange={e => setQuery(e.target.value)} className="pl-7" /></div>
        </div>
      </header>
      {kind && (
        <form
          className="flex flex-wrap items-end gap-2 border-b border-border p-4"
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            setMessage("");
            try {
              const item = await repositoriesApi.create({
                kind,
                path: path.trim(),
              });
              setResult(item);
              setKind(null);
              setPath("");
              await refreshDashboard();
            } catch (error) {
              setMessage(
                error instanceof Error ? error.message : "登録できませんでした",
              );
            } finally {
              setBusy(false);
            }
          }}
        >
          <label className="grid gap-1">
            {kind === "parent"
              ? "親フォルダの絶対パス"
              : "リポジトリの絶対パス"}
            <input
              required
              value={path}
              onChange={(e) => setPath(e.target.value)}
              className="min-w-0 rounded border border-border bg-background px-2 py-1"
            />
          </label>
          <button
            disabled={busy}
            className="rounded border border-border px-2 py-1"
          >
            登録する
          </button>
          <button type="button" onClick={() => setKind(null)}>
            キャンセル
          </button>
          {message && (
            <p role="alert" className="text-destructive">
              {message}
            </p>
          )}
        </form>
      )}
      {result && (
        <p role="status" className="px-4 py-2">
          登録しました:{" "}
          <Link
            className="text-primary underline"
            href={`/apps/repositories/${encodeURIComponent(result.id)}`}
          >
            登録結果 {result.name}
          </Link>
        </p>
      )}
      <div className="flex gap-4 overflow-x-auto whitespace-nowrap border-b border-border px-4 py-3">
        {states.map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setWorkState(workState === key ? "" : key)}
            aria-pressed={workState === key}
            className={`${colors[key]} aria-pressed:underline`}
          >
            {label} {dashboard ? (dashboard.counts.states[key] ?? 0) : "未取得"}
          </button>
        ))}
      </div>
      {(dashboardError || appsError) && (
        <div role="alert" className="p-4 text-destructive">
          {" "}
          {dashboardError && "作業状況を取得できませんでした。"}{" "}
          {appsError && "共有Appを取得できませんでした。"}
          <Button type="button" variant="outline" size="sm" className="ml-2" onClick={() => { void refreshDashboard(); void refreshApps(); }}>再試行</Button>
        </div>
      )}
      {((!repos && !dashboardError) || (!apps && !appsError)) && <p role="status" className="p-4 text-sm text-muted-foreground">読み込み中…</p>}
      {workState ? (
        <section className="p-4">
          <button
            type="button"
            onClick={() => setWorkState("")}
            className="mb-3 underline"
          >
            一覧に戻る
          </button>
          <h2 className="font-semibold">
            {states.find(([k]) => k === workState)?.[1]}
          </h2>
          {dashboard?.repos.flatMap((r) =>
            r.items.flatMap((item) =>
              [...item.jobs, ...item.external_work]
                .filter((w) => w.state === workState)
                .map((w) => (
                  <div
                    key={`${r.id}-${w.id}`}
                    className="border-b border-border py-2"
                  >
                    <Link
                      className="text-primary"
                      href={`/apps/repositories/${encodeURIComponent(r.id)}`}
                    >
                      {r.name}
                    </Link>{" "}
                    · {item.title || w.id}
                  </div>
                )),
            ),
          )}
          {dashboard &&
            !dashboard.repos.some(
              (r) => (r.counts.states[workState] ?? 0) > 0,
            ) && <p>該当する作業はありません</p>}
        </section>
      ) : (
        <div>
          <div className={"hidden border-b border-border bg-muted/30 px-4 py-2 text-xs font-medium text-muted-foreground @min-[68rem]/repositories:grid " + columns}>
            <span>リポジトリ</span>
            <span>登録元</span>
            <span className="text-center">作業中</span>
            <span className="text-center">反映待ち</span>
            <span className="text-center">片付け待ち</span>
            <span className="text-center">未commit</span>
            <span>担当</span>
            <span>最後の変更</span>
          </div>
          {message && !kind && (
            <p role="alert" className="p-2 text-destructive">
              {message}
            </p>
          )}
          {["AoiTalk の App", "外のリポジトリ"].map((group) => {
            const groupRows = rows.filter((r) => source(r) === group);
            if (
              !groupRows.length &&
              !(group === "AoiTalk の App" && sharedApps.length)
            )
              return null;
            return (
              <section key={group}>
                <h2 className="border-b border-border bg-muted/30 px-4 py-2 text-xs text-muted-foreground">
                  {group}
                </h2>
                {groupRows.map((r) => (
                  <RepositoryRow
                    key={r.id}
                    repo={r}
                    work={work.get(r.id)}
                    onOpen={saveListState}
                  />
                ))}
                {group === "AoiTalk の App" &&
                  sharedApps.map((a) => (
                    <Link
                      key={a.id}
                      href={`/apps/${encodeURIComponent(a.id)}`}
                      className="block border-b border-border px-4 py-3 hover:bg-muted/40"
                    >
                      <strong>{a.name}</strong>
                      <span className="ml-3 text-xs text-muted-foreground">
                        共有 App · {a.permission}
                      </span>
                    </Link>
                  ))}
              </section>
            );
          })}
          {isAdmin &&
            (filter === "すべて" || filter === "親フォルダから") &&
            (repos || [])
              .filter((r) => r.kind === "parent")
              .map((parent) => (
                <ParentGroup
                  key={parent.id}
                  parent={parent}
                  rows={rows}
                  repos={repos || []}
                  query={query}
                  work={work}
                  refresh={() => refreshDashboard()}
                />
              ))}
          {repos && apps && !dashboardError && !appsError && !rows.length && !sharedApps.length && (
            <p className="p-4 text-muted-foreground">
              該当するリポジトリはありません
            </p>
          )}
        </div>
      )}
    </main>
  );
}
