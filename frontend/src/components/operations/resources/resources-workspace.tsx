"use client";
import { useEffect, useRef, useState } from "react";
import useSWR from "swr";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { resourcesApi, type Hold, type Resource } from "@/lib/resources-api";
import {
  duration,
  resourceEnds,
  resourceKinds,
  time,
} from "@/lib/resource-display";
import {
  Holder,
  Job,
  Pill,
  Queue,
  ResourceCard,
  StepName,
  safeResourceText,
} from "./resource-card";
import "./resources.css";

function Detail({
  resource,
  now,
  onClose,
  onChanged,
}: {
  resource: Resource;
  now: number;
  onClose: () => void;
  onChanged: () => void;
}) {
  const admin = useIsAdmin();
  const history = useSWR(
    ["resource-history", resource.id],
    ([, id]) => resourcesApi.history(id),
    {
      refreshInterval: 5000,
      refreshWhenHidden: false,
      shouldRetryOnError: false,
    },
  );
  const [confirm, setConfirm] = useState<Hold | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const operations = useRef<Record<string, string>>({});
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  async function release() {
    if (!confirm || busy) return;
    const key = operations.current[confirm.hold_id] ?? crypto.randomUUID();
    operations.current[confirm.hold_id] = key;
    setBusy(true);
    setMessage("");
    try {
      const result = await resourcesApi.forceRelease(resource.id, confirm.hold_id, key);
      if (!alive.current) return;
      delete operations.current[confirm.hold_id];
      setConfirm(null);
      setMessage(result.state === "released" ? "返却しました。" : "返却を受け付けました。実際の使用終了を確認中です。");
      onChanged();
      void history.mutate();
    } catch {
      if (alive.current)
        setMessage("返却に失敗しました。状態を確認して再試行してください。");
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  const from = now - 24 * 3600000;
  return (
    <aside className="res-detail" aria-label="資源の詳細">
      <button className="res-back" onClick={onClose}>
        ← 一覧に戻る
      </button>
      <div className="res-detail-head">
        <span className="res-badge">{resourceKinds[resource.kind]}</span>{" "}
        <Pill state={resource.state} />
        <button onClick={onClose} aria-label="詳細を閉じる">
          ×
        </button>
      </div>
      <h2>{resource.name}</h2>
      <p className="res-muted">{safeResourceText(resource.subtitle)}</p>
      <h3>いまの占有</h3>
      {resource.holders.length ? (
        resource.holders.map((h) => (
          <div key={h.hold_id}>
            <Holder hold={h} now={now} />
            <dl className="res-meta">
              <dt>取得時刻</dt>
              <dd>{time(h.acquired_at)}</dd>
              <dt>最後の応答</dt>
              <dd>
                {time(h.last_heartbeat_at)}（{duration((now - Date.parse(h.last_heartbeat_at)) / 1000)}前）
              </dd>
              <dt>区間</dt>
              <dd>
                {h.span === "session"
                  ? "区間を通しで保持（連続した画面操作）"
                  : "工程の間だけ"}
              </dd>
            </dl>
            {admin === true && (
              <button
                className="res-action"
                onClick={() => {
                  setMessage("");
                  setConfirm(h);
                }}
              >
                強制的に返す…
              </button>
            )}
          </div>
        ))
      ) : (
        <p className="res-muted">空いています。</p>
      )}
      {admin === false && (
        <p className="res-muted">強制返却には管理者権限が必要です。</p>
      )}
      {message && (
        <p role="status" className="res-warning">
          {message}
        </p>
      )}
      <h3>待ち行列（自動で順番に渡します）</h3>
      <Queue queue={resource.queue} now={now} />
      <h3>直近の利用（24 時間）</h3>
      {history.error ? (
        <p role="alert">
          履歴を取得できませんでした。{" "}
          <button onClick={() => void history.mutate()}>再試行</button>
        </p>
      ) : !history.data ? (
        <p>読み込み中…</p>
      ) : history.data.length === 0 ? (
        <p className="res-muted">記録はありません。</p>
      ) : (
        <>
          <div className="res-timeline" aria-label="直近24時間の利用">
            <span>24時間前</span>
            <span>いま</span>
            {history.data.map((h, i) => {
              const start = Math.max(from, Date.parse(h.acquired_at));
              const end = Math.min(
                now,
                h.released_at ? Date.parse(h.released_at) : now,
              );
              return Number.isFinite(start) && end > start ? (
                <i
                  key={`${h.hold_id}-${i}`}
                  title={`${h.holder.name} ${h.step?.title ?? ""}`}
                  style={{
                    left: `${((start - from) / (now - from)) * 100}%`,
                    width: `${Math.max(0.3, ((end - start) / (now - from)) * 100)}%`,
                  }}
                />
              ) : null;
            })}
          </div>
          <table>
            <thead>
              <tr>
                <th>開始</th>
                <th>終了</th>
                <th>利用者・工程</th>
                <th>保持・終わり方</th>
              </tr>
            </thead>
            <tbody>
              {history.data.map((h, i) => (
                <tr key={`${h.hold_id}-${i}`}>
                  <td>{time(h.acquired_at)}</td>
                  <td>{h.released_at ? time(h.released_at) : "—"}</td>
                  <td>
                    {h.holder.name} {h.holder.kind === "external" && "（外部）"}
                    <br />
                    <Job job={h.job} />
                    <br />
                    <StepName step={h.step} />
                  </td>
                  <td>
                    {duration(h.held_seconds)}
                    <br />
                    {h.released_at ? `返却済 · ${resourceEnds[h.end]}` : ((h.end as string) === "confirming" ? resourceEnds.confirming : "使用中")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {confirm && (
        <div className="res-dialog-backdrop">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="res-confirm-title"
            className="res-dialog"
          >
            <h3 id="res-confirm-title">占有を強制的に返しますか？</h3>
            <p>
              {resource.name}: {confirm.holder.name} の「
              {confirm.job?.title ?? "仕事に属さない処理"}」の{" "}
              <StepName step={confirm.step} />
            </p>
            <p>
              実際の使用終了を確認中は待ち行列へ渡しません。工程の再試行の可否は実行状態によります。
            </p>
            {message && <p role="alert">{message}</p>}
            <div>
              <button
                disabled={busy}
                onClick={() => {
                  setConfirm(null);
                }}
              >
                やめる
              </button>
              <button
                className="res-action"
                disabled={busy}
                onClick={() => void release()}
              >
                {busy ? "返却を確認中…" : "強制的に返す"}
              </button>
            </div>
          </div>
        </div>
      )}
    </aside>
  );
}
export function ResourcesWorkspace({
  requestedId,
  requestedKind = null,
}: {
  requestedId: string | null;
  requestedKind?: string | null;
}) {
  const [selected, setSelected] = useState<string | null | undefined>(requestedId ?? undefined);
  const [seen, setSeen] = useState(`${requestedId ?? ""}|${requestedKind ?? ""}`);
  const queryKey = `${requestedId ?? ""}|${requestedKind ?? ""}`;
  if (seen !== queryKey) {
    setSeen(queryKey);
    setSelected(requestedId ?? undefined);
  }
  const list = useSWR("shared-resources", resourcesApi.list, {
    refreshInterval: 5000,
    refreshWhenHidden: false,
    shouldRetryOnError: false,
  });
  const selectedId = selected === undefined ? list.data?.resources.find((r) => r.kind === requestedKind)?.id : selected;
  const resource = list.data?.resources.find((r) => r.id === selectedId);
  return (
    <div className="resources-workspace">
      <div className="res-list">
        <header>
          <h1>共有リソース</h1>
          <div>
            <span className="res-muted">自動更新 5 秒</span>{" "}
            <button onClick={() => void list.mutate()}>更新</button>
          </div>
        </header>
        {list.data && (
          <p className="res-summary">
            使用中 {list.data.summary.in_use} · 空き {list.data.summary.free} ·
            待っている仕事 {list.data.summary.waiting} · 止まっている占有{" "}
            {list.data.summary.stale} · {time(list.data.generated_at)} 時点
          </p>
        )}
        {list.error && (
          <p role="alert">
            共有リソースを取得できませんでした。{" "}
            <button onClick={() => void list.mutate()}>再試行</button>
          </p>
        )}
        {!list.data && !list.error && <p>読み込み中…</p>}
        {list.data && !list.data.resources.length && (
          <p>共有リソースはありません。</p>
        )}
        {selected && list.data && !resource && (
          <p role="status">指定された資源は見つかりません。</p>
        )}
        {(Object.keys(resourceKinds) as Resource["kind"][]).map((kind) => {
          const items =
            list.data?.resources.filter((r) => r.kind === kind) ?? [];
          return items.length ? (
            <section key={kind}>
              <h2>
                {resourceKinds[kind]} · {items.length}
              </h2>
              <div className="res-grid">
                {items.map((r) => (
                  <ResourceCard
                    key={r.id}
                    resource={r}
                    now={Date.parse(list.data!.generated_at)}
                    selected={r.id === selectedId}
                    onSelect={() => setSelected(r.id)}
                  />
                ))}
              </div>
            </section>
          ) : null;
        })}
      </div>
      {resource && (
        <Detail
          key={resource.id}
          resource={resource}
          now={Date.parse(list.data!.generated_at)}
          onClose={() => setSelected(null)}
          onChanged={() => void list.mutate()}
        />
      )}
    </div>
  );
}
