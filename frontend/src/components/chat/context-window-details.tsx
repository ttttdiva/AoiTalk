"use client";

import { resolveMainContextSnapshot, type ContextRequestSnapshot, type ContextSnapshot } from "@/lib/chat-api";
import { cn } from "@/lib/utils";

export function formatTokens(value?: number | null): string {
  if (value == null || !Number.isFinite(value)) return "?";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return Math.round(value).toLocaleString();
}

export function resolveContextPercentage(
  snapshot?: ContextRequestSnapshot | null,
): number | null {
  if (!snapshot) return null;
  const provided = snapshot.usage_percent ?? snapshot.percentage;
  if (provided != null) return Math.max(0, Math.min(100, provided));
  if (snapshot.input_tokens != null && snapshot.context_window_tokens) {
    return Math.max(
      0,
      Math.min(
        100,
        (snapshot.input_tokens / snapshot.context_window_tokens) * 100,
      ),
    );
  }
  return null;
}

export function measurementLabel(value?: string): string {
  return value === "measured"
    ? "実測"
    : value === "tokenizer_estimate" || value === "estimated"
      ? "推定"
      : value === "character_estimate" || value === "approximate"
        ? "概算"
        : "不明";
}

/** Measurements that carry real numbers; anything else (unknown / unset) must not show numbers. */
export function isNumericMeasurement(value?: string | null): boolean {
  return (
    value === "measured" ||
    value === "tokenizer_estimate" ||
    value === "estimated" ||
    value === "character_estimate" ||
    value === "approximate"
  );
}

export function ContextWindowDetails({
  snapshot,
  status,
}: {
  snapshot?: ContextSnapshot | null;
  status?: string;
}) {
  // A turn can contain retries, tool follow-ups, and specialist requests.
  // The persisted top-level snapshot (or an explicit `main` snapshot from a
  // newer backend) is the effective Main input.  The request series remains
  // diagnostic metadata and is never presented as a user-selectable total.
  const current = resolveMainContextSnapshot(snapshot);
  const requestCount =
    snapshot?.request_count ?? snapshot?.requests?.length ?? (current ? 1 : 0);
  const requestsOmitted = snapshot?.requests_omitted ?? 0;
  const numeric = isNumericMeasurement(current?.measurement);
  const percentage = numeric ? resolveContextPercentage(current) : null;
  const warning = percentage != null && percentage >= 80;
  const remaining =
    numeric && current
      ? current.remaining_tokens ??
        (current.context_window_tokens != null && current.input_tokens != null
          ? Math.max(0, current.context_window_tokens - current.input_tokens)
          : null)
      : null;
  const categories = (current?.components ?? current?.categories ?? []).filter(
    (item) =>
      isNumericMeasurement(item.measurement) &&
      (item.tokens != null ||
        item.preview ||
        item.status === "deferred" ||
        item.selection_reason ||
        item.duration_ms != null ||
        item.selected_chars != null),
  );
  return (
    <div className="space-y-3" data-context-window-detail="main">
          <div>
            <div className="flex items-center justify-between gap-3">
              <span className="font-medium">
                コンテキストウィンドウ <span className="text-primary">（メイン）</span>
              </span>
              {numeric ? (
                <span className="text-sm font-semibold tabular-nums">
                  {current
                    ? `${formatTokens(current.input_tokens)} / ${formatTokens(current.context_window_tokens)} (${percentage == null ? "?" : `${Math.round(percentage)}%`})`
                    : "?"}
                </span>
              ) : null}
            </div>
            {numeric ? (
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-muted">
                <div
                  className={cn(
                    "h-full rounded-full",
                    warning ? "bg-destructive" : "bg-primary",
                  )}
                  style={{ width: `${percentage ?? 0}%` }}
                />
              </div>
            ) : (
              <p className="mt-2 text-xs text-muted-foreground">計測できていません</p>
            )}
          </div>
          {current ? (
            <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
              {numeric ? (
                <>
                  <span className="text-muted-foreground">残りトークン</span>
                  <span className="text-right tabular-nums">
                    {formatTokens(remaining)}
                  </span>
                </>
              ) : null}
              <span className="text-muted-foreground">Provider</span>
              <span
                className="truncate text-right"
                title={current.provider ?? undefined}
              >
                {current.provider ?? "不明"}
              </span>
              <span className="text-muted-foreground">Model</span>
              <span
                className="truncate text-right"
                title={current.model ?? undefined}
              >
                {current.model ?? "不明"}
              </span>
              <span className="text-muted-foreground">計測</span>
              <span className="text-right">
                {measurementLabel(current.measurement)}
              </span>
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">
              {status === "loading"
                ? "取得中…"
                : "このチャットには利用できるコンテキストの記録がありません。"}
            </p>
          )}
          {(requestCount > 1 || requestsOmitted > 0 || current?.request_kind) && (
            <div className="space-y-1 border-t pt-2 text-xs" data-context-diagnostics="true">
              <div className="font-medium">計測診断</div>
              <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-muted-foreground">
                <span>メインの入力</span>
                <span className="text-right text-foreground">1件</span>
                <span>内部リクエスト履歴</span>
                <span className="text-right text-foreground">
                  {requestCount}件{requestsOmitted > 0 ? `（${requestsOmitted}件省略）` : ""}
                </span>
                {current?.request_kind && (
                  <>
                    <span>種別</span>
                    <span className="truncate text-right text-foreground" title={current.request_kind}>
                      {current.request_kind}
                    </span>
                  </>
                )}
              </div>
              <p className="text-[10px] text-muted-foreground">
                内部履歴はMainの使用量へ合算していません。
              </p>
            </div>
          )}
          {categories.length > 0 && (
            <div className="space-y-2 border-t pt-2">
              <div className="text-xs font-medium">内訳</div>
              {categories.map((item, index) => {
                const itemPercentage =
                  item.percentage ??
                  (current?.input_tokens && item.tokens != null
                    ? (item.tokens / current.input_tokens) * 100
                    : null);
                return (
                  <div
                    key={item.id ?? item.category ?? `${item.label}-${index}`}
                    className="rounded-md border bg-muted/30 p-2 text-xs"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <span className="font-medium">{item.label}</span>
                      <span className="shrink-0 tabular-nums">
                        {formatTokens(item.tokens)}
                        {itemPercentage == null
                          ? ""
                          : ` ・ ${itemPercentage.toFixed(1)}%`}
                      </span>
                    </div>
                    <div className="mt-1 flex flex-wrap gap-x-2 text-[10px] text-muted-foreground">
                      <span>{item.status ?? "active"}</span>
                      <span>{measurementLabel(item.measurement)}</span>
                      {item.source && <span>source: {item.source}</span>}
                      {item.selection_reason && (
                        <span>reason: {item.selection_reason}</span>
                      )}
                      {item.duration_ms != null && (
                        <span>{item.duration_ms.toFixed(1)}ms</span>
                      )}
                      {(item.selected_chars ?? item.size_chars) != null && (
                        <span>
                          chars: {item.selected_chars ?? item.size_chars}
                          {item.retrieved_chars != null
                            ? ` / ${item.retrieved_chars}`
                            : ""}
                        </span>
                      )}
                    </div>
                    {item.preview && (
                      <p className="mt-1 line-clamp-2 break-words text-muted-foreground">
                        {item.preview}
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
          )}
    </div>
  );
}
