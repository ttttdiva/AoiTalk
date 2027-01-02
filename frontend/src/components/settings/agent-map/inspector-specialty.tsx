"use client";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { HelpPopover } from "@/components/ui/help-popover";
import { withBasePath } from "@/lib/base-path";
import { StatePill } from "./agent-map-status";
import { getExecutorState, specialtyMembers, type Catalog, type ExecutorState, type SpecialtyTeam, type Team } from "./agent-map-model";
import { localModelGroups } from "./inspector-executor";

/** The note on the DeepInfra member (list and map frame). */
export const SPECIALTY_PAID_NOTE = "従量課金（このチームだけ）";
export function specialtyMemberState(team: Team, specialty: SpecialtyTeam, id: string): ExecutorState {
  if (id === "local_llm") return specialty.usable.includes("local_llm") ? { key: "ready", tone: "ready", word: "使える", why: specialty.local_detail } : { key: "down", tone: "fail", word: "サーバーエラー", why: specialty.local_detail };
  const provider = team.providers.find(p => p.id === id);
  return provider ? getExecutorState(provider) : { key: "unknown", tone: "neutral", word: "未確認", why: "まだ状態を確かめていません。" };
}
export const specialtyUsable = (team: Team, specialty: SpecialtyTeam): boolean => specialtyMembers(specialty).some(([id]) => ["ready", "exhausted"].includes(specialtyMemberState(team, specialty, id).key));

export function InspectorSpecialty({ team, specialty, catalog, onChange, onOpenLedger }: { team: Team; specialty: SpecialtyTeam; catalog: Catalog | null; onChange: (value: SpecialtyTeam) => void; onOpenLedger: () => void }) {
  const local = specialty.local_route ? `${specialty.local_route.provider}/${specialty.local_route.model}` : "";
  const groups = localModelGroups(catalog);
  const members = specialtyMembers(specialty);
  return <>
    <h3>成人向け（NSFW）チーム <HelpPopover label="成人向けチーム"><p>成人向けの表現を含む仕事は、このチームの担当だけで実行し、他の担当には回しません。</p><p>DeepInfra は従量課金です。オンにすると、上の担当がすべて使えないときだけ最後に使い、このチームの外では使いません。</p></HelpPopover></h3>
    <section>
      <h4>構成員（この順に試します）</h4>
      {members.length ? <ul className="list">{members.map(([id, label], index) => <li key={id}>
        <span className="grow" title={id === "local_llm" ? specialty.local_detail : undefined}>{index + 1}. {label}{id === "deepinfra" && <><br /><span className="s">{SPECIALTY_PAID_NOTE}</span></>}</span>
        <StatePill state={specialtyMemberState(team, specialty, id)} />
      </li>)}</ul> : <p className="hint">専門チームの担当が登録されていません。</p>}
      {!specialtyUsable(team, specialty) && <div className="why fail" role="alert"><b>使える担当がありません</b>成人向けの仕事を実行できません。</div>}
      <div className="act"><button type="button" className="tb-btn" onClick={onOpenLedger}>台帳を開く</button></div>
      <div className="fld"><span>DeepInfra を最後の予備に（従量課金）</span><button type="button" role="switch" className="switch" aria-label="DeepInfra を最後の予備に使う（従量課金）" aria-checked={specialty.paid_fallback} onClick={() => onChange({ ...specialty, paid_fallback: !specialty.paid_fallback })} /></div>
      <div className="fld"><span>ローカルのモデル</span><SearchableSelect className="am-select" aria-label="成人向けのローカルのモデル" value={local} onValueChange={value => { const [provider, ...model] = value.split("/"); onChange({ ...specialty, local_route: value ? { provider, model: model.join("/") } : null }); }} groups={[{ label: "自動", options: [{ value: "", label: "「ローカル LLM / Strata」と同じ" }] }, ...(local && !groups.some(g => g.models.some(m => `${g.id}/${m.id}` === local)) ? [{ label: "現在の設定", options: [{ value: local, label: specialty.local_route?.model ?? local }] }] : []), ...groups.map(g => ({ label: `${g.label} · ローカル`, options: g.models.map(m => ({ value: `${g.id}/${m.id}`, label: m.label || m.id })) }))]} /></div>
    </section>
    <section>
      <h4>担当</h4>
      {specialty.agents.length ? <ul className="list">{specialty.agents.map(agent => <li key={agent.id}><span className="grow">{agent.name}</span><a className="linkbtn" href={withBasePath(`/operations?tab=agents&agent=${encodeURIComponent(agent.id)}&panel=role`)}>Operations で開く →</a></li>)}</ul> : <p className="hint">成人向け担当・成人向けQA担当が見つかりません。</p>}
    </section>
  </>;
}
