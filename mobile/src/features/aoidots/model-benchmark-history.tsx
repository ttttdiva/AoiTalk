import React, { useEffect, useState } from "react";
import { ScrollView, View } from "react-native";
import { Button, Dialog, Portal, Text, useTheme } from "react-native-paper";
import { agentApi } from "../../lib/agents-api";
import type { components } from "../../types/api-types.gen";

type History = components["schemas"]["BenchmarkHistory"];
type Detail = components["schemas"]["BenchmarkRunDetail"];
const uses: Record<string,string> = {desk:"窓口",supervisor:"統括",design:"設計",team_lead:"リーダー",lead:"共通管理",review:"レビュー",coding:"実装",worker:"作業",verify:"動作検証",light:"軽作業",aux:"補助"};
const tiers: Record<string,string> = {light:"軽量",standard:"標準",hard:"高難度"};
const states: Record<string,string> = {prepared:"準備済み・未計測",measured:"計測済み",excluded:"採点対象外"};
const calibration: Record<string,string> = {not_comparable:"比較対象外",insufficient_anchors:"比較用の実測アンカー不足",anchor_conflict:"既存基準と実測順位の不一致",anchor_no_resolution:"試験の識別力不足",outside_anchor_range:"比較範囲外",advisory:"採用候補（手動確認）"};
const reasons: Record<string,string> = {route_mismatch:"要求経路と実行経路が異なる",tool_activity:"外部ツール活動あり",operational_failure:"経路・利用枠などの失敗",unverified_source:"手動取込・未照合"};
const date = (value?: string | null) => value ? new Date(value).toLocaleString("ja-JP") : "—";
const show = (value: unknown) => JSON.stringify(value, null, 2) ?? "—";

function ResultDetail({run}:{run:Detail}) {
  const theme = useTheme();
  const [expanded,setExpanded] = useState<string|null>(null);
  const usage = (run.evidence.usage ?? {}) as Record<string,unknown>;
  const token = (key:string,known:string) => typeof usage[key] === "number"
    ? String(usage[key]) + (usage[known] === true ? "" : "以上（未確定）") : "未計測";
  return <View style={{gap:8,paddingTop:8,borderTopWidth:1,borderColor:theme.colors.outlineVariant}}>
    <Text variant="titleSmall">{uses[run.use] ?? run.use} · v{run.version}</Text>
    <Text>正答率 {run.raw_score == null ? "未計測" : run.raw_score+"%"} ({run.passed??"—"}/{run.total}) / 台帳 {run.baseline??"未設定"}点</Text>
    <Text>{calibration[run.calibration.state]??run.calibration.state} · アンカー {run.calibration.anchor_count}件</Text>
    {run.calibration.score!=null && <Text>採用候補 {run.calibration.score}点（{run.calibration.range?.join("〜")}点）</Text>}
    <Text variant="bodySmall">{run.route.provider}/{run.route.model} {run.route.effort}{run.model_revision?" · "+run.model_revision:""}</Text>
    {run.reason && <Text>{reasons[run.reason]??run.reason}</Text>}
    <Text variant="bodySmall">{date(run.finished_at)} · {typeof run.evidence.duration_seconds==="number"?run.evidence.duration_seconds.toFixed(1)+"秒":"時間未計測"}</Text>
    <Text variant="bodySmall">入力 / 出力 token: {token("input_tokens","input_known")} / {token("output_tokens","output_known")}</Text>
    <Text variant="bodySmall">{Object.entries(run.tiers).map(([tier,t])=>(tiers[tier]??tier)+" "+t.passed+"/"+t.total).join(" · ")}</Text>
    <Text variant="bodySmall" style={{color:theme.colors.onSurfaceVariant}}>{run.description}</Text>
    <Text variant="titleSmall">同一試験の比較</Text>
    {run.peers.length?run.peers.map(peer=><View key={peer.id} style={{gap:2,paddingVertical:4,borderBottomWidth:1,borderColor:theme.colors.outlineVariant}}>
      <Text>{peer.route.provider}/{peer.route.model}</Text>
      <Text variant="bodySmall">正答率 {peer.raw_score}% / 台帳 {peer.baseline??"未設定"} · {peer.anchor?"アンカー":"比較モデル"}</Text>
    </View>):<Text variant="bodySmall">他モデルの比較データはまだありません。</Text>}
    {run.result && <><Text variant="titleSmall">課題別の採点根拠</Text>
      {run.result.cases.map(item=><View key={item.id} style={{gap:4}}>
        <Button compact onPress={()=>setExpanded(expanded===item.id?null:item.id)} accessibilityLabel={item.title+"の採点根拠"}>
          {item.passed?"PASS":"FAIL"} · {item.title}
        </Button>
        {expanded===item.id&&<View style={{gap:4,padding:6}}>
          <Text variant="bodySmall">{item.prompt}</Text><Text selectable variant="bodySmall">回答: {show(item.answer)}</Text>
          {item.checks.map((check,i)=><View key={i}><Text variant="labelSmall">{check.passed?"PASS":"FAIL"} · {check.label}{check.reason?" · "+check.reason:""}</Text>
            <Text selectable variant="bodySmall">期待: {show(check.expected)}</Text><Text selectable variant="bodySmall">実測: {show(check.actual)}</Text></View>)}
        </View>}
      </View>)}</>}
    <Button compact onPress={()=>setExpanded(expanded==="receipt"?null:"receipt")}>入力・出力・証跡ID</Button>
    {expanded==="receipt"&&<View style={{gap:4}}>
      <Text selectable variant="bodySmall">評価ID: {run.id}</Text>
      <Text selectable variant="bodySmall">Attempt ID: {String(run.evidence.attempt_id??"未照合")}</Text>
      <Text selectable variant="bodySmall">問題集 SHA-256: {run.suite_hash}</Text>
      <Text selectable variant="bodySmall">受領票 SHA-256: {run.receipt_hash??"—"}</Text>
      <Text selectable variant="bodySmall">入力: {run.prompt}</Text>
      <Text selectable variant="bodySmall">出力: {run.output||"—"}</Text>
    </View>}
  </View>;
}

function HistoryContent({server,ledgerId}:{server:string;ledgerId:string}) {
  const theme = useTheme();
  const [runId,setRunId] = useState<string|null>(null);
  const [offset,setOffset] = useState(0);
  const [reload,setReload] = useState(0);
  const key=[server,ledgerId,runId,offset,reload].join(":");
  const [response,setResponse]=useState<{key:string;data?:History;error?:string}|null>(null);
  useEffect(()=>{
    const controller=new AbortController();
    void agentApi.modelBenchmarkHistory(server,ledgerId,runId,offset,controller.signal)
      .then(data=>{if(!controller.signal.aborted)setResponse({key,data});})
      .catch(()=>{if(!controller.signal.aborted)setResponse({key,error:"評価履歴を取得できませんでした。"});});
    return ()=>controller.abort();
  },[server,ledgerId,runId,offset,key]);
  const active=response?.key===key?response:null;
  if(!active)return <Text>読み込み中…</Text>;
  if(active.error)return <View><Text accessibilityRole="alert">{active.error}</Text><Button onPress={()=>setReload(v=>v+1)}>再取得</Button></View>;
  const data=active.data;
  if(!data)return null;
  return <View style={{gap:8}}>
    {!data.runs.length&&<Text variant="bodySmall">ベンチマークは未計測です。現在の台帳点はそのまま維持されます。</Text>}
    {data.runs.map(run=><View key={run.id} style={{gap:4,borderBottomWidth:1,borderColor:theme.colors.outlineVariant,paddingVertical:6}}>
      <Text>{uses[run.use]??run.use} · {states[run.status]??run.status}{run.source==="imported"?"（未照合）":""}</Text>
      <Text variant="bodySmall">{date(run.finished_at??run.created_at)} · v{run.version}</Text>
      <Text>正答率 {run.raw_score==null?"—":run.raw_score+"%"} / 台帳 {run.baseline??"未設定"}</Text>
      <Button compact mode={runId===run.id?"contained-tonal":"outlined"} onPress={()=>setRunId(runId===run.id?null:run.id)}>詳細</Button>
    </View>)}
    <View style={{flexDirection:"row",justifyContent:"space-between"}}>
      {offset>0?<Button compact onPress={()=>{setOffset(v=>Math.max(0,v-20));setRunId(null);}}>前の20件</Button>:<View/>}
      {data.has_more&&<Button compact onPress={()=>{setOffset(v=>v+20);setRunId(null);}}>次の20件</Button>}
    </View>
    {data.detail&&<ResultDetail key={data.detail.id} run={data.detail}/>}
  </View>;
}

export function ModelBenchmarkHistory({server,ledgerId,label,disabled=false}:{server:string;ledgerId:string;label:string;disabled?:boolean}) {
  const [open,setOpen]=useState(false);
  return <>
    <Button compact mode="outlined" disabled={disabled} accessibilityLabel={label+"のベンチマーク履歴"} onPress={()=>setOpen(true)}>ベンチマーク</Button>
    <Portal><Dialog visible={open} onDismiss={()=>setOpen(false)}>
      <Dialog.Title>{label} · ベンチマーク</Dialog.Title>
      <Dialog.ScrollArea style={{maxHeight:480,paddingHorizontal:12}}><ScrollView>
        <Text variant="bodySmall" style={{marginBottom:8}}>実測・採点根拠・比較。台帳点の自動変更はありません。</Text>
        {open&&<HistoryContent key={server+":"+ledgerId} server={server} ledgerId={ledgerId}/>}
      </ScrollView></Dialog.ScrollArea>
      <Dialog.Actions><Button onPress={()=>setOpen(false)}>閉じる</Button></Dialog.Actions>
    </Dialog></Portal>
  </>;
}

