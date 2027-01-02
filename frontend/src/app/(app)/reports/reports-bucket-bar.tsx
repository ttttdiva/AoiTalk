import { type TimeReportBucket } from "@/lib/task-api";
import { formatSeconds } from "./reports-utils";

export function BucketBar({
  bucket,
  maxSeconds,
  onClick,
}: {
  bucket: TimeReportBucket;
  maxSeconds: number;
  onClick?: () => void;
}) {
  const pct = maxSeconds > 0 && Number.isFinite(bucket.seconds) ? Math.max(0, Math.min(100, (bucket.seconds / maxSeconds) * 100)) : 0;
  const content = (
    <div className="min-w-0 space-y-1.5 rounded border-b border-border px-2 py-2">
      <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-3 gap-y-1 text-sm">
        <div className="min-w-0">
          <span className="block truncate">{bucket.label}</span>
          {bucket.project_name && bucket.project_name !== bucket.label && (
            <span className="block truncate text-xs text-muted-foreground">
              {bucket.project_name}
            </span>
          )}
        </div>
        <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
          {formatSeconds(bucket.seconds)} ({bucket.entries}件)
        </span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-muted" role="img" aria-label={"作業時間 " + formatSeconds(bucket.seconds) + "（最大値に対し " + Math.round(pct) + "%）"}>
        <div
          className="h-full rounded-full bg-primary motion-safe:transition-[width]"
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
  if (!onClick) return content;
  return (
    <button
      type="button"
      className="w-full rounded-md text-left transition-colors hover:bg-accent/30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      onClick={onClick}
    >
      {content}
    </button>
  );
}
