"use client";

import { useState } from "react";
import { AlertCircle, Check, ChevronDown, Clock3, FileText, Globe, MessageSquareText, Terminal, Wrench } from "lucide-react";
import type { ConversationEntry, ConversationReviewItem, ConversationTranscriptItem, JobAttemptTranscript } from "@/lib/jobs-api";
import { ownerJobText, stepSummaryDisplay } from "@/lib/job-display";
import { formatDuration, formatJstTime } from "./types";

type Body = { prose: string; bullets: string[]; structured: boolean };

const humanKeys = ["summary", "report", "result", "text", "message", "answer", "description", "note"] as const;
const listKeys = ["remaining", "findings", "changes", "completed", "next_steps", "steps", "files"] as const;

function plainItem(value: unknown): string {
  if (typeof value === "string") return ownerJobText(value);
  if (!value || typeof value !== "object" || Array.isArray(value)) return "";
  const record = value as Record<string, unknown>;
  return ownerJobText(record.title || record.description || record.summary || record.path || record.text);
}

/** A deterministic view of stored data, not an invented LLM summary.
 * Unknown/truncated structured payloads stay behind an explicit detail action. */
export function readableBody(raw: string | null | undefined): Body {
  const text = (raw || "").trim();
  const fenced = text.match(/^```(?:json)?\s*([\s\S]*?)\s*```$/i);
  const source = fenced?.[1] || text;
  if (/^\{\s*["}]/.test(source) || /^\[\s*["'{\[\]]/.test(source)) {
    try {
      const parsed: unknown = JSON.parse(source);
      if (Array.isArray(parsed)) {
        return { prose: "", bullets: parsed.map(plainItem).filter(Boolean), structured: true };
      }
      if (parsed && typeof parsed === "object") {
        const record = parsed as Record<string, unknown>;
        const prose = humanKeys.map((key) => plainItem(record[key])).find(Boolean) || "";
        const bullets = listKeys.flatMap((key) => Array.isArray(record[key]) ? (record[key] as unknown[]).map(plainItem).filter(Boolean) : []);
        return { prose, bullets: Array.from(new Set(bullets)), structured: true };
      }
    } catch {
      // A preview may be truncated by the API. Recover known prose fields,
      // but never paint a clipped object/list as an ordinary utterance.
      const summary = stepSummaryDisplay(source).headline;
      if (summary && summary !== source && !/^[{\[]/.test(summary)) {
        return { prose: ownerJobText(summary), bullets: [], structured: true };
      }
      return { prose: "", bullets: [], structured: true };
    }
  }
  const lines = ownerJobText(text).split("\n");
  const bullets = lines.filter((line) => /^\s*(?:[-*•]|\d+[.)])\s+/.test(line))
    .map((line) => line.replace(/^\s*(?:[-*•]|\d+[.)])\s+/, "").trim()).filter(Boolean);
  if (bullets.length) {
    const prose = lines.filter((line) => !/^\s*(?:[-*•]|\d+[.)])\s+/.test(line)).join("\n").trim();
    return { prose, bullets, structured: false };
  }
  return { prose: ownerJobText(text), bullets: [], structured: false };
}

function shorten(text: string, max: number) {
  return text.length > max ? text.slice(0, max).trimEnd() + "…" : text;
}

export function ReadableBody({ body, compact = true, verbatim = false }: { body?: string | null; compact?: boolean; verbatim?: boolean }) {
  if (!body) return null;
  if (verbatim) return <p className="min-w-0 whitespace-pre-wrap text-[13px] leading-relaxed [overflow-wrap:anywhere]">{body}</p>;
  const { prose, bullets, structured } = readableBody(body);
  const count = compact ? 3 : bullets.length;
  return (
    <div className="min-w-0 space-y-2 text-[13px] leading-relaxed [overflow-wrap:anywhere]">
      {prose ? <p className="whitespace-pre-wrap">{compact ? shorten(prose, 350) : prose}</p> : null}
      {bullets.length > 0 ? (
        <ul className="space-y-1.5 pl-0" aria-label="項目">
          {bullets.slice(0, count).map((bullet, i) => <li key={i} className="flex items-start gap-2"><span aria-hidden="true" className="mt-[0.55em] size-1.5 shrink-0 rounded-full bg-muted-foreground/60" /><span className="min-w-0">{compact ? shorten(bullet, 180) : bullet}</span></li>)}
        </ul>
      ) : null}
      {bullets.length > count ? <p className="text-xs text-muted-foreground">他 {bullets.length - count} 項目</p> : null}
      {structured && !prose && !bullets.length ? <p className="text-xs text-muted-foreground">構造化された記録です。詳細で確認できます。</p> : null}
      {!compact && structured ? <details className="rounded-md border px-2 py-1.5 text-xs text-muted-foreground"><summary className="cursor-pointer">元の記録</summary><pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap [overflow-wrap:anywhere]">{body}</pre></details> : null}
    </div>
  );
}

export function ModelIdentity({ provider, model, effort, executor, unknown = false }: {
  provider?: string | null; model?: string | null; effort?: string | null; executor?: string | null; unknown?: boolean;
}) {
  if (!provider && !model && !executor && !unknown) return null;
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-1.5 text-[11px]" aria-label="プロバイダー・モデル">
      <span className="rounded bg-muted px-1.5 py-0.5 text-muted-foreground" title="プロバイダー">{provider || "プロバイダー未記録"}</span>
      <span className="min-w-0 rounded border border-border/70 bg-background/50 px-1.5 py-0.5 font-medium [overflow-wrap:anywhere]" title="記録されたモデル">{model || "モデル未記録"}</span>
      {model === "openrouter/free" || model === "free-team" ? <span className="text-muted-foreground">ルーティング指定</span> : null}
      {effort ? <span className="text-muted-foreground" title="推論設定">{effort}</span> : null}
      {executor && executor !== provider ? <span className="text-muted-foreground" title="実行方式">{executor}</span> : null}
    </span>
  );
}

export function ReviewFindings({ entry, compact = true }: { entry: ConversationEntry; compact?: boolean }) {
  const required = (entry.items ?? []).filter((item) => item.kind !== "suggestion");
  const suggestions = (entry.items ?? []).filter((item) => item.kind === "suggestion");
  const group = (label: string, items: ConversationReviewItem[], requiredGroup: boolean) => items.length > 0 ? (
    <section className="mt-2 rounded-md border border-border/70 bg-background/40 px-2.5 py-2">
      <h4 className={requiredGroup ? "text-xs font-medium text-amber-600 dark:text-amber-400" : "text-xs font-medium text-muted-foreground"}>{label} · {items.length}件</h4>
      <ul className="mt-1.5 space-y-1.5">
        {items.slice(0, compact ? 2 : items.length).map((item, idx) => <li key={idx} className="border-l-2 border-border pl-2 text-xs leading-relaxed [overflow-wrap:anywhere]">
          {item.location ? <span className="mb-0.5 block font-mono text-[10px] text-muted-foreground">{item.location}</span> : null}
          {item.description}
          {!compact && item.basis ? <p className="mt-1 text-muted-foreground">根拠：{item.basis}</p> : null}
        </li>)}
      </ul>
      {compact && items.length > 2 ? <p className="mt-1 text-[11px] text-muted-foreground">他 {items.length - 2} 件</p> : null}
    </section>
  ) : null;
  if (!required.length && !suggestions.length) return null;
  return <div>{group("必須の修正", required, true)}{group("改善提案", suggestions, false)}</div>;
}

const TOOL_NAMES: Record<string, string> = {
  read_file: "ファイルを読む", list_directory: "フォルダを確認", search_files: "コード・ファイル検索",
  web_search: "Web検索", fetch_url: "ページ取得", write_file: "ファイルを編集",
  execute_command: "コマンド実行", run_command: "コマンド実行", apply_patch: "差分を適用",
};
type LogFilter = "all" | "message" | "operations" | "errors";
function failed(item: ConversationTranscriptItem) { return item.ok === false || (item.exit_code != null && item.exit_code !== 0) || Boolean(item.danger); }

function LogRow({ item }: { item: ConversationTranscriptItem }) {
  const isCommand = item.kind === "command";
  const isTool = item.kind === "tool";
  const operation = isCommand || isTool;
  const label = isCommand ? "コマンド実行" : isTool ? (TOOL_NAMES[item.tool || ""] || item.tool || "ツール実行") : item.kind === "message" ? "発言" : item.kind === "thinking" ? "途中記録" : "状態";
  const Icon = isCommand ? Terminal : isTool ? (item.tool?.includes("search") ? Globe : item.tool?.includes("file") ? FileText : Wrench) : item.kind === "message" ? MessageSquareText : Clock3;
  const target = isCommand ? item.command : item.target;
  const output = [item.result_head, item.result_tail && item.result_tail !== item.result_head ? item.result_tail : null].filter(Boolean).join("\n");
  return <div className="grid grid-cols-[48px_18px_minmax(0,1fr)] items-start gap-1.5 border-b border-border/50 py-2 text-xs last:border-0">
    <time className="pt-0.5 text-[10px] tabular-nums text-muted-foreground">{formatJstTime(item.at, true)}</time>
    <Icon className="mt-0.5 size-3.5 text-muted-foreground" aria-hidden="true" />
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
        <span className="font-medium">{label}</span>
        {failed(item) ? <span className="inline-flex items-center gap-1 text-destructive"><AlertCircle className="size-3" />{item.danger || (item.exit_code != null ? "終了 " + item.exit_code : "要確認")}</span> : item.ok === true || item.exit_code === 0 ? <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400"><Check className="size-3" />成功</span> : null}
        {item.duration_ms != null ? <span className="text-muted-foreground">{formatDuration(item.duration_ms)}</span> : null}
      </div>
      {target ? <p className="mt-1 line-clamp-2 font-mono text-[11px] text-muted-foreground [overflow-wrap:anywhere]">{shorten(target, 160)}</p> : null}
      {!operation && item.text ? <div className="mt-1"><ReadableBody body={item.text} /></div> : null}
      {operation && (output || item.args_text || (target && target.length > 160)) ? <details className="mt-1">
        <summary className="cursor-pointer text-[11px] text-primary">引数・出力を表示</summary>
        {target && target.length > 160 ? <pre className="mt-1 whitespace-pre-wrap text-[11px] text-muted-foreground [overflow-wrap:anywhere]">{target}</pre> : null}
        {item.args_text ? <pre className="mt-1 max-h-36 overflow-auto whitespace-pre-wrap text-[11px] text-muted-foreground [overflow-wrap:anywhere]">{item.args_text}</pre> : null}
        {output ? <pre className="mt-1 max-h-52 overflow-auto rounded bg-muted/60 p-2 whitespace-pre-wrap text-[11px] [overflow-wrap:anywhere]">{output}</pre> : null}
      </details> : null}
    </div>
  </div>;
}

export function TranscriptContent({ data, compact = true }: { data: JobAttemptTranscript; compact?: boolean }) {
  const [filter, setFilter] = useState<LogFilter>("all");
  const [showMore, setShowMore] = useState(false);
  const allItems = data.items ?? [];
  const items = allItems.filter((item) => item.kind !== "thinking");
  const operations = items.filter((item) => item.kind === "command" || item.kind === "tool");
  const messages = items.filter((item) => item.kind === "message");
  const errors = items.filter(failed);
  const filters: { id: LogFilter; label: string; count: number }[] = [
    { id: "all", label: "すべて", count: items.length },
    { id: "message", label: "発言", count: messages.length },
    { id: "operations", label: "操作", count: operations.length },
    { id: "errors", label: "要確認", count: errors.length },
  ];
  const visible = items.filter((item) => filter === "all" ? true : filter === "message" ? item.kind === "message" : filter === "operations" ? item.kind === "tool" || item.kind === "command" : failed(item));
  // Most recent recorded actions first. Older records remain expandable.
  const limit = compact && !showMore ? 12 : visible.length;
  return <div className="space-y-2" data-testid="conversation-transcript">
    <ModelIdentity {...data.attempt.route} executor={data.attempt.route.executor_label} />
    {data.source === "tail_only" ? <p className="text-[11px] text-amber-600 dark:text-amber-400">一部の記録のみ取得できています。</p> : null}
    <div className="flex flex-wrap items-center gap-1" aria-label="実行ログ絞り込み">
      {filters.map((entry) => <button type="button" key={entry.id} aria-pressed={filter === entry.id} className={filter === entry.id ? "rounded-md bg-primary/10 px-2 py-1 text-[11px] font-medium text-primary" : "rounded-md px-2 py-1 text-[11px] text-muted-foreground hover:bg-muted"} onClick={() => { setFilter(entry.id); setShowMore(false); }}>{entry.label} {entry.count}</button>)}
    </div>
    <div className="divide-y-0 rounded-md border border-border/70 bg-card px-2">
      {visible.length ? visible.slice().reverse().slice(0, limit).map((item) => <LogRow key={item.seq} item={item} />) : <p className="py-3 text-xs text-muted-foreground">該当する記録はありません。</p>}
    </div>
    {visible.length > limit || showMore && visible.length > 12 ? <button type="button" className="flex items-center gap-1 text-xs text-primary" onClick={() => setShowMore(!showMore)}><ChevronDown className="size-3.5" />{showMore ? "折り畳む" : "以前の記録を表示（" + (visible.length - limit) + "件）"}</button> : null}
    {allItems.some((item) => item.kind === "thinking") ? <p className="text-[10px] text-muted-foreground">会話や操作ではない途中記録は省略しています。</p> : null}
  </div>;
}
