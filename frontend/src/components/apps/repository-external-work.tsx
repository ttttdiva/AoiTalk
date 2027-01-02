"use client";
import { useState, useRef } from "react";
import useSWR from "swr";
import { taskApi } from "@/lib/task-api";
import { Checkbox } from "@/components/ui/checkbox";
import { AppSelect } from "@/components/ui/app-select";
import { repositoriesApi } from "@/lib/apps-repositories-api";
import type { components } from "@/lib/api-types.gen";
type Work = components["schemas"]["ExternalWorkResult"];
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
const button = "rounded border border-border px-2 py-1 disabled:opacity-50";
function WorkRow({
  item,
  busy,
  run,
}: {
  item: Work;
  busy: boolean;
  run: (fn: () => Promise<unknown>) => void;
}) {
  const [search, setSearch] = useState("");
  const tasks = useSWR(["external-work-tasks", item.repo_id], () =>
    taskApi.listTasks(),
  );
  const [task, setTask] = useState(item.task_id || "");
  const [agent, setAgent] = useState(item.agent || "");
  const [summary, setSummary] = useState(item.summary || "");
  const [verification, setVerification] = useState(item.verification || "");
  const [state, setState] = useState<
    "working" | "implemented" | "awaiting_integration"
  >(
    item.state === "implemented" || item.state === "awaiting_integration"
      ? item.state
      : "working",
  );
  const [reviewed, setReviewed] = useState(false);
  const pending = item.operation_json?.pending === true;
  const editable =
    !!item.id &&
    !!item.branch &&
    !item.primary &&
    !item.detached &&
    !item.target &&
    !item.card_owned &&
    item.state !== "done" &&
    item.state !== "awaiting_cleanup" &&
    !pending;
  return (
    <article className="rounded-lg border border-border bg-card p-3 grid gap-2">
      <strong className="break-all">{item.branch || "ブランチなし"}</strong>
      <p className="break-all">
        {item.worktree || "worktree なし"} ·{" "}
        {item.dirty == null
          ? "未 commit 未取得"
          : item.dirty
            ? "未 commit あり"
            : "変更なし"}{" "}
        ·{" "}
        <span
          className={
            pending
              ? "text-muted-foreground"
              : item.state === "awaiting_cleanup" ||
                  item.state === "awaiting_integration"
                ? "text-amber-500"
                : item.state === "cancelled"
                  ? "text-muted-foreground"
                  : "text-primary"
          }
        >
          {labels[item.state || ""] || item.state || "未申告"}
        </span>
        {pending && " · 処理中"}
      </p>
      <p>
        {item.agent || item.author || "担当未設定"} ·{" "}
        {item.summary || item.commit_summary || "変更要約なし"} {item.diff_stat}
        {item.committed_change
          ? ` · 先行 ${item.committed_change.ahead} · 後行 ${item.committed_change.behind} · ${item.committed_change.files} ファイル`
          : " · commit済み差分 未取得"}
      </p>
      {typeof item.operation_json?.reason === "string" && (
        <p role="status">{item.operation_json.reason}</p>
      )}
      {editable && (
        <>
          <label>
            タスクを検索{" "}
            <input
              aria-label={`タスク検索 ${item.branch}`}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="border bg-background"
            />
          </label>
          {tasks.error && (
            <p role="alert">タスク一覧を取得できませんでした。</p>
          )}
          <label>
            タスク{" "}
            <AppSelect
              aria-label={`タスク ${item.branch}`}
              className="bg-background border border-border"
              value={task}
              onChange={(e) => setTask(e.target.value)}
            >
              <option value="">紐付けなし</option>
              {item.task_id &&
                !item.candidate_tasks.some((c) => c.id === item.task_id) && (
                  <option value={item.task_id}>現在のタスク</option>
                )}
              {[
                ...item.candidate_tasks,
                ...(tasks.data || []).filter(
                  (t) => !item.candidate_tasks.some((c) => c.id === t.id),
                ),
              ]
                .filter(
                  (c) =>
                    c.title.toLowerCase().includes(search.toLowerCase()) ||
                    c.id === task,
                )
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.title}
                  </option>
                ))}
            </AppSelect>
          </label>
          <button
            disabled={busy}
            className={`${button} w-fit`}
            onClick={() =>
              run(() =>
                repositoriesApi.linkWork(item.repo_id, item.id!, task || null),
              )
            }
          >
            タスクを結び付ける
          </button>
          <details>
            <summary>申告を更新</summary>
            <div className="grid gap-2 mt-2">
              <label>
                担当{" "}
                <input
                  className="bg-background border border-border"
                  value={agent}
                  onChange={(e) => setAgent(e.target.value)}
                />
              </label>
              <label>
                状態{" "}
                <AppSelect
                  className="bg-background border border-border"
                  value={state}
                  onChange={(e) => setState(e.target.value as typeof state)}
                >
                  <option value="working">作業中</option>
                  <option value="implemented">実装済み</option>
                  <option value="awaiting_integration">反映待ち</option>
                </AppSelect>
              </label>
              <label>
                成果の要約{" "}
                <input
                  className="bg-background border border-border"
                  value={summary}
                  onChange={(e) => setSummary(e.target.value)}
                />
              </label>
              <label>
                検証{" "}
                <input
                  className="bg-background border border-border"
                  value={verification}
                  onChange={(e) => setVerification(e.target.value)}
                />
              </label>
              {state !== "working" && (
                <label>
                  <Checkbox checked={reviewed} onCheckedChange={setReviewed} />{" "}
                  現在の HEAD {item.sha} をレビュー済み
                </label>
              )}
              <button
                disabled={
                  busy ||
                  (state !== "working" &&
                    (!reviewed ||
                      !item.sha ||
                      !summary.trim() ||
                      !verification.trim()))
                }
                className={`${button} w-fit`}
                onClick={() =>
                  run(() =>
                    repositoriesApi.reportWork(item.repo_id, {
                      branch: item.branch!,
                      worktree: item.worktree,
                      task_id: task || null,
                      agent,
                      state,
                      summary,
                      verification,
                      reviewed_sha: item.sha,
                    }),
                  )
                }
              >
                申告を保存
              </button>
            </div>
          </details>
        </>
      )}
      {editable && (
        <ExternalClose
          busy={busy}
          close={(state, reason) =>
            run(() =>
              repositoriesApi.closeExternal(item.repo_id, item.id!, {
                state,
                reason,
              }),
            )
          }
        />
      )}
      {item.id &&
        !pending &&
        (item.state === "implemented" ||
          item.state === "awaiting_integration" ||
          item.state === "awaiting_cleanup") && (
          <button
            className={`${button} w-fit`}
            disabled={
              busy || (item.dirty === true && item.state !== "awaiting_cleanup")
            }
            onClick={() =>
              run(() =>
                repositoriesApi.externalAction(
                  item.repo_id,
                  item.id!,
                  item.state === "awaiting_cleanup" ? "cleanup" : "integrate",
                ),
              )
            }
          >
            {item.state === "awaiting_cleanup" ? "片付ける" : "反映する"}
          </button>
        )}
    </article>
  );
}
function ExternalClose({
  busy,
  close,
}: {
  busy: boolean;
  close: (
    state: "investigation_only" | "no_change_needed" | "cancelled",
    reason: string,
  ) => void;
}) {
  const [state, setState] = useState<
    "investigation_only" | "no_change_needed" | "cancelled"
  >("investigation_only");
  const [reason, setReason] = useState("");
  return (
    <details>
      <summary>変更のない終了・中止</summary>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy && reason.trim()) close(state, reason.trim());
        }}
      >
        <AppSelect
          aria-label="終了方法"
          value={state}
          onChange={(e) => setState(e.target.value as typeof state)}
        >
          <option value="investigation_only">調査のみ</option>
          <option value="no_change_needed">変更不要</option>
          <option value="cancelled">中止</option>
        </AppSelect>
        <label>
          理由{" "}
          <input
            required
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </label>
        <button disabled={busy || !reason.trim()}>終了する</button>
      </form>
    </details>
  );
}
export function ExternalWorkPanel({
  repositoryId,
  onChanged,
}: {
  repositoryId: string;
  onChanged: () => Promise<unknown>;
}) {
  const { data, error, mutate } = useSWR(
    `/apps/repositories/${encodeURIComponent(repositoryId)}/external-work`,
    () => repositoriesApi.externalWork(repositoryId),
  );
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [notice, setNotice] = useState("");
  const run = async (fn: () => Promise<unknown>) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setNotice("");
    try {
      await fn();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "操作できませんでした");
    } finally {
      try {
        await Promise.all([mutate(), onChanged()]);
      } finally {
        inFlight.current = false;
        setBusy(false);
      }
    }
  };
  return (
    <section className="mt-4 grid gap-3">
      <div className="flex gap-2">
        <h2 className="font-semibold">外の作業</h2>
        <button
          className={button}
          disabled={busy}
          onClick={() => void mutate()}
        >
          再読込
        </button>
      </div>
      {error ? (
        <p role="alert">外の作業を取得できませんでした。</p>
      ) : !data ? (
        <p>読み込み中…</p>
      ) : data.length ? (
        data.map((item, i) => (
          <WorkRow
            key={item.id || item.branch || i}
            item={item}
            busy={busy}
            run={(fn) => void run(fn)}
          />
        ))
      ) : (
        <p>外の作業はありません</p>
      )}
      {notice && <p role="alert">{notice}</p>}
    </section>
  );
}
