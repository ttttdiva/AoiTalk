import { createMemo,createSignal,For,onSettled,Show } from 'solid-js';
import { api,ApiError,json } from '../../platform';
import { FetchState } from './Controls';
import { useCommand,useGuard,useLoad,type Load } from './data';
import { pathId,resourceColor,type Space,type Tag,type Workspace } from './model';
import s from './tasks.module.css';
import css from './Projects.module.css';

type Edit={kind:'space'|'tag'; id?:string; name:string; color:string};
export function Spaces(props:{ctx:Workspace;spaces:Load<{spaces:Space[]}>;initial:string;close:()=>void;choose:(id:string)=>void}) {
  const [id,select]=createSignal(()=>props.initial);
  const items=()=>props.spaces.data()?.spaces??[];
  const current=createMemo(()=>items().find(row=>row.id===id())??items()[0]);
  const [draft,setDraft]=createSignal<Edit>();
  const [name,setName]=createSignal('');
  const [color,setColor]=createSignal('');
  const [destination,setDestination]=createSignal('');
  const [chosen,setChosen]=createSignal<string[]>([]);
  const [notice,setNotice]=createSignal('');
  const command=useCommand(()=>props.ctx);
  const disabled=()=>command.busy() || !props.ctx.online;
  const endpoint=()=>current()?'/api/spaces/'+pathId(current()!.id)+'/tags':'';
  const tags=useLoad<(Tag & {space_id:string})[]>(endpoint);
  const visible=createMemo(()=>tags.data()?.filter(tag=>tag.space_id===current()?.id)??[]);
  const targets=()=>items().filter(row=>row.can_write && row.id!==current()?.id);
  const dirty=()=>!!draft() && (draft()?.name!==name() || draft()?.color!==color());
  const leave=()=>!command.busy() && (!dirty() || window.confirm('入力中の内容を破棄しますか？'));
  useGuard(()=>props.ctx,leave,dirty);
  let input!:HTMLInputElement;
  function edit(kind:Edit['kind'],row?:Tag|Space) {
    if(!leave())return;
    const next={kind,...(row && {id:row.id}),name:row?.name??'',color:resourceColor(row?.color)??''};
    setDraft(next);setName(next.name);setColor(next.color);setNotice('');
    onSettled(()=>{input.focus();input.select();});
  }
  function change(next:string) {
    if(!leave())return;
    select(next);setDraft();setChosen([]);setDestination('');setNotice('');
  }
  function save() {
    const entry=draft(),active=current();
    if(!entry || disabled() || !name().trim())return;
    const data={name:name().trim(),color:color()||null};
    if(entry.kind==='space') {
      if(entry.id && (active?.id!==entry.id || !active.can_write))return;
      void command.createRequest(async()=>{
        const reply=await api<{success:boolean;space:Space}>(entry.id?'/api/spaces/'+pathId(entry.id):'/api/spaces',
          json(entry.id?'PATCH':'POST',data));
        if(!reply.success || !reply.space?.id || entry.id && reply.space.id!==entry.id)
          throw new ApiError(502,'スペースの保存結果を確認できません。');
        return reply.space.id;
      },next=>{
        setDraft();select(next);setChosen([]);setDestination('');props.spaces.reload();
        props.ctx.refreshScopes?.();setNotice('スペースを保存しました。');
      });
    } else if(active?.can_write) {
      void command.createRequest(async()=>{
        const reply=await api<Tag & {space_id:string}>(entry.id?'/api/tags/'+pathId(entry.id):endpoint(),json(entry.id?'PATCH':'POST',data));
        if(!reply.id || reply.space_id!==active.id || entry.id && reply.id!==entry.id)throw new ApiError(502,'タグの保存結果を確認できません。');
        return reply;
      },tag=>{setDraft();tags.reload();setNotice('「'+tag.name+'」を確認しました。');});
    }
  }
  function remove(tag:Tag) {
    if(!current()?.can_write || disabled() || !window.confirm('「'+tag.name+'」を削除しますか？ タスクからも外れます。'))return;
    void command.createRequest(()=>api('/api/tags/'+pathId(tag.id),{method:'DELETE'}),()=>{
      setChosen(rows=>rows.filter(row=>row!==tag.id));tags.reload();setNotice('タグを削除しました。');
    });
  }
  function copy() {
    const target=targets().find(row=>row.id===destination());
    const selected=visible().filter(tag=>chosen().includes(tag.id));
    if(!target || !selected.length || disabled() || !current()?.can_write)return;
    setNotice('');
    void command.createRequest(async()=>{
      for(const tag of selected) {
        const reply=await api<Tag & {space_id:string}>('/api/tags/'+pathId(tag.id)+'/copy',json('POST',{space_id:target.id}));
        if(!reply.id || reply.space_id!==target.id)throw new ApiError(502,'コピー結果を確認できません。');
        setChosen(ids=>ids.filter(value=>value!==tag.id));
      }
    },()=>setNotice(target.name+' に '+selected.length+'件のタグをコピーしました。'));
  }
  return <>
    <div class={s.toolbar}>
      <button class={s.link} disabled={command.busy()} onClick={()=>{if(leave())props.close();}}>一覧に戻る</button>
      <h1>スペースとタグ</h1>
      <button class="outline" disabled={disabled()} onClick={()=>edit('space')}>スペースを作成</button>
    </div>
    <FetchState query={props.spaces}/>
    <div class={css.manager}>
      <nav aria-label="スペース一覧">
        <For each={items()} keyed={row=>row.id}>{row=>
          <button aria-current={current()?.id===row().id?'page':undefined} disabled={command.busy()} onClick={()=>change(row().id)}>
            <span class={css.dot} aria-hidden="true" style={{'background-color':resourceColor(row().color)}}/>
            {row().name}
          </button>}
        </For>
      </nav>
      <section>
        <Show when={current()}>{space=>
          <div class={s.row}>
            <h2>{space().name}</h2>
            <Show when={space().can_write}><button class="outline" disabled={disabled()} onClick={()=>edit('space',space())}>スペースを編集</button></Show>
            <button class={s.link} disabled={command.busy()} onClick={()=>{if(leave())props.choose(space().id);}}>プロジェクトを表示</button>
          </div>}
        </Show>
        <Show when={draft()}>{entry=>
          <form class={s.row} onSubmit={e=>{e.preventDefault();save();}} onKeyDown={e=>{
            if(e.isComposing || e.keyCode===229 || e.repeat){if(e.key==='Enter')e.preventDefault();return;}
            if(!command.busy() && e.key==='Escape'){e.preventDefault();setDraft();}
          }}>
            <label>{entry().kind==='space'?'スペース名':'タグ名'}
              <input ref={input} required maxlength={entry().kind==='space'?200:100} disabled={command.busy()}
                value={name()} onInput={e=>setName(e.currentTarget.value)}/>
            </label>
            <label>色<input type="color" disabled={command.busy()} value={color()||'#2563eb'} onInput={e=>setColor(e.currentTarget.value)}/></label>
            <button type="button" disabled={command.busy() || !color()} onClick={()=>setColor('')}>{color()?'色を解除':'色なし'}</button>
            <button type="submit" class="primary" disabled={disabled() || !name().trim()}>保存</button>
            <button type="button" disabled={command.busy()} onClick={()=>setDraft()}>キャンセル</button>
          </form>}
        </Show>
        <Show when={command.error()}><p role="alert">{command.error()}</p></Show>
        <Show when={notice()}><p role="status">{notice()}</p></Show>
        <Show when={current()}>
          <div class={s.row}><h3>スペースタグ　{visible().length}件</h3>
            <Show when={current()?.can_write}>
              <button class="outline" disabled={disabled()} onClick={()=>edit('tag')}>タグを追加</button>
            </Show>
          </div>
          <FetchState query={tags}/>
          <Show when={current()?.can_write && visible().length && targets().length}>
            <div class={s.row}>
              <button disabled={command.busy()} onClick={()=>setChosen(chosen().length===visible().length?[]:visible().map(tag=>tag.id))}>
                {chosen().length===visible().length?'選択を解除':'すべて選択'}</button>
              <select aria-label="コピー先" disabled={command.busy()} value={destination()} onChange={e=>setDestination(e.currentTarget.value)}>
                <option value="">コピー先を選択</option>
                <For each={targets()} keyed={row=>row.id}>{row=><option value={row().id}>{row().name}</option>}</For>
              </select>
              <button class="outline" disabled={disabled() || !chosen().length || !destination() || !!draft()} onClick={copy}>{chosen().length}件をコピー</button>
            </div>
          </Show>
          <For each={visible()} keyed={tag=>tag.id}>{tag=>
            <div class={css.tag}>
              <Show when={current()?.can_write}>
                <input type="checkbox" aria-label={tag().name+' を選択'} checked={chosen().includes(tag().id)} disabled={command.busy()}
                  onChange={e=>setChosen(e.currentTarget.checked?[...chosen(),tag().id]:chosen().filter(item=>item!==tag().id))}/>
              </Show>
              <span class={css.dot} style={{'background-color':resourceColor(tag().color)}}/>{tag().name}
              <div class={s.spacer}/>
              <Show when={current()?.can_write}>
                <button disabled={disabled()} aria-label={tag().name+' を編集'} onClick={()=>edit('tag',tag())}>編集</button>
                <button class={s.remove} disabled={disabled() || !!draft()} aria-label={tag().name+' を削除'} onClick={()=>remove(tag())}>削除</button>
              </Show>
            </div>}
          </For>
        </Show>
      </section>
    </div>
  </>;
}
