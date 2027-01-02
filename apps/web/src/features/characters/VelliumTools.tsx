import { Show } from 'solid-js';
import css from './characters.module.css';

export interface CharacterTools {
  allowed: 'web_search'[];
  delegation: boolean;
  delegation_limit: number;
  min_interval_secs: number;
  delegation_budget: number;
}

export const noTools:CharacterTools = {allowed:[],delegation:false,delegation_limit:0,min_interval_secs:0,delegation_budget:0};
const ranges = {delegation_limit:[0,20],min_interval_secs:[0,7*86400],delegation_budget:[0,10_000_000]} as const;

export function validTools(value:CharacterTools|undefined) {
  if (!value) return true;
  return (Object.keys(ranges) as (keyof typeof ranges)[]).every(key=>{
    const n = value[key];
    return Number.isInteger(n) && n>=ranges[key][0] && n<=ranges[key][1];
  });
}

/** Owner allowlist for one character, shared by every conversation with it (profile layer). */
export function VelliumTools(props:{tools:CharacterTools|undefined; change:(next:CharacterTools)=>void}) {
  const value = () => props.tools ?? noTools;
  const patch = (fields:Partial<CharacterTools>) => props.change({...value(),...fields});
  const minutes = () => value().min_interval_secs / 60;
  return <div class={css.fields}>
    <h3>キャラクターが使える道具</h3>
    <label class={css.check}><input type="checkbox" checked={value().allowed.includes('web_search')}
      onChange={e=>patch({allowed:e.currentTarget.checked ? ['web_search'] : []})}/>
      Web 検索</label>
    <label class={css.check}><input type="checkbox" checked={value().delegation}
      onChange={e=>patch({delegation:e.currentTarget.checked})}/>
      エージェントへの作業依頼（毎回承認）</label>
    <Show when={value().delegation}>
      <div class={css.line}>
        <label>1日の依頼の上限（件）
          <input type="number" min="0" max="20" step="1" value={value().delegation_limit}
            onInput={e=>patch({delegation_limit:e.currentTarget.valueAsNumber})}/></label>
        <label>次の依頼までの間隔（分）
          <input type="number" min="0" max={7*1440} step="1" value={Number.isFinite(minutes()) ? minutes() : ''}
            onInput={e=>patch({min_interval_secs:Math.round(e.currentTarget.valueAsNumber*60)})}/></label>
        <label>1日のトークン予算
          <input type="number" min="0" max="10000000" step="1000" value={value().delegation_budget}
            onInput={e=>patch({delegation_budget:e.currentTarget.valueAsNumber})}/></label>
      </div>
      <Show when={value().delegation_limit===0 || value().delegation_budget===0}>
        <p class="muted">依頼停止中</p>
      </Show>
    </Show>
    <Show when={!validTools(value())}>
      <p role="alert">入力範囲を確認してください。上限は0〜20件、間隔は0〜7日、予算は0〜1000万の整数です。</p>
    </Show>
  </div>;
}
