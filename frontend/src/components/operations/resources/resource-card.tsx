"use client";
import Link from "next/link";
import { Gauge, StatePill } from "@/components/settings/agent-map/agent-map-status";
import type { Hold, QueueItem, Resource } from "@/lib/resources-api";
import {
  duration,
  gb,
  resourceReasons,
  resourceStates,
  time,
} from "@/lib/resource-display";

/** 測った使用量は小数になる（0.0999…）。表示は小数第 1 位まで。 */
function formatSlots(value: number): string {
  return Number.isInteger(value) ? String(value) : String(Math.round(value * 10) / 10);
}

export function safeResourceText(value: string) {
  return value.replace(/(?:user:)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, "利用者");
}
export function Pill({ state }: { state: Resource["state"] }) {
  const variants = {
    free: { key: "ready", tone: "ready" },
    in_use: { key: "ready", tone: "active" },
    full: { key: "exhausted", tone: "attn" },
    stale: { key: "down", tone: "fail" },
    offline: { key: "notcfg", tone: "neutral" },
  } as const;
  return <StatePill state={{ ...variants[state], word: resourceStates[state] }} />;
}
export function Job({ job }: { job: Hold["job"] }) {
  return job ? (
    <Link href={`/operations?tab=work&job_id=${encodeURIComponent(job.id)}`}>
      {job.title}
    </Link>
  ) : (
    <>—</>
  );
}
export function StepName({ step }: { step: Hold["step"] }) {
  return <>{step ? `工程 ${step.index}/${step.count} ${step.title}` : "—"}</>;
}
export function Holder({ hold, now }: { hold: Hold; now: number }) {
  return (
    <div className="res-hold">
      <div>
        <strong>{hold.holder.name}</strong>{" "}
        {hold.holder.kind === "external" && (
          <span className="res-badge">
            外部
            {hold.holder.external_label
              ? ` · ${hold.holder.external_label}`
              : ""}
          </span>
        )}{" "}
        {hold.span === "session" && (
          <span className="res-badge">区間を通しで保持</span>
        )}
      </div>
      <dl>
        <dt>対象</dt>
        <dd>
          <Job job={hold.job} /> {hold.task && <>· Task「{hold.task.title}」</>}
        </dd>
        <dt>工程</dt>
        <dd>
          <StepName step={hold.step} />
        </dd>
        {hold.uses && (
          <>
            <dt>使う量</dt>
            <dd>
              {hold.uses.slots != null && `演算 ${formatSlots(hold.uses.slots)} 枠`}{" "}
              {hold.uses.vram_mb != null && `VRAM ${gb(hold.uses.vram_mb)}`}
            </dd>
          </>
        )}
        <dt>保持</dt>
        <dd>
          {duration((now - Date.parse(hold.acquired_at)) / 1000)}{" "}
          {hold.max_hold_seconds != null && (
            <>
              <Gauge percent={hold.max_hold_seconds > 0 ? ((now - Date.parse(hold.acquired_at)) / 1000 / hold.max_hold_seconds) * 100 : null} width={72} label="保持上限に対する経過" />{" "}
              上限 {duration(hold.max_hold_seconds)}
            </>
          )}
        </dd>
      </dl>
      {hold.stale && (
        <p className="res-warning">
          ■{" "}
          {hold.stale_reason ||
            "応答がありません。作業が止まっている可能性があります"}
        </p>
      )}
    </div>
  );
}
export function Queue({ queue, now }: { queue: QueueItem[]; now: number }) {
  return queue.length ? (
    <div className="res-queue">
      <h4>待っている {queue.length}</h4>
      <ol>
        {queue.map((q) => (
          <li key={`${q.position}-${q.waiter.id}`}>
            <span>{q.position}.</span>
            <span>
              <b>{q.waiter.name}</b>{" "}
              {q.waiter.kind === "external" && (
                <span className="res-badge">外部</span>
              )}{" "}
              {q.aged_priority && (
                <span className="res-badge attention">
                  長く待っているため次に優先
                </span>
              )}
              <small>
                <Job job={q.job} /> · <StepName step={q.step} />
              </small>
            </span>
            <span>{duration((now - Date.parse(q.requested_at)) / 1000)}</span>
            <span className="res-reason">
              {q.reason_text || resourceReasons[q.reason_code]}
            </span>
          </li>
        ))}
      </ol>
    </div>
  ) : (
    <p className="res-muted">待っている仕事はありません。</p>
  );
}
export function ResourceCard({
  resource: r,
  selected,
  onSelect,
  now,
}: {
  resource: Resource;
  now: number;
  selected: boolean;
  onSelect: () => void;
}) {
  const c = r.capacity;
  return (
    <article
      className={`res-card ${selected ? "selected" : ""} ${r.state === "stale" ? "stale" : ""}`}
    >
      <button
        className="res-card-head"
        onClick={onSelect}
        aria-pressed={selected}
      >
        <span>
          <strong>{r.name}</strong> <small>{safeResourceText(r.subtitle)}</small>
        </span>
        <Pill state={r.state} />
      </button>
      {r.state === "free" && !r.holders.length && !r.queue.length ? (
        <p className="res-muted">
          {r.last_used
            ? `最後の利用 ${time(r.last_used.ended_at)} · ${safeResourceText(r.last_used.holder_name) || "利用者"}`
            : "利用履歴なし"}
        </p>
      ) : (
        <>
          {c && (
            <div className="res-cap">
              <div>
                演算 <Gauge percent={c.slots_used == null || !c.slots_total ? null : c.slots_used / c.slots_total * 100} width={72} label={c.slots_used == null ? "演算は未測定" : "演算の使用量"} />{" "}
                {c.slots_used == null ? "未測定" : formatSlots(c.slots_used)} / {c.slots_total} 使用
              </div>
              {c.vram_total_mb != null && c.vram_total_mb > 0 && (
                <>
                  <div>
                    VRAM{" "}
                    {c.vram_used_mb == null ? "未測定" : gb(c.vram_used_mb)} /{" "}
                    {gb(c.vram_total_mb)}
                  </div>
                  <div
                    className="res-vram"
                    role="img"
                    aria-label={`VRAM ${c.vram_used_mb == null ? "未測定" : gb(c.vram_used_mb)} / ${gb(c.vram_total_mb)}`}
                  >
                    {c.vram_parts.map((p, i) => (
                      <span
                        key={`${p.label}-${i}`}
                        className={p.kind}
                        style={{
                          width: `${Math.max(0, Math.min(100, (p.mb / c.vram_total_mb!) * 100))}%`,
                        }}
                      />
                    ))}
                  </div>
                  <div className="res-muted">
                    {c.vram_parts.map((p, i) => (
                      <span key={i}>
                        {p.label} {gb(p.mb)}
                        {p.kind === "model_resident" ? " 常駐" : ""}
                        {p.reusable ? "・再利用" : ""} ·{" "}
                      </span>
                    ))}
                    空き{" "}
                    {c.vram_used_mb == null
                      ? "未測定"
                      : gb(Math.max(0, c.vram_total_mb - c.vram_used_mb))}
                  </div>
                </>
              )}
            </div>
          )}
          {r.holders.map((h, i) => (
            <Holder key={`${h.hold_id}-${i}`} hold={h} now={now} />
          ))}
          <Queue queue={r.queue} now={now} />
        </>
      )}
    </article>
  );
}
