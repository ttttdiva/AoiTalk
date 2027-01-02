import { executionDuration, executionTime, type WorkExecution } from "@/lib/operations-execution-api";
import type { ExecutionNode } from "./operations-execution-model";
import { HelpPopover } from "@/components/ui/help-popover";

export function OperationsExecutionDetail({ node, data }: { node: ExecutionNode; data: WorkExecution }) {
  const events = data.events.filter(event => event.run_id === node.runId);
  return <aside aria-label="選択した実行の詳細" className="min-w-0 space-y-3 rounded-md border border-border bg-card p-3">
    <header className="space-y-1 border-b border-border pb-2">
      <h3 className="font-semibold [overflow-wrap:anywhere]">{node.title}</h3>
      <div className="flex flex-wrap items-center gap-2 text-xs"><span className="rounded border border-border px-2 py-0.5 font-medium">{node.state}</span><span className="tabular-nums text-muted-foreground">{executionTime(node.activity)} / {executionDuration(node.elapsed)}</span></div>
    </header>
    {node.warning && <p role="status" className="rounded border border-warning/35 bg-warning/10 p-2 text-sm text-warning">{node.warning}</p>}
    <div className="space-y-2 rounded border border-border bg-background p-2.5 text-sm">
      <p className="text-xs font-medium text-muted-foreground">停止理由</p>
      <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{node.reason || "未記録"}</p>
      <p className="text-xs font-medium text-muted-foreground">次に進む条件</p>
      <p className="[overflow-wrap:anywhere]">{node.state === "awaiting_approval" ? "正本の画面で承認内容を確認" : "未記録。正本の画面で確認"}</p>
    </div>
    <dl className="divide-y divide-border text-xs">
      {[["所属仕事", node.workId || "未記録"], ["現在の工程 / Tool", (node.phase || "未記録") + " / " + (node.tool || "未記録")], ["Attempt", node.attempt ?? "未記録"]].map(([label,value]) => <div key={label} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)] gap-2 py-2"><dt className="text-muted-foreground">{label}</dt><dd className="[overflow-wrap:anywhere]">{value}</dd></div>)}
    </dl>
    <div className="flex items-center gap-2"><h4 className="text-sm font-medium">イベント根拠（取得済み {events.length}件）</h4><HelpPopover label="イベント根拠">親子線は委任の記録です。依存待ちの関係は未記録。Heartbeatは生存確認であり、実進捗ではありません。</HelpPopover></div>
    <ul className="max-h-64 divide-y divide-border overflow-auto rounded border border-border text-xs">{events.map(event => <li key={event.id} className="space-y-1 px-2 py-1.5 [overflow-wrap:anywhere]"><div className="flex flex-wrap justify-between gap-1"><span className="font-medium">#{event.sequence} {event.event_type}</span><time className="tabular-nums text-muted-foreground">{executionTime(event.created_at)}</time></div><p className="text-muted-foreground">{event.status || "状態未記録"} · {event.phase || "工程未記録"}</p></li>)}</ul>
    {!events.length && <p className="text-xs text-muted-foreground">この選択のイベント根拠は未取得です。</p>}
  </aside>;
}
