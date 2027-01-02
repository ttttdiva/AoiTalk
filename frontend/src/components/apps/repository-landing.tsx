"use client";
import Link from "next/link";
import { useId, useState } from "react";
import { StepReport } from "@/components/jobs/step-report";
import { JobCard } from "@/components/jobs/job-views";
import { jobsApi } from "@/lib/jobs-api";
import { TaskDetailModal } from "@/components/tasks/task-detail-modal";
import { ExternalWorkPanel } from "./repository-external-work";
import { AppSelect } from "@/components/ui/app-select";
import { Checkbox } from "@/components/ui/checkbox";
import { HelpPopover } from "@/components/ui/help-popover";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from "@/components/ui/dropdown-menu";
import { MoreHorizontal } from "lucide-react";
import { useCurrentUserId } from "@/components/providers/swr-global-provider";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { useRouter } from "next/navigation";
import type { Repository, RepositoryUpdate } from "@/lib/apps-repositories-api";
import useSWR, { useSWRConfig } from "swr";
import { repositoriesApi } from "@/lib/apps-repositories-api";
function RepositoryJobDetail({
  id,
  refresh,
}: {
  id: string;
  refresh: () => void;
}) {
  const detail = useSWR(["repository-job", id], () => jobsApi.get(id));
  if (detail.error)
    return (
      <p role="alert">
        Job詳細を取得できませんでした。
        <button onClick={() => void detail.mutate()}>再試行</button>
      </p>
    );
  if (!detail.data) return <p>Job詳細を読み込み中…</p>;
  return (
    <JobCard
      job={detail.data}
      refresh={() => {
        void detail.mutate();
        refresh();
      }}
    />
  );
}
function RepositorySettings({
  repository,
  isAdmin,
  reviewerOwnerId,
  onSaved,
}: {
  repository: Repository;
  isAdmin: boolean;
  reviewerOwnerId: string | null;
  onSaved: (updated: Repository) => Promise<unknown>;
}) {
  const router = useRouter();
  const reviewerInputId = useId();
  const waitErrorId = useId();
  const [branch, setBranch] = useState<string>();
  const [automatic, setAutomatic] = useState<boolean>();
  const [push, setPush] = useState<boolean>();
  const [reviewer, setReviewer] = useState<string | null>();
  const [wait, setWait] = useState<string>();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const reviewers = useSWR(
    reviewerOwnerId
      ? ["repository-integration-reviewers", repository.id, reviewerOwnerId]
      : null,
    () => repositoriesApi.integrationReviewers(repository.id),
    {
      keepPreviousData: false,
      shouldRetryOnError: false,
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
    },
  );
  const candidates = reviewers.error ? undefined : reviewers.data;
  const savedReviewer = repository.integration_fallback_agent_id ?? null;
  const selectedReviewer = reviewer === undefined ? savedReviewer : reviewer;
  const selectedIsMissing =
    selectedReviewer !== null &&
    !candidates?.some(({ id }) => id === selectedReviewer);
  const savedWait = repository.integration_fallback_after_minutes ?? 30;
  const minutes = Number(wait);
  const waitInvalid =
    wait !== undefined &&
    (!Number.isInteger(minutes) || minutes < 1 || minutes > 45);

  const update: RepositoryUpdate = {};
  if (isAdmin) {
    const target = branch?.trim() || null;
    if (branch !== undefined && target !== repository.default_branch)
      update.default_branch = target;
    if (automatic !== undefined && automatic !== repository.auto_integrate)
      update.auto_integrate = automatic;
    if (push !== undefined && push !== repository.push_after_merge)
      update.push_after_merge = push;
  }
  if (reviewerOwnerId) {
    if (reviewer !== undefined && reviewer !== savedReviewer)
      update.integration_fallback_agent_id = reviewer;
    if (wait !== undefined && !waitInvalid && minutes !== savedWait)
      update.integration_fallback_after_minutes = minutes;
  }
  const canSave = !busy && !waitInvalid && Object.keys(update).length > 0;

  return (
    <section className="mt-6 rounded border border-border p-3">
      <h2 className="font-semibold">リポジトリ設定</h2>
      <form
        className="mt-2 grid gap-2"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!canSave) return;
          setBusy(true);
          setNotice("");
          try {
            await onSaved(await repositoriesApi.update(repository.id, update));
            setBranch(undefined);
            setAutomatic(undefined);
            setPush(undefined);
            setReviewer(undefined);
            setWait(undefined);
            setNotice("設定を保存しました");
          } catch (error) {
            setNotice(
              error instanceof Error ? error.message : "保存できませんでした",
            );
          } finally {
            setBusy(false);
          }
        }}
      >
        {isAdmin && (
          <fieldset disabled={busy} className="grid gap-2">
            <label>
              統合先{" "}
              <input
                value={branch ?? repository.default_branch ?? ""}
                onChange={(e) => setBranch(e.target.value)}
                className="rounded border border-border bg-background px-2 py-1"
              />
            </label>
            <label>
              <Checkbox
                checked={automatic ?? repository.auto_integrate}
                onCheckedChange={setAutomatic}
              />{" "}
              自動反映
            </label>
            <label>
              <Checkbox
                checked={push ?? repository.push_after_merge}
                onCheckedChange={setPush}
              />{" "}
              反映後に push
            </label>
          </fieldset>
        )}
        {reviewerOwnerId && (
          <fieldset disabled={busy} className="grid gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <label htmlFor={reviewerInputId}>取り込みの予備審査担当</label>
              <HelpPopover label="取り込みの予備審査担当">
                外部の GPT Dots から返事がないときだけ、指定した担当が最終審査を行い、取り込めるかを自分で判断します。
                返事がないだけでは承認されません。変更は新しい審査から適用されます。
              </HelpPopover>
              <AppSelect
                id={reviewerInputId}
                value={selectedReviewer ?? ""}
                disabled={busy || !candidates}
                onValueChange={(value) => setReviewer(value || null)}
              >
                <option value="">予備なし</option>
                {selectedIsMissing && (
                  <option value={selectedReviewer} disabled>
                    {candidates
                      ? "現在の担当（候補外）"
                      : "現在の担当（候補未確認）"}
                  </option>
                )}
                {candidates?.map(({ id, name }) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </AppSelect>
            </div>
            {reviewers.error ? (
              <p role="alert">
                予備審査の候補を読み込めませんでした。{" "}
                <button
                  type="button"
                  className="text-primary underline"
                  onClick={() => void reviewers.mutate()}
                >
                  再試行
                </button>
              </p>
            ) : !candidates ? (
              <p role="status">予備審査の候補を読み込み中…</p>
            ) : null}
            <label>
              GPT Dotsの返事を待つ時間（分）{" "}
              <input
                type="number"
                min={1}
                max={45}
                step={1}
                value={wait ?? savedWait}
                onChange={(e) => setWait(e.target.value)}
                aria-invalid={waitInvalid || undefined}
                aria-describedby={waitInvalid ? waitErrorId : undefined}
                className="w-20 rounded border border-border bg-background px-2 py-1"
              />
            </label>
            {waitInvalid && (
              <p id={waitErrorId} role="alert">
                1〜45の整数を入力してください。
              </p>
            )}
          </fieldset>
        )}
        <button
          disabled={!canSave}
          className="w-fit rounded border border-border px-2 py-1"
        >
          保存
        </button>
      </form>
      {isAdmin && repository.kind === "external" && (
        <button
          disabled={busy}
          className="mt-3 text-destructive underline"
          onClick={async () => {
            if (!window.confirm("登録を解除しますか？中のファイルは残ります。"))
              return;
            setBusy(true);
            try {
              await repositoriesApi.remove(repository.id);
              router.push("/apps");
            } catch (error) {
              setNotice(
                error instanceof Error ? error.message : "解除できませんでした",
              );
            } finally {
              setBusy(false);
            }
          }}
        >
          登録を解除
        </button>
      )}
      {notice && <p role="status">{notice}</p>}
    </section>
  );
}
const tabs = [
  "概要",
  "タスクと作業",
  "外の作業",
  "ブランチ・worktree",
  "ログ・実行",
  "ドキュメント",
] as const;
const tabKeys = [
  "overview",
  "work",
  "external",
  "branches",
  "logs",
  "documents",
] as const;
function updateLocation(key: string, value: string) {
  const url = new URL(window.location.href);
  if (value) url.searchParams.set(key, value);
  else url.searchParams.delete(key);
  window.history.replaceState(window.history.state, "", url);
}
const card = "rounded-lg border border-border bg-card p-3";
const button = "rounded border border-border px-2 py-1 hover:bg-muted";
export function RepositoryLanding({ repositoryId }: { repositoryId: string }) {
  const isAdmin = useIsAdmin() === true;
  const viewerId = useCurrentUserId();
  const [openJob, setOpenJob] = useState<string | null>(null);
  const [taskId, setTaskId] = useState<string | null>(null);
  const [workFilter, setFilterValue] = useState(() =>
    typeof window === "undefined"
      ? ""
      : new URLSearchParams(window.location.search).get("state") || "",
  );
  const [tab, setTabValue] = useState<(typeof tabs)[number]>(() => {
    const key =
      typeof window === "undefined"
        ? null
        : new URLSearchParams(window.location.search).get("tab");
    const index = tabKeys.findIndex((value) => value === key);
    return tabs[index < 0 ? 0 : index];
  });
  const setTab = (value: (typeof tabs)[number]) => {
    setTabValue(value);
    updateLocation("tab", tabKeys[tabs.indexOf(value)]);
  };
  const setWorkFilter = (value: string) => {
    setFilterValue(value);
    updateLocation("state", value);
  };
  const [preview, setPreview] = useState<Awaited<
    ReturnType<typeof repositoriesApi.preview>
  > | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [content, setContent] = useState<{
    path: string;
    content: string;
  } | null>(null);
  const repositoryKey = `/apps/repositories/${encodeURIComponent(repositoryId)}`;
  const { mutate: mutateRepositoryCache } = useSWRConfig();
  const {
    data: repository,
    error,
    mutate,
  } = useSWR(
    repositoryKey,
    () => repositoriesApi.get(repositoryId),
    { keepPreviousData: false },
  );
  const reviewerOwnerId =
    viewerId && repository?.owner_user_id === viewerId ? viewerId : null;
  const {
    data: work,
    error: workError,
    mutate: refreshWork,
  } = useSWR(
    `/apps/repositories/${encodeURIComponent(repositoryId)}/work-items`,
    () => repositoriesApi.detail(repositoryId),
  );
  const {
    data: overview,
    error: overviewError,
    mutate: refreshOverview,
  } = useSWR(
    `/apps/repositories/${encodeURIComponent(repositoryId)}/overview`,
    () => repositoriesApi.overview(repositoryId),
  );
  const {
    data: branches,
    error: branchesError,
    mutate: refreshBranches,
  } = useSWR(
    tab === "ブランチ・worktree" && isAdmin
      ? `/apps/repositories/${encodeURIComponent(repositoryId)}/branches`
      : null,
    () => repositoriesApi.branches(repositoryId),
  );
  const openContent = async (path: string, kind: "document" | "log") => {
    setContent(null);
    setNotice("");
    try {
      setContent(await repositoriesApi[kind](repositoryId, path));
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "取得できませんでした");
    }
  };
  return (
    <main className="w-full p-4 text-sm">
      {error ? (
        <p role="alert">
          リポジトリを取得できませんでした。{" "}
          <button onClick={() => void mutate()}>再試行</button>
        </p>
      ) : !repository ? (
        <p>読み込み中…</p>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <Link className={button} href="/apps">
              ← リポジトリ
            </Link>
            <h1 className="min-w-0 text-lg font-semibold [overflow-wrap:anywhere]">{repository.name}</h1>
            <span className="text-xs text-primary">
              {repository.kind === "app"
                ? "AoiTalk の App"
                : repository.parent_id
                  ? "親フォルダから"
                  : "外のリポジトリ"}
            </span>
            <span className="flex-1" />
            {repository.app_id && (
              <DropdownMenu>
                <DropdownMenuTrigger render={<Button variant="outline" size="icon-sm" aria-label="App メニュー" />}><MoreHorizontal aria-hidden="true" /></DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-40">
                  {[["利用", "tab=use"], ["リリース", "tab=history&section=releases"], ["設定", "tab=settings"]].map(([label, query]) => (
                    <DropdownMenuItem key={label} render={<Link href={"/apps/" + encodeURIComponent(repository.app_id!) + "?" + query} />}>{label}</DropdownMenuItem>
                  ))}
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </div>
          <p className="mt-2 break-all font-mono text-xs text-muted-foreground">
            {repository.path} · 統合先 {repository.default_branch || "未設定"} ·
            未 commit{" "}
            {work?.status.available && work.status.files
              ? work.status.files.length
              : "未取得"}
          </p>
          <nav
            role="tablist"
            aria-label="リポジトリ詳細"
            className="mt-3 flex gap-1 overflow-x-auto whitespace-nowrap border-b border-border pb-1"
          >
            {tabs.map((t) => (
              <button
                role="tab"
                aria-selected={tab === t}
                key={t}
                onClick={() => setTab(t)}
                className="rounded px-3 py-1.5 text-sm text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring aria-selected:bg-primary-container aria-selected:font-semibold aria-selected:text-on-primary-container"
              >
                {t}
              </button>
            ))}
          </nav>
          {tab === "概要" && (
            <div className="mt-4 grid gap-3">
              <div className="flex flex-wrap items-center gap-3 rounded border border-border bg-muted/30 p-3">
                <strong>手が要る物</strong>
                {[
                  ["awaiting_integration", "反映待ち"],
                  ["awaiting_cleanup", "片付け待ち"],
                ].map(([key, label]) => (
                  <button
                    key={key}
                    className="text-primary underline"
                    onClick={() => {
                      setWorkFilter(key);
                      setTab("タスクと作業");
                    }}
                  >
                    {label} {work ? (work.counts.states[key] ?? 0) : "未取得"}
                  </button>
                ))}
              </div>
              {overviewError ? (
                <p role="alert">
                  概要を取得できませんでした。{" "}
                  <button onClick={() => void refreshOverview()}>再試行</button>
                </p>
              ) : !overview ? (
                <p>概要を読み込み中…</p>
              ) : (
                <>
                  <div className="grid gap-3 lg:grid-cols-2">
                    {(
                      [
                        ["準備", overview.config.commands.setup],
                        ["起動", overview.config.commands.start],
                        ["検証", overview.config.commands.verify],
                      ] as const
                    ).map(([label, command]) => (
                      <section key={label} className={card}>
                        <h2 className="font-semibold">{label}</h2>
                        {command ? (
                          <div className="mt-2 flex flex-wrap items-center gap-2">
                            <code className="min-w-0 flex-1 break-all">
                              {command}
                            </code>
                            <button
                              className={button}
                              onClick={() =>
                                void navigator.clipboard
                                  .writeText(command)
                                  .catch(() =>
                                    setNotice("コピーできませんでした"),
                                  )
                              }
                            >
                              コピー
                            </button>
                          </div>
                        ) : (
                          <p className="mt-2 text-muted-foreground">未設定</p>
                        )}
                      </section>
                    ))}
                    <section className={card}>
                      <h2 className="font-semibold">読む</h2>
                      {overview.documents.length ? (
                        overview.documents.map((path) => (
                          <button
                            key={path}
                            className="mt-2 block break-all text-primary underline"
                            onClick={() => {
                              setTab("ドキュメント");
                              void openContent(path, "document");
                            }}
                          >
                            {path}
                          </button>
                        ))
                      ) : (
                        <p>ドキュメントなし</p>
                      )}
                    </section>
                  </div>
                  <section className={card}>
                    <h2 className="font-semibold">共有資源</h2>
                    {overview.config.shared_resources.length ? (
                      overview.config.shared_resources.map((r, i) => (
                        <p key={i} className="mt-2 break-all">
                          <code>{r.path}</code> · {r.use}
                        </p>
                      ))
                    ) : (
                      <p className="mt-2 text-muted-foreground">未設定</p>
                    )}
                  </section>
                  <section className={card}>
                    <h2 className="font-semibold">ログ</h2>
                    <p className="mt-2 break-all">
                      {overview.config.logs || "未設定"}
                    </p>
                    <button
                      className="text-primary underline"
                      onClick={() => setTab("ログ・実行")}
                    >
                      ログ・実行を開く
                    </button>
                  </section>
                  <section className={card}>
                    <h2 className="font-semibold">対象情報と Git</h2>
                    <p className="mt-2 break-all">
                      manifest: {overview.config.app_manifest} ·{" "}
                      {overview.app_manifest_exists ? "あり" : "なし"}
                    </p>
                    <p>
                      統合先:{" "}
                      {overview.config.integration_branch ||
                        repository.default_branch ||
                        "未設定"}{" "}
                      · 自動反映: {repository.auto_integrate ? "有効" : "無効"}{" "}
                      · push: {repository.push_after_merge ? "有効" : "無効"}
                    </p>
                    <p>
                      Git:{" "}
                      {work?.status.available && work.status.files
                        ? work.status.files.length
                          ? `未 commit ${work.status.files.length} ファイル`
                          : "変更なし"
                        : "未取得"}
                      {work?.latest_commit
                        ? ` · ${work.latest_commit.sha.slice(0, 7)}`
                        : ""}
                    </p>
                  </section>
                  {isAdmin && (
                    <section className={card}>
                      <h2 className="font-semibold">標準の部分適用</h2>
                      <button
                        disabled={busy}
                        className={`${button} mt-2`}
                        onClick={async () => {
                          setBusy(true);
                          setPreview(null);
                          setSelected([]);
                          setNotice("");
                          try {
                            setPreview(
                              await repositoriesApi.preview(repositoryId),
                            );
                          } catch (e) {
                            setNotice(
                              e instanceof Error
                                ? e.message
                                : "差分を取得できませんでした",
                            );
                          } finally {
                            setBusy(false);
                          }
                        }}
                      >
                        標準の差分を確認
                      </button>
                      {preview && (
                        <div className="mt-2 grid gap-2">
                          {Object.entries(preview.items).map(([path, item]) => (
                            <div key={path}>
                              <label>
                                <Checkbox
                                  checked={selected.includes(path)}
                                  onCheckedChange={(checked) =>
                                    setSelected(
                                      checked
                                        ? [...selected, path]
                                        : selected.filter((p) => p !== path),
                                    )
                                  }
                                />{" "}
                                {path}
                              </label>
                              <pre className="max-h-60 overflow-auto whitespace-pre-wrap rounded bg-muted p-2">
                                {item.diff || "差分なし"}
                              </pre>
                            </div>
                          ))}
                          <button
                            className={`${button} w-fit`}
                            disabled={busy || !selected.length}
                            onClick={async () => {
                              setBusy(true);
                              setNotice("");
                              const current = preview;
                              setPreview(null);
                              setSelected([]);
                              try {
                                const result = await repositoriesApi.apply(
                                  repositoryId,
                                  { items: current.items, selected },
                                );
                                setNotice(
                                  `適用 ${result.applied.length} 件${
                                    Object.keys(result.failed).length
                                      ? ` · ${Object.entries(result.failed)
                                          .map(([p, e]) => `${p}: ${e}`)
                                          .join("、")}`
                                      : ""
                                  }`,
                                );
                              } catch (e) {
                                setNotice(
                                  e instanceof Error
                                    ? e.message
                                    : "適用できませんでした",
                                );
                              } finally {
                                await refreshOverview();
                                setBusy(false);
                              }
                            }}
                          >
                            選択したファイルを適用
                          </button>
                        </div>
                      )}
                    </section>
                  )}
                </>
              )}
              {(isAdmin || reviewerOwnerId) && (
                <RepositorySettings
                  key={`${repository.id}:${viewerId ?? ""}`}
                  repository={repository}
                  isAdmin={isAdmin}
                  reviewerOwnerId={reviewerOwnerId}
                  onSaved={(updated) =>
                    mutateRepositoryCache(repositoryKey, updated, { revalidate: false })
                  }
                />
              )}
            </div>
          )}
          {tab === "タスクと作業" && (
            <section className="mt-4">
              {workFilter && (
                <button className={button} onClick={() => setWorkFilter("")}>
                  すべての作業を表示
                </button>
              )}
              {workError ? (
                <p role="alert">作業を取得できませんでした。</p>
              ) : !work ? (
                <p>読み込み中…</p>
              ) : work.items.some(
                  (item) =>
                    !workFilter ||
                    [...item.jobs, ...item.external_work].some(
                      (w) => w.state === workFilter,
                    ),
                ) ? (
                work.items
                  .filter(
                    (item) =>
                      !workFilter ||
                      [...item.jobs, ...item.external_work].some(
                        (w) => w.state === workFilter,
                      ),
                  )
                  .map((item) => (
                    <article
                      key={item.id}
                      id={`work-${item.id}`}
                      className={`${card} mb-3 grid gap-2`}
                    >
                      {item.task_id ? (
                        <button
                          className="w-fit text-left font-semibold text-primary underline"
                          onClick={() => setTaskId(item.task_id)}
                        >
                          {item.title || "タスク"}
                        </button>
                      ) : (
                        <strong>
                          {item.title ||
                            (item.jobs.length === 1 &&
                            !item.external_work.length
                              ? item.jobs[0].title
                              : "作業")}
                        </strong>
                      )}
                      {[...item.jobs, ...item.external_work].map((entry) => {
                        const job = "status" in entry;
                        const labels: Record<string, string> = {
                          working: "作業中",
                          implemented: "実装済み",
                          awaiting_integration: "反映待ち",
                          awaiting_cleanup: "片付け待ち",
                          done: "完了",
                          investigation_only: "調査のみ",
                          no_change_needed: "変更不要",
                          cancelled: "中止",
                        };
                        const state = entry.state || "";
                        return (
                          <div
                            key={entry.id}
                            className="grid gap-1 border-t border-border pt-2"
                          >
                            {job && (
                              <button
                                className="w-fit text-left text-primary underline"
                                onClick={() =>
                                  setOpenJob(
                                    openJob === entry.id ? null : entry.id,
                                  )
                                }
                              >
                                {entry.title} の詳細
                              </button>
                            )}
                            <div>
                              <strong
                                className={
                                  state === "awaiting_integration" ||
                                  state === "awaiting_cleanup"
                                    ? "rounded bg-amber-100 px-2 text-amber-900"
                                    : state === "working"
                                      ? "rounded bg-blue-100 px-2 text-blue-900"
                                      : "rounded bg-emerald-100 px-2 text-emerald-900"
                                }
                              >
                                {labels[state] ||
                                  state ||
                                  (job ? entry.status : "未申告")}
                              </strong>{" "}
                              · {entry.agent_name || "担当未設定"}{" "}
                              {entry.dirty === true && "· 未 commit あり"}
                            </div>
                            <div className="break-all text-muted-foreground">
                              {entry.branch || "ブランチ未取得"}
                              {entry.worktree ? ` · ${entry.worktree}` : ""}
                            </div>
                            <div>
                              未 commit:{" "}
                              {entry.dirty == null
                                ? "未取得"
                                : entry.dirty
                                  ? entry.diff || "変更あり"
                                  : "変更なし"}
                            </div>
                            {entry.committed_change ? (
                              <div>
                                commit済み: {entry.committed_change.files}{" "}
                                ファイル · +{entry.committed_change.additions} −
                                {entry.committed_change.deletions} · 先行{" "}
                                {entry.committed_change.ahead} · 後行{" "}
                                {entry.committed_change.behind}
                              </div>
                            ) : (
                              <div>commit済み差分: 未取得</div>
                            )}
                            {job && entry.result_summary && (
                              <div>成果: {entry.result_summary}</div>
                            )}
                            {"summary" in entry && entry.summary && (
                              <div>要約: {entry.summary}</div>
                            )}
                            {job && entry.reason && (
                              <p role="status">{entry.reason}</p>
                            )}
                            <div>
                              検証:{" "}
                              {entry.verification == null ? (
                                "未実施"
                              ) : typeof entry.verification === "string" ? (
                                entry.verification
                              ) : typeof entry.verification === "object" &&
                                !Array.isArray(entry.verification) ? (
                                <StepReport
                                  data={
                                    entry.verification as Record<
                                      string,
                                      unknown
                                    >
                                  }
                                />
                              ) : (
                                String(entry.verification)
                              )}
                            </div>
                            {entry.reviewed_sha && (
                              <div>検証対象 commit: {entry.reviewed_sha}</div>
                            )}
                            {job && openJob === entry.id && (
                              <RepositoryJobDetail
                                key={`${repositoryId}:${entry.id}`}
                                id={entry.id}
                                refresh={() => void refreshWork()}
                              />
                            )}
                          </div>
                        );
                      })}
                    </article>
                  ))
              ) : (
                <p>作業はありません</p>
              )}
            </section>
          )}
          {tab === "外の作業" && isAdmin && (
            <ExternalWorkPanel
              repositoryId={repositoryId}
              onChanged={() => refreshWork()}
            />
          )}
          {tab === "ブランチ・worktree" && (
            <section className="mt-4 grid gap-3">
              {!isAdmin ? (
                <p>ブランチ情報には管理権限が必要です。</p>
              ) : branchesError ? (
                <p role="alert">
                  ブランチを取得できませんでした。{" "}
                  <button onClick={() => void refreshBranches()}>再試行</button>
                </p>
              ) : !branches ? (
                <p>読み込み中…</p>
              ) : branches.length === 0 ? (
                <p>ブランチはありません。</p>
              ) : (
                <div className={`${card} overflow-x-auto`}>
                  <table className="w-full text-left">
                    <thead>
                      <tr>
                        <th>ブランチ</th>
                        <th>worktree</th>
                        <th>未 commit</th>
                        <th>最後の commit</th>
                        <th>担当・タスク</th>
                      </tr>
                    </thead>
                    <tbody>
                      {branches.map((branch, index) => {
                        const matches = (work?.items || []).flatMap((item) =>
                          [...item.jobs, ...item.external_work]
                            .filter(
                              (entry) =>
                                branch.branch && entry.branch === branch.branch,
                            )
                            .map((entry) => ({ item, entry })),
                        );
                        const match =
                          matches.length === 1 ? matches[0] : undefined;
                        const item = match?.item;
                        const entry = match?.entry;
                        return (
                          <tr
                            key={`${branch.branch ?? "detached"}-${index}`}
                            className="border-t border-border align-top"
                          >
                            <td className="p-2 font-mono">
                              {branch.branch || "detached HEAD"}{" "}
                              {branch.target && (
                                <span className="font-sans text-primary">
                                  統合先
                                </span>
                              )}
                            </td>
                            <td className="p-2 break-all">
                              {branch.worktree || "未 checkout"}
                              {branch.primary && "（主作業ツリー）"}
                            </td>
                            <td className="p-2">
                              {branch.worktree
                                ? branch.dirty == null
                                  ? "未取得"
                                  : branch.dirty
                                    ? "あり"
                                    : "なし"
                                : "未取得"}
                            </td>
                            <td className="p-2">
                              {branch.sha ? (
                                <>
                                  <span className="font-mono">
                                    {branch.sha.slice(0, 8)}
                                  </span>{" "}
                                  · {branch.author || "作者未取得"} ·{" "}
                                  {branch.commit_summary || ""}{" "}
                                  {branch.committed_at || ""}
                                </>
                              ) : (
                                "未取得"
                              )}
                            </td>
                            <td className="p-2">
                              {branch.committed_change ? (
                                <div>
                                  先行 {branch.committed_change.ahead} · 後行{" "}
                                  {branch.committed_change.behind} ·{" "}
                                  {branch.committed_change.files} ファイル
                                </div>
                              ) : (
                                <div>差分 未取得</div>
                              )}
                              {entry && !item?.task_id && (
                                <button
                                  className="text-primary underline"
                                  onClick={() => {
                                    setWorkFilter("");
                                    setTab("タスクと作業");
                                    requestAnimationFrame(() =>
                                      document
                                        .getElementById(`work-${item?.id}`)
                                        ?.scrollIntoView?.(),
                                    );
                                  }}
                                >
                                  作業を開く
                                </button>
                              )}
                              {entry?.agent_name || "担当未設定"}
                              {item?.task_id ? (
                                <>
                                  {" "}
                                  ·{" "}
                                  <button
                                    className="text-primary underline"
                                    onClick={() => {
                                      setWorkFilter("");
                                      setTab("タスクと作業");
                                      requestAnimationFrame(() =>
                                        document
                                          .getElementById(`work-${item.id}`)
                                          ?.scrollIntoView?.(),
                                      );
                                    }}
                                  >
                                    {item.title || "タスク"}
                                  </button>
                                </>
                              ) : (
                                " · 関連タスクなし"
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
              {repository.app_id && (
                <Link
                  className="text-primary underline"
                  href={`/apps/${encodeURIComponent(repository.app_id)}?tab=history&section=changes`}
                >
                  Git 履歴を開く
                </Link>
              )}
            </section>
          )}
          {taskId && (
            <TaskDetailModal
              taskId={taskId}
              open
              onTaskUpdated={() => void refreshWork()}
              onOpenChange={(open) => {
                if (!open) setTaskId(null);
              }}
            />
          )}
          {(tab === "ログ・実行" || tab === "ドキュメント") && (
            <section className="mt-4 grid gap-3 md:grid-cols-[240px_1fr]">
              <div className={card}>
                <h2 className="font-semibold">
                  {tab === "ドキュメント" ? "ファイル" : "ログ"}
                </h2>
                {(tab === "ドキュメント"
                  ? overview?.documents
                  : overview?.logs
                )?.map((path) => (
                  <button
                    key={path}
                    className="mt-2 block break-all text-left text-primary underline"
                    onClick={() =>
                      void openContent(
                        path,
                        tab === "ドキュメント" ? "document" : "log",
                      )
                    }
                  >
                    {path}
                  </button>
                ))}
                {repository.app_id && tab === "ログ・実行" && (
                  <>
                    <Link
                      className="mt-3 block text-primary underline"
                      href={`/apps/${encodeURIComponent(repository.app_id)}?tab=development&section=operations`}
                    >
                      Build / Test を開く
                    </Link>
                    <Link
                      className="mt-3 block text-primary underline"
                      href={`/apps/${encodeURIComponent(repository.app_id)}?tab=history&section=jobs`}
                    >
                      実行履歴・Job ログを開く
                    </Link>
                  </>
                )}
              </div>
              {content && (
                <div className={card}>
                  <h2>{content.path}</h2>
                  <pre className="mt-2 max-h-[60vh] overflow-auto whitespace-pre-wrap break-all">
                    {content.content}
                  </pre>
                </div>
              )}
            </section>
          )}
          {notice && (
            <p role="status" className="mt-3 break-all">
              {notice}
            </p>
          )}
        </>
      )}
    </main>
  );
}
