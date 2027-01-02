import { createDragReorder } from '../operations/DragReorder';
import { For, Show } from 'solid-js';
import css from './characters.module.css';
import style from './VelliumSettings.module.css';

type Kind = 'system'|'jailbreak'|'character'|'author_note'|'lore'|'scene'|'history';
export interface PromptBlock {id:string; kind:Kind; enabled:boolean; order:number; content:string}
export interface Prompts {
  defaultSystemPrompt?:string|null; pureChatSystemPrompt?:string|null; promptStack?:PromptBlock[]|null; responseLanguage?:string;
}

const kinds:Record<Kind,string> = {system:'システム指示',jailbreak:'追加の指示',character:'キャラクター',author_note:'作者ノート',
  lore:'LoreBook',scene:'シーン状態',history:'会話'};
/** Vellium constants.ts DEFAULT_PROMPT_STACK. */
export const defaultStack:PromptBlock[] = [
  {id:'default-1',kind:'system',enabled:true,order:1,content:''},
  {id:'default-2',kind:'jailbreak',enabled:true,order:2,
    content:'Never break character. Write as the character would, staying true to their personality.'},
  {id:'default-3',kind:'character',enabled:true,order:3,content:''},
  {id:'default-4',kind:'author_note',enabled:true,order:4,content:''},
  {id:'default-5',kind:'lore',enabled:false,order:5,content:''},
  {id:'default-6',kind:'scene',enabled:true,order:6,content:''},
  {id:'default-7',kind:'history',enabled:true,order:7,content:''},
];

/** 指示文と返答の言語。Vellium では利用者の設定なので、あなたのすべての会話に共通。 */
export function VelliumPrompts(props:{value:Prompts; change:(fields:Prompts)=>void}) {
  const stack = () => (props.value.promptStack?.length ? [...props.value.promptStack] : [...defaultStack])
    .sort((a,b)=>a.order-b.order);
  const save = (rows:PromptBlock[]) => props.change({promptStack:rows.map((row,index)=>({...row,order:index+1}))});
  const edit = (id:string,fields:Partial<PromptBlock>) => save(stack().map(row=>row.id===id ? {...row,...fields} : row));
  function move(index:number,by:number) {
    const rows = stack();
    const [row] = rows.splice(index,1);
    if (row) rows.splice(index+by,0,row);
    save(rows);
  }
  const reorder = createDragReorder({ count: () => stack().length, move: (from,to) => move(from,to-from) });
  return <div class={css.fields}>
    <h3>指示文と言語</h3>
    <label>返答の言語<input maxlength="80" value={props.value.responseLanguage ?? ''} placeholder="会話に合わせる"
      onInput={e=>props.change({responseLanguage:e.currentTarget.value})}/></label>
    <label>基本の指示<textarea rows={4} maxlength="16384" value={props.value.defaultSystemPrompt ?? ''} placeholder="Vellium の標準の指示"
      onInput={e=>props.change({defaultSystemPrompt:e.currentTarget.value || null})}/></label>
    <label>通常の会話の指示<textarea rows={3} maxlength="16384" value={props.value.pureChatSystemPrompt ?? ''} placeholder="Vellium の標準の指示"
      onInput={e=>props.change({pureChatSystemPrompt:e.currentTarget.value || null})}/></label>
    <div class={css.line}>
      <h3>指示の並び</h3>
      <Show when={props.value.promptStack}><button type="button" onClick={()=>props.change({promptStack:null})}>標準に戻す</button></Show>
    </div>
    <ol class={style.stack}>
      <For each={stack()}>{(row,index)=><li {...reorder.row(index)}>
        <div class={css.line}>
          <label class={css.check}><input type="checkbox" checked={row.enabled} onChange={e=>edit(row.id,{enabled:e.currentTarget.checked})}/>
            {kinds[row.kind]}</label>
          <span class={style.push}/>
        </div>
        <Show when={row.kind==='system' || row.kind==='jailbreak'}>
          <textarea rows={2} maxlength="16384" aria-label={kinds[row.kind]+'の内容'} value={row.content}
            onChange={e=>edit(row.id,{content:e.currentTarget.value})}/>
        </Show>
      </li>}</For>
    </ol>
  </div>;
}
