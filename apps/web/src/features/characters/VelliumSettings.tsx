import { For, Show } from 'solid-js';
import { dateTime } from '../../shell/Read';
import { VelliumPrompts, type Prompts } from './VelliumPrompts';
import css from './characters.module.css';
import style from './VelliumSettings.module.css';

const functions = {personality:'人格',memory:'記憶',emotions:'感情',relationships:'関係',beliefs:'信念',
  goals:'目標',reflection:'振り返り',development:'成長'};
const layers = {engine:'エンジン',profile:'キャラクター',session:'この会話'};
const modes = {lightweight:'軽量',balanced:'標準',advanced:'詳細'};
type Mode = keyof typeof modes;
type Layer = keyof typeof layers;
type Part = keyof typeof functions;
interface Gate {enabled:boolean; subsystems:Partial<Record<Part,boolean>>}
export interface Settings extends Prompts {
  chatMode:'rp'|'light_rp'|'pure_chat';
  engine:Gate & {mode:Mode; enableForNewChats?:boolean; runInLightRp:boolean; analysisEveryTurns?:number;
    reflectionEveryMessages:number; contextTokenBudget:number; retrievalTopK:number;
    realTimeDecay?:boolean; preAnalysisTimeoutMs?:number; analysisMaxTokens?:number};
  session:Gate & {mode:Mode|null; lightRp:boolean|null};
  profile:Gate & {inertia:number};
}
interface Policy {
  enabled:boolean; present:boolean; development_enabled:boolean; vellium?:Settings;
}
export const defaults:Settings = {
  chatMode:'rp',
  engine:{enabled:true,subsystems:{},mode:'balanced',enableForNewChats:true,runInLightRp:false,analysisEveryTurns:0,
    reflectionEveryMessages:0,contextTokenBudget:700,retrievalTopK:6},
  session:{enabled:true,subsystems:{},mode:null,lightRp:null},
  profile:{enabled:true,subsystems:{},inertia:0.35},
};
const layerKeys = Object.keys(layers) as Layer[];
const partKeys = Object.keys(functions) as Part[];
const limits = {contextTokenBudget:[120,4000,'背景文の上限（トークン）'],retrievalTopK:[1,20,'検索する記憶の件数'],
  analysisEveryTurns:[0,20,'分析の間隔（応答数）'],
  reflectionEveryMessages:[0,500,'振り返りの間隔（発言数）'],
  preAnalysisTimeoutMs:[1000,60000,'返事の前に気持ちを見積もる時間の上限（ミリ秒、詳細モード）'],
  analysisMaxTokens:[256,8000,'分析の出力の上限（トークン）']} as const;
const unset:Partial<Record<keyof typeof limits,number>> = {analysisEveryTurns:0,preAnalysisTimeoutMs:8000,analysisMaxTokens:1400};
const optional = (key:keyof typeof limits, value:Settings) => value.engine[key] ?? unset[key] ?? NaN;

export function validSettings(value:Settings|undefined) {
  if (!value) return true;
  return value.profile.inertia>=0 && value.profile.inertia<=1 &&
    (Object.keys(limits) as (keyof typeof limits)[]).every(key=>{
      const n = optional(key,value);
      return Number.isInteger(n) && n>=limits[key][0] && n<=limits[key][1];
    });
}

export function active(policy:Policy) {
  const value = policy.vellium ?? defaults;
  return policy.enabled && value.engine.enabled && value.session.enabled && value.chatMode!=='pure_chat' &&
    (value.chatMode!=='light_rp' || (value.session.lightRp ?? value.engine.runInLightRp));
}

export function allowed(policy:Policy,part:Part):boolean {
  const value = policy.vellium ?? defaults;
  return active(policy) && policy.present && value.profile.enabled &&
    layerKeys.every(layer=>value[layer].subsystems[part]!==false) &&
    (part!=='development' || policy.development_enabled) &&
    (!['development','reflection'].includes(part) || allowed(policy,'memory'));
}

export function canAnalyze(policy:Policy) {
  return partKeys.some(part=>part!=='personality' && allowed(policy,part));
}

export function VelliumSettings(props:{policy:Policy; change:(next:Settings)=>void}) {
  const value = () => props.policy.vellium ?? defaults;
  function patch<K extends Layer>(layer:K,fields:Partial<Settings[K]>) {
    const previous = value();
    props.change({...previous,[layer]:{...previous[layer],...fields}});
  }
  function switchGate(layer:Layer,part:Part|undefined,checked:boolean) {
    const current = value()[layer];
    if (part) patch(layer,{subsystems:{...current.subsystems,[part]:checked}});
    else patch(layer,{enabled:checked});
  }
  return <div class={css.fields}>
    <h3>Vellium の動作</h3>
    <div class={css.line}>
      <label>会話の種類<select value={value().chatMode} onChange={e=>props.change({...value(),chatMode:e.currentTarget.value as Settings['chatMode']})}>
        <option value="rp">ロールプレイ</option>
        <option value="light_rp">軽いロールプレイ</option>
        <option value="pure_chat">通常の会話（状態処理なし）</option>
      </select></label>
      <label>動作モード<select value={value().engine.mode} onChange={e=>patch('engine',{mode:e.currentTarget.value as Mode})}>
        <For each={Object.entries(modes)}>{([key,name])=><option value={key} selected={value().engine.mode===key}>{name}</option>}</For>
      </select></label>
      <label>この会話の動作モード<select value={value().session.mode ?? ''} onChange={e=>patch('session',{mode:(e.currentTarget.value || null) as Mode|null})}>
        <option value="">エンジンに従う</option>
        <For each={Object.entries(modes)}>{([key,name])=><option value={key} selected={value().session.mode===key}>{name}</option>}</For>
      </select></label>
    </div>
    <label class={css.check}><input type="checkbox" checked={value().engine.enableForNewChats ?? true}
      onChange={e=>patch('engine',{enableForNewChats:e.currentTarget.checked})}/>ロールプレイの会話で最初から有効にする</label>
    <label class={css.check}><input type="checkbox" checked={value().engine.runInLightRp}
      onChange={e=>patch('engine',{runInLightRp:e.currentTarget.checked})}/>軽いロールプレイでも動かす</label>
    <label class={css.check}><input type="checkbox" checked={value().engine.realTimeDecay ?? false}
      onChange={e=>patch('engine',{realTimeDecay:e.currentTarget.checked})}/>会話をしていない実際の時間でも感情を落ち着かせる</label>
    <label>この会話での軽いロールプレイ
      <select value={String(value().session.lightRp ?? '')} onChange={e=>patch('session',{
        lightRp:e.currentTarget.value==='' ? null : e.currentTarget.value==='true',
      })}>
        <option value="">エンジンに従う</option><option value="true">有効</option><option value="false">無効</option>
      </select>
    </label>
    <div class={css.line}>
      <For each={Object.keys(limits) as (keyof typeof limits)[]}>{key=>
        <label>{limits[key][2]}
          <input type="number" min={limits[key][0]} max={limits[key][1]} step="1"
            value={Number.isFinite(optional(key,value())) ? optional(key,value()) : ''}
            onInput={e=>patch('engine',{[key]:e.currentTarget.valueAsNumber})}/>
        </label>}
      </For>
      <label>感情の慣性（0〜1）<input type="number" min="0" max="1" step="any"
        value={Number.isFinite(value().profile.inertia) ? value().profile.inertia : ''}
        onInput={e=>patch('profile',{inertia:e.currentTarget.valueAsNumber})}/></label>
    </div>
    <Show when={!validSettings(value())}><p role="alert">入力範囲を確認してください。背景文は120〜4000、検索件数は1〜20、分析は0〜20、振り返りは0〜500、見積もりは1000〜60000、分析の出力は256〜8000の整数、慣性は0〜1です。</p></Show>
    <div class={style.scroll}>
      <table class={style.matrix}>
        <caption>機能ごとの設定</caption>
        <thead><tr><th scope="col">機能</th>
          <For each={layerKeys}>{layer=><th scope="col">{layers[layer]}</th>}</For>
          <th scope="col">適用時</th>
        </tr></thead>
        <tbody>
          <tr><th scope="row">有効化</th>
            <For each={layerKeys}>{layer=><td>
              <input type="checkbox" aria-label={layers[layer]+'を有効化'} checked={value()[layer].enabled}
                onChange={e=>switchGate(layer,undefined,e.currentTarget.checked)}/>
            </td>}</For>
            <td>{active(props.policy) && value().profile.enabled && props.policy.present ? '有効':'停止'}</td>
          </tr>
          <For each={partKeys}>{part=><tr>
            <th scope="row">{functions[part]}</th>
            <For each={layerKeys}>{layer=><td>
              <input type="checkbox" aria-label={layers[layer]+'の'+functions[part]} checked={value()[layer].subsystems[part]!==false}
                onChange={e=>switchGate(layer,part,e.currentTarget.checked)}/>
            </td>}</For>
            <td>{allowed(props.policy,part)?'有効':'停止'}</td>
          </tr>}</For>
        </tbody>
      </table>
    </div>
    <VelliumPrompts value={value()} change={fields=>props.change({...value(),...fields})}/>
  </div>;
}

type Run = {kind:string;status:string;message_id?:string;started_at?:string|null;duration_ms?:number|null};
type Retrieval = {messageId?:string;characterId?:string;createdAt?:string|null;usedTokens?:number;budget?:number;
  memories?:unknown[];skipped?:unknown[];timings?:{totalMs?:number|null}};
export interface History { runs?:Run[]; retrievals?:Retrieval[] }
const kinds:Record<string,string> = {analysis:'分析',reflection:'振り返り',development:'成長',consolidation:'記憶の統合'};
const states:Record<string,string> = {running:'実行中',done:'完了',failed:'失敗',skipped:'見送り'};
const when = (date?:string|null) => dateTime(date)==='—' ? '時刻不明' : dateTime(date);
const duration = (ms?:number|null) => typeof ms==='number' && Number.isFinite(ms) && ms>=0 ? ms+' ms':'所要時間不明';
export function VelliumHistory(props:{history:History; character:string; open:(message:string)=>void}) {
  const traces = () => props.history.retrievals?.filter(row=>row.characterId===props.character);
  return <section class={css.fields} aria-label="この会話の処理履歴">
    <details>
      <summary>分析の実行履歴</summary>
      <For each={props.history.runs} fallback={<p>実行記録はありません。</p>}>{row=><div class={css.memory}>
        <p>{when(row.started_at)}　{kinds[row.kind] ?? '種類不明'}　{states[row.status] ?? '状態不明'}　{duration(row.duration_ms)}</p>
        <Show when={row.message_id}>{id=><button type="button" onClick={()=>props.open(id())}>分析した発言を確認</button>}</Show>
      </div>}</For>
    </details>
    <details>
      <summary>応答時の記憶検索</summary>
      <For each={traces()} fallback={<p>検索記録はありません。</p>}>{row=><div class={css.memory}>
        <p>{when(row.createdAt)}　{duration(row.timings?.totalMs)}</p>
        <p>採用 {row.memories?.length ?? '不明'}件　見送り {row.skipped?.length ?? '不明'}件　使用 {row.usedTokens ?? '不明'} / {row.budget ?? '不明'} トークン</p>
        <Show when={row.messageId}>{id=><button type="button" onClick={()=>props.open(id())}>応答を確認</button>}</Show>
      </div>}</For>
    </details>
  </section>;
}
