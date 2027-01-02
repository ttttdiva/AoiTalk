import { createMemo, For, Show } from 'solid-js';
import type { components } from '../../openapi';
import css from './MemoryGraph.module.css';

type Schema = components['schemas'];
export type Reference = Schema['MemorySelectionItem'] | Schema['MemoryToolReference'];
type Action = (item:Reference, from:HTMLButtonElement) => void;

export const memoryScope = {global:'全体',user:'個人',project:'プロジェクト',task:'タスク',session:'会話'};
export function scopeLabel(item:Reference) {
  if ('memory_id' in item) return memoryScope[item.scope];
  return item.kind === 'conversation' ? '過去会話' : '記憶';
}

export function referenceKey(item:Reference) {
  return 'memory_id' in item ? 'memory/'+item.memory_id : 'tool/'+item.ref_key;
}

export function scoreLabel(item:Reference) {
  if ('memory_id' in item) return [
    item.weighted_score != null && '選択重み '+item.weighted_score.toFixed(3),
    item.semantic_score != null && '類似度 '+item.semantic_score.toFixed(3),
    item.jev_relevance != null && '関連度 '+item.jev_relevance.toFixed(2),
  ].filter(Boolean).join(' · ');
  return item.score == null ? 'スコアの観測なし' :
    (item.score_kind === 'semantic_relevance' ? '意味検索 ' : '記憶検索 ')+item.score.toFixed(3);
}

// Use native buttons for focus and pointer semantics. Consume the key here so
// IME confirmation, held keys and the browser's synthesized click never double-open.
export function referenceKeyDown(event:KeyboardEvent & {currentTarget:HTMLButtonElement},item:Reference,open:Action) {
  if (event.key !== 'Enter' && event.key !== ' ' && event.keyCode !== 229) return;
  if (event.defaultPrevented) return;
  event.preventDefault();
  event.stopPropagation();
  if (event.isComposing || event.keyCode === 229 || event.repeat || event.altKey || event.ctrlKey ||
      event.metaKey || event.shiftKey) return;
  open(item,event.currentTarget);
}

export function MemoryGraph(props:{
  data:Schema['MemorySelectionResponse']; tools:boolean; switch:(tools:boolean)=>void;
  open:Action; current:string|undefined;
}) {
  const auto = createMemo(() => props.data.observation?.items ?? []);
  const searched = createMemo(() => props.data.tool_recall?.items ?? []);
  const rows = createMemo<Reference[]>(() => props.tools ? searched() : auto());
  const complete = createMemo(() => props.data.observation?.stages?.context_budget?.status === 'completed');
  const status = (item:Reference) => 'memory_id' in item ?
    item.selected ? '文脈に採用' : complete() ? '採用せず' : '判断未確定' : '検索で取得';
  const titles = () => props.tools ? ['検索要求','取得結果','実検索','参照元'] : ['問い合わせ','記憶の候補','採用判断','記憶原本'];
  const height = () => Math.max(3,rows().length) * 52;
  const y = (index:number) => height()/2 + (index-(rows().length-1)/2)*52;
  return <section class={css.graph} aria-label="記憶の関係図">
    <div class={css.tabs} role="group" aria-label="記憶の取得経路">
      <button aria-pressed={!props.tools?'true':'false'} onClick={() => props.switch(false)}>自動記憶　{auto().length}</button>
      <button aria-pressed={props.tools?'true':'false'} onClick={() => props.switch(true)}>実検索　{searched().length}</button>
    </div>
    <div class={css.scroller} tabindex="0" role="region" aria-label="原本への経路">
      <div class={css.canvas} style={{'--plot':height()+'px'}}>
        <div class={css.headers}><For each={titles()}>{name => <span>{name}</span>}</For></div>
        <div class={css.plot}>
          <Show when={rows().length} fallback={<p class={css.empty}>{
            props.tools ? 'この応答で参照できる検索結果はありません。' : '表示可能な候補はありません。'}</p>}>
            <svg class={css.lines} aria-hidden="true" viewBox={'0 0 1000 '+height()} preserveAspectRatio="none">
              <For each={rows()}>{(item,index) =>
                <path class={css.curve} data-muted={'memory_id' in item && !item.selected && complete() ? 'true':undefined}
                  d={'M91 '+height()/2+' C204 '+height()/2+', 210 '+y(index())+', 357 '+y(index())+' H920'}/>}
              </For>
            </svg>
            <div class={css.origin}><span aria-hidden="true">···</span>{props.tools?'実行済み検索':'今回の送信'}</div>
            <For each={rows()} keyed={referenceKey}>{(entry,index) => {
              const active = () => props.current === referenceKey(entry());
              const rank = () => {
                const item = entry();
                return 'memory_id' in item ? item.candidate_rank ?? index()+1 : index()+1;
              };
              return <div class={css.lane} style={{top:y(index())-25+'px'}} data-active={active()?'true':undefined}>
                <button class={css.candidate} aria-label={entry().title+'の原本を開く'}
                  title={entry().title} aria-pressed={active()?'true':'false'}
                  onClick={e => props.open(entry(),e.currentTarget)}
                  onKeyDown={e => referenceKeyDown(e,entry(),props.open)}>
                  {rank()}. {entry().title}
                </button>
                <span class={css.decision}>{status(entry())}</span>
                <button class={css.original} aria-label={entry().title+'の原本へ'} aria-pressed={active()?'true':'false'}
                  title={scopeLabel(entry())+' · '+entry().title}
                  onClick={e => props.open(entry(),e.currentTarget)}
                  onKeyDown={e => referenceKeyDown(e,entry(),props.open)}>{rank()}</button>
              </div>;
            }}</For>
          </Show>
        </div>
      </div>
    </div>
  </section>;
}
