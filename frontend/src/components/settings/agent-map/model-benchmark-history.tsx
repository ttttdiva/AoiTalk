"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { pyFetch } from "@/components/settings/llm-model-section-types";
import type { components } from "@/lib/api-types.gen";

type History = components["schemas"]["BenchmarkHistory"];
type Detail = components["schemas"]["BenchmarkRunDetail"];
const uses: Record<string, string> = {desk:"窓口",supervisor:"統括",design:"設計",team_lead:"リーダー",lead:"共通管理",review:"レビュー",coding:"実装",worker:"作業",verify:"動作検証",light:"軽作業",aux:"補助"};
const tiers: Record<string,string> = {light:"軽量",standard:"標準",hard:"高難度"};
const calibration: Record<string,string> = {
  not_comparable:"比較対象外", insufficient_anchors:"比較用の実測アンカー不足",
  anchor_conflict:"既存基準と実測順位の不一致", anchor_no_resolution:"試験の識別力不足",
  outside_anchor_range:"比較範囲外", advisory:"採用候補（手動確認が必要）",
};
const status: Record<string,string> = {prepared:"準備済み・未計測",measured:"計測済み",excluded:"採点対象外"};
const reasons: Record<string,string> = {route_mismatch:"要求経路と実行経路が異なる",tool_activity:"外部ツール活動あり",operational_failure:"経路・利用枠などの失敗",unverified_source:"手動取込・未照合"};
const date = (value?: string | null) => value ? new Date(value).toLocaleString("ja-JP") : "—";
const labelOfUse = (use: string) => uses[use] ?? use;
const show = (value: unknown) => value === undefined ? "—" : JSON.stringify(value, null, 2);
const score = (value?: number | null) => value == null ? "未計測" : String(value);

function BenchmarkDetail({ run }: { run: Detail }) {
  const evidence = run.evidence ?? {};
  const usage = (evidence.usage ?? {}) as Record<string,unknown>;
  const token = (key: string, known: string) => typeof usage[key] === "number"
    ? (usage[known] === true ? String(usage[key]) : String(usage[key]) + "以上（未確定）") : "未計測";
  return <div className="space-y-3 border-t pt-3">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <strong>{labelOfUse(run.use)} · {run.suite_id} v{run.version}</strong>
      <span className="text-muted-foreground">{status[run.status] ?? run.status}</span>
    </div>
    <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
      <dt>独立課題の正答率</dt><dd>{run.raw_score == null ? "未計測" : run.raw_score + "%"} ({run.passed ?? "—"}/{run.total})</dd>
      <dt>実施時の台帳点</dt><dd>{score(run.baseline)}</dd>
      <dt>比較校正</dt><dd>{calibration[run.calibration.state] ?? run.calibration.state} · {run.calibration.anchor_count}件</dd>
      {run.calibration.score != null && <><dt>採用候補スコア</dt><dd>{run.calibration.score}点（{run.calibration.range?.join("〜")}点）</dd></>}
      <dt>モデル・経路</dt><dd className="break-all">{run.route.provider}/{run.route.model} {run.route.effort}</dd>
      {run.model_revision && <><dt>版（申告）</dt><dd>{run.model_revision}</dd></>}
      <dt>終了日時</dt><dd>{date(run.finished_at)}</dd>
      <dt>時間</dt><dd>{typeof evidence.duration_seconds === "number" ? evidence.duration_seconds.toFixed(1) + "秒" : "未計測"}</dd>
      <dt>入力 / 出力 token</dt><dd>{token("input_tokens","input_known")} / {token("output_tokens","output_known")}</dd>
      {run.reason && <><dt>注記</dt><dd>{reasons[run.reason] ?? run.reason}</dd></>}
    </dl>
    {Object.keys(run.tiers).length > 0 && <div className="flex flex-wrap gap-3 text-xs tabular-nums">{Object.entries(run.tiers).map(([tier,value]) => <span key={tier}>{tiers[tier] ?? tier} {value.passed}/{value.total}</span>)}</div>}
    <p className="text-xs text-muted-foreground">{run.description}</p>
    <section className="space-y-1">
      <h4 className="font-medium">同一試験の比較</h4>
      {run.peers.length ? <div className="overflow-x-auto"><table className="w-full text-xs"><thead><tr className="border-b text-left"><th>モデル・経路</th><th>正答率</th><th>実施時の台帳点</th><th>アンカー</th></tr></thead>
        <tbody>{run.peers.map(peer => <tr key={peer.id} className="border-b"><td className="py-1 break-all">{peer.route.provider}/{peer.route.model} {peer.route.effort}</td><td>{peer.raw_score}%</td><td>{score(peer.baseline)}</td><td>{peer.anchor ? "指定" : "—"}</td></tr>)}</tbody></table></div> : <p className="text-xs text-muted-foreground">同一条件の他モデルの実測はまだありません。</p>}
    </section>
    {run.result && <section className="space-y-1">
      <h4 className="font-medium">課題別の採点根拠</h4>
      {run.result.format_error && <p className="text-destructive text-xs">出力形式が不正です。</p>}
      {run.result.cases.map(item => <details key={item.id} className="border-b py-1.5">
        <summary className="cursor-pointer"><span className={item.passed ? "text-primary" : "text-destructive"}>{item.passed ? "PASS" : "FAIL"}</span> · {item.title} · {tiers[item.tier] ?? item.tier}</summary>
        <p className="my-2 text-xs whitespace-pre-wrap">{item.prompt}</p>
        <pre className="whitespace-pre-wrap break-all bg-muted p-2 text-xs">{show(item.answer)}</pre>
        <div className="space-y-1 mt-2">{item.checks.map((check,index) => <div key={index} className="text-xs border-t pt-1"><b>{check.passed ? "PASS" : "FAIL"} · {check.label}</b>{check.reason && <span> ({check.reason})</span>}<div className="break-all">期待値: {show(check.expected)}</div><div className="break-all">実測値: {show(check.actual)}</div></div>)}</div>
      </details>)}
    </section>}
    <details className="text-xs"><summary className="cursor-pointer">入力・出力・証跡ID</summary>
      <dl className="my-2 space-y-1 break-all"><dt>評価ID</dt><dd>{run.id}</dd><dt>Attempt ID</dt><dd>{String(evidence.attempt_id ?? "未照合")}</dd><dt>問題集 SHA-256</dt><dd>{run.suite_hash}</dd><dt>受領票 SHA-256</dt><dd>{run.receipt_hash ?? "—"}</dd></dl>
      <p>入力</p><pre className="whitespace-pre-wrap break-all bg-muted p-2">{run.prompt}</pre>
      <p>出力</p><pre className="whitespace-pre-wrap break-all bg-muted p-2">{run.output || "—"}</pre>
    </details>
  </div>;
}

function BenchmarkHistoryContent({ ledgerId }: { ledgerId: string }) {
  const [runId,setRunId] = useState<string | null>(null);
  const [offset,setOffset] = useState(0);
  const [reload,setReload] = useState(0);
  const key = [ledgerId,runId,offset,reload].join(":");
  const [response,setResponse] = useState<{key:string;data?:History;error?:string} | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({offset:String(offset),limit:"20"});
    if (runId) params.set("run_id",runId);
    void pyFetch<History>("/model-benchmarks/" + encodeURIComponent(ledgerId) + "?" + params.toString(),{signal:controller.signal})
      .then(data => { if (!controller.signal.aborted) setResponse({key,data}); })
      .catch(() => { if (!controller.signal.aborted) setResponse({key,error:"評価履歴を取得できませんでした。"}); });
    return () => controller.abort();
  },[ledgerId,runId,offset,key]);
  const active = response?.key === key ? response : null;
  const data = active?.data;
  if (!active) return <p role="status" className="text-muted-foreground">読み込み中…</p>;
  if (active.error) return <div role="alert" className="space-y-2"><p>{active.error}</p><Button size="sm" onClick={() => setReload(v=>v+1)}>再取得</Button></div>;
  if (!data) return null;
  return <div className="min-w-0 space-y-3">
    {!data.runs.length ? <p className="text-muted-foreground">ベンチマークは未計測です。現在の台帳点はそのまま維持されます。</p> :
      <div className="overflow-x-auto"><table className="w-full text-sm">
        <thead><tr className="border-b text-left text-xs text-muted-foreground"><th>用途・実施日時</th><th>実測 / 台帳</th><th>状態</th><th /></tr></thead>
        <tbody>{data.runs.map(run => <tr key={run.id} className="border-b">
          <td className="py-2">{labelOfUse(run.use)}<br/><span className="text-xs text-muted-foreground">{date(run.finished_at ?? run.created_at)} · v{run.version}</span></td>
          <td>{run.raw_score == null ? "—" : run.raw_score + "%"} / {score(run.baseline)}</td>
          <td>{status[run.status] ?? run.status}{run.source === "imported" && "（未照合）"}</td>
          <td><Button size="sm" variant="ghost" aria-pressed={runId===run.id} onClick={() => setRunId(runId===run.id?null:run.id)}>詳細</Button></td>
        </tr>)}</tbody>
      </table></div>}
    <div className="flex justify-between gap-2">{offset>0?<Button size="sm" variant="outline" onClick={()=>{setRunId(null);setOffset(v=>Math.max(0,v-20));}}>前の20件</Button>:<span/>}
      {data.has_more && <Button size="sm" variant="outline" onClick={()=>{setRunId(null);setOffset(v=>v+20);}}>次の20件</Button>}</div>
    {data.detail && <BenchmarkDetail run={data.detail}/>}
  </div>;
}

export function ModelBenchmarkHistory({ledgerId,label}:{ledgerId:string;label:string}) {
  const [open,setOpen]=useState(false);
  return <>
    <Button size="sm" variant="ghost" className="h-auto px-1 py-1 text-xs" onClick={()=>setOpen(true)} aria-label={label+"のベンチマーク履歴"}>ベンチマーク</Button>
    <ModelBenchmarkHistoryDialog ledgerId={ledgerId} label={label} open={open} onOpenChange={setOpen}/>
  </>;
}

/** 開閉を呼び出し側が持つ版。Popover など閉じると消える領域の外に置くために使う。 */
export function ModelBenchmarkHistoryDialog({ledgerId,label,open,onOpenChange}:{ledgerId:string;label:string;open:boolean;onOpenChange:(open:boolean)=>void}) {
  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent size="3xl">
      <DialogHeader><DialogTitle>{label} · ベンチマーク</DialogTitle>
        <DialogDescription>共通試験の実測・採点根拠・比較。既存の台帳点を自動変更しません。</DialogDescription></DialogHeader>
      {open && <BenchmarkHistoryContent key={ledgerId} ledgerId={ledgerId}/>}
    </DialogContent>
  </Dialog>;
}

