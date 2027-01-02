import { createMemo, createSignal, For, Show, untrack } from 'solid-js';
import { createDraft, DraftNotice } from '../../shell/draft';
import type { VelliumView } from './State';
import css from './characters.module.css';

const types = {emotion:'感情',relationship:'関係',trait:'特性'};
const tables = {memories:'記憶',beliefs:'信念',goals:'目標'};
const truths = {unknown:'不明',true:'真',false:'偽'};
const statuses = {active:'進行中',completed:'達成',abandoned:'断念',blocked:'停滞',dormant:'休止'};
const resets = {memory:'記憶',reflection:'振り返り',beliefs:'信念',goals:'目標',emotions:'感情',relationships:'関係',development:'成長'};
type Type = keyof typeof types;
type Table = keyof typeof tables;
type Reset = keyof typeof resets;
type Values = Record<string,number>;
export type Control =
  | {emotions:Values} | {relationship:{target:string;name:string;values:Values}} | {traits:Values}
  | {frozen:string[]} | {remove:{table:Table;id:string}} | {reset:Reset}
  | {update:{table:Table;id:string;fields:Record<string,string|number|boolean>}};

export function VelliumControls(props:{
  view:VelliumView;
  labels:Record<Type,Record<string,string>>;
  disabled:boolean;
  dirty?:(value:boolean)=>void;
  submit:(control:Control|'rebuild')=>Promise<boolean>;
  actor?:string|undefined;
  draftKey?:string|undefined;
}) {
  const inputDraft = createDraft<{ kind: Type; key: string; target: string; draft: string }>({
    key: () => props.draftKey ? 'characters:vellium-control:' + props.draftKey : '',
    actor: () => props.actor,
    initial: () => ({ kind: 'emotion', key: 'happiness', target: 'user', draft: '' }),
    isEmpty: v => !v.draft,
  });
  const [kindSel,setKindSel] = createSignal<Type>(untrack(() => inputDraft.resumed() ? inputDraft.value().kind : 'emotion'));
  const [keySel,setKeySel] = createSignal(untrack(() => inputDraft.resumed() ? inputDraft.value().key : 'happiness'));
  const [targetSel,setTargetSel] = createSignal(untrack(() => inputDraft.resumed() ? inputDraft.value().target : 'user'));
  const kind = () => inputDraft.dirty() ? inputDraft.value().kind : kindSel();
  const key = () => inputDraft.dirty() ? inputDraft.value().key : keySel();
  const target = () => inputDraft.dirty() ? inputDraft.value().target : targetSel();
  const draft = () => inputDraft.value().draft;
  const [table,setTable] = createSignal<Table>('memories');
  const [reset,setReset] = createSignal<Reset>('memory');
  const [search,setSearch] = createSignal('');
  const people = createMemo(()=>{
    const rows = props.view.state.relationships.filter(row=>!!row.target).map(row=>({
      target:row.target,name:row.targetName || row.target,values:row.effective,
    }));
    if (!rows.some(row=>row.target==='user')) rows.unshift({target:'user',name:'User',values:{}});
    return rows;
  });
  const person = () => people().find(row=>row.target===target());
  const keys = createMemo(()=>Object.keys(props.labels[kind()]).filter(item=>item!=='joy'));
  const current = createMemo(()=>{
    const row = props.view.state;
    const values = kind()==='relationship' ? person()?.values : kind()==='emotion' ? row.emotions.values : row.development.effective;
    return values?.[key()];
  });
  const minimum = () => kind()==='emotion' && ['valence','dominance'].includes(key()) ? -1 : 0;
  const locked = () => kind()==='trait' && props.view.profile.lockedTraits.includes(key());
  const freezeKey = () => kind()==='relationship' ? 'relationship.'+target()+'.'+key() : kind()+'.'+key();
  const frozen = () => props.view.frozen?.includes(freezeKey());
  const editable = () => kind()!=='relationship' || !!person();
  const valid = () => !!draft().trim() && Number.isFinite(Number(draft())) &&
    Number(draft())>=minimum() && Number(draft())<=1 && editable() && !locked();
  const records = createMemo(()=>{
    const data = props.view.data;
    const items: {id:string;text:string;truth?:string;status?:string;priority?:number}[] =
      table()==='memories' ? data.memories.map(row=>({id:row.id,text:row.content})) :
      table()==='beliefs' ? data.beliefs.map(row=>({id:row.id,text:row.statement,truth:row.truth ?? 'unknown'})) :
      data.goals.map(row=>({id:row.id,text:row.title,status:row.status ?? 'active',priority:row.priority}));
    return items.filter(row=>row.id && row.text.toLowerCase().includes(search().trim().toLowerCase()));
  });
  function change(value:string) {
    if (!value) inputDraft.clear();
    else inputDraft.set({ kind: kind(), key: key(), target: target(), draft: value });
    props.dirty?.(!!value);
  }
  async function apply() {
    if (props.disabled || !valid()) return;
    const values = {[key()]:Number(draft())};
    const subject = person();
    let control:Control;
    if (kind()==='relationship') {
      if (!subject) return;
      control = {relationship:{target:subject.target,name:subject.name,values}};
    } else if (kind()==='trait') control = {traits:values};
    else control = {emotions:values};
    if (await props.submit(control)) change('');
  }
  function toggle() {
    const list = props.view.frozen;
    if (!list || !editable() || props.disabled || draft()) return;
    const field = freezeKey();
    void props.submit({frozen:list.includes(field) ? list.filter(id=>id!==field) : [...list,field]});
  }
  function confirm(event:MouseEvent, action:Control|'rebuild',question:string) {
    if (event.detail<=1 && !props.disabled && !draft() && window.confirm(question)) void props.submit(action);
  }

  return <section class={css.fields} aria-label="Vellium の状態調整">
    <DraftNotice resumed={inputDraft.resumed()} disabled={props.disabled} onDiscard={() => change('')} />
    <fieldset disabled={props.disabled} class={css.fields}>
      <legend>現在値を指定</legend>
      <div class={css.line}>
        <label>調整する種類<select disabled={!!draft()} value={kind()} onChange={e=>{
          const group = e.currentTarget.value as Type;
          setKindSel(group);
          setKeySel(group==='emotion'?'happiness':group==='relationship'?'trust':'openness');
        }}>
          <For each={Object.entries(types)}>{([id,name])=><option value={id}>{name}</option>}</For>
        </select></label>
        <Show when={kind()==='relationship'}>
          <label>関係の相手<select value={target()} disabled={!!draft()} onChange={e=>setTargetSel(e.currentTarget.value)}>
            <For each={people()}>{row=><option value={row.target} selected={row.target===target()}>{row.name}</option>}</For>
          </select></label>
        </Show>
        <label>調整項目<select value={key()} disabled={!!draft()} onChange={e=>setKeySel(e.currentTarget.value)}>
          <For each={keys()}>{id=><option value={id} selected={key()===id}>{props.labels[kind()][id]}</option>}</For>
        </select></label>
      </div>
      <div class={css.line}>
        <span>現在値　{current()===undefined ? '未記録' : Number(current()!.toFixed(4))}{frozen()?'（固定中）':''}</span>
        <label>変更後の値（{minimum()}〜1）<input type="number" min={minimum()} max="1" step="any" autocomplete="off"
          disabled={locked() || !editable()} value={draft()} onInput={e=>change(e.currentTarget.value)}/></label>
        <button type="button" class="primary" disabled={!valid()} onClick={()=>void apply()}>現在値を保存</button>
        <button type="button" disabled={!draft()} onClick={()=>change('')}>入力を取り消す</button>
      </div>
      <Show when={locked()}><p>人格設定で固定中</p></Show>
      <button type="button" class="outline" disabled={!!draft() || !props.view.frozen || !editable()} onClick={toggle}>
        {frozen()?'自動変化の固定を解除':'この項目の自動変化を固定'}
      </button>
    </fieldset>
    <fieldset disabled={props.disabled || !!draft()} class={css.fields}>
      <legend>記録を個別に除外</legend>
      <div class={css.line}>
        <label>記録の種類<select value={table()} onChange={e=>{setTable(e.currentTarget.value as Table);setSearch('');}}>
          <For each={Object.entries(tables)}>{([id,name])=><option value={id}>{name}</option>}</For>
        </select></label>
        <label>記録を絞り込む<input type="search" value={search()} autocomplete="off" onInput={e=>setSearch(e.currentTarget.value)}/></label>
      </div>
      <For each={records()} fallback={<p class="muted">該当する記録はありません。</p>}>{row=>
        <div class={css.memory}>
          <p>{row.text}</p>
          <Show when={row.truth}>
            <label>作者が知る真偽<select value={row.truth} onChange={e=>void props.submit(
              {update:{table:'beliefs',id:row.id,fields:{truth:e.currentTarget.value}}})}>
              <For each={Object.entries(truths)}>{([id,name])=><option value={id} selected={row.truth===id}>{name}</option>}</For>
            </select></label>
          </Show>
          <Show when={row.status}>
            <label>目標の状態<select value={row.status} onChange={e=>void props.submit(
              {update:{table:'goals',id:row.id,fields:{status:e.currentTarget.value}}})}>
              <For each={Object.entries(statuses)}>{([id,name])=><option value={id} selected={row.status===id}>{name}</option>}</For>
            </select></label>
            <label>優先度（0〜1）<input type="number" min="0" max="1" step="0.05" value={row.priority ?? 0.5}
              onChange={e=>{const value=Number(e.currentTarget.value);
                if (Number.isFinite(value) && value>=0 && value<=1) void props.submit({update:{table:'goals',id:row.id,fields:{priority:value}}});}}/></label>
          </Show>
          <button type="button" onClick={event=>confirm(event,{remove:{table:table(),id:row.id}},'選択した'+tables[table()]+'をこの会話の状態から除外しますか？')}>
            この{tables[table()]}を除外
          </button>
        </div>}
      </For>
    </fieldset>
    <fieldset disabled={props.disabled || !!draft()} class={css.fields}>
      <legend>初期化と再構築</legend>
      <div class={css.line}>
        <label>初期化する機能<select value={reset()} onChange={e=>setReset(e.currentTarget.value as Reset)}>
          <For each={Object.entries(resets)}>{([id,name])=><option value={id}>{name}</option>}</For>
        </select></label>
        <button type="button" class="outline" onClick={event=>confirm(event,{reset:reset()},
          'この会話の「'+resets[reset()]+'」を初期化します。現在の状態を失う操作です。続けますか？')}>選択した機能を初期化</button>
      </div>
      <button type="button" class="outline" onClick={event=>confirm(event,'rebuild',
        'この会話の原本から状態を再構築します。現在の表示が変わる場合があります。続けますか？')}>原本から状態を再構築</button>
    </fieldset>
  </section>;
}
