import { createSignal, For, onSettled, Show } from 'solid-js';
import type { EditorView } from '@codemirror/view';
import { api, json } from '../../platform';
import { describe, idPart, properties, search } from './api';
import type { Row } from './documentBuffer';
import { allowed, fieldInput, type Field, type FieldValue, type Properties } from './model';
import type { OutlineProps } from './outline';
import css from './completions.module.css';

const commands = [
  ['checkbox','チェックボックス','todo check'],
  ['field','フィールド','属性'],
  ['field ai','AIでフィールド候補','AI候補 ai field'],
  ['alias','エイリアス','別名'],
  ['search','検索ノード','query サーチ'],
  ['move','別ページへ移動','移動'],
] as const;

type Command = typeof commands[number][0];
type Kind = 'ref'|'mention'|'task'|'tag'|'command'|'field'|'url'|'ai';
// rest は貼り付けたURLの後ろに付いてきた記号。リンクの外に残す。
type Trigger = {kind:Kind; from:number; to:number; query:string; rest?:string};
export type FieldChoice = {field:Field; required:boolean; before:FieldValue|undefined; owner:string; value?:string};
export type Operation = {kind:'tag';tagId:string}|{kind:'search'|'alias'|'move'|'checkbox'}|
  {kind:'bookmark';url:string;title:string}|{kind:'field';choice:FieldChoice};
export type Item = {label:string; detail?:string; insert?:string; command?:Command; operation?:Operation};
type User = {id?:string; user_id?:string; display_name?:string|null; username?:string|null};
const normalize=(text:string)=>text.normalize('NFKC').toLowerCase();
const safe=(value:string)=>/^[a-zA-Z0-9_-]+$/.test(value);

export function trigger(before:string,after:string,head:number):Trigger|undefined {
  const match=(kind:Kind,query:string,size:number):Trigger=>({kind,query,from:head-size,to:head});
  const slash=/(?:^|\s)\/(field\s+ai?|[^\s/]*)$/i.exec(before);
  if(slash)return match('command',slash[1]!,slash[1]!.length+1);
  const ref=/\[\[([^\]\n:/|]*)$/.exec(before);
  if(ref && !after.startsWith(']]'))return match('ref',ref[1]!,ref[0].length);
  const tag=/(?:^|\s)#([\p{L}\p{N}_-]*)$/u.exec(before);
  if(tag)return match('tag',tag[1]!,tag[0].length);
  const task=/(^|\s)@task(?:\s+([^\n]*))?$/iu.exec(before);
  if(task)return match('task',task[2]??'',task[0].length-task[1]!.length);
  const user=/(?:^|\s)@([\p{L}\p{N}_@.-]*)$/u.exec(before);
  if(user)return match('mention',user[1]!,user[1]!.length+1);
  const field=/(?:^|\s)\/field\s+([^\n]*)$/i.exec(before);
  if(field)return match('field',field[1]!,field[0].trimStart().length);
  return;
}

function link(type:'node'|'user'|'task',id:string,title:string,space:boolean):Item {
  const name=title.replace(/[[\]\r\n|]/g,' ');
  return {label:name,detail:type==='node'?'ページ':type==='task'?'タスク':'ユーザー',
    insert:'[['+type+':'+id+'|'+name+']]'+(space?' ':'')};
}

function fieldItem(data:Properties,field:Field,value?:string):Item {
  const before=data.field_values.find(it=>it.node_id===data.node.id && it.field_id===field.id);
  return {label:field.name,detail:value??field.field_type,
    operation:{kind:'field',choice:{field,before,owner:data.node.id,required:!!field.required||data.supertag_fields.some(entry=>entry.field_id===field.id&&entry.required),...(value!==undefined && {value})}}};
}

async function users(props:OutlineProps,project:string|null,query:string,signal:AbortSignal) {
  const actor=props.lines.user();
  const list:User[]=actor?[actor]:[];
  if(project) {
    const data=await api<{members:User[]}>('/api/projects/'+idPart(project)+'/assignee-candidates',{signal});
    list.push(...data.members);
  } else if(actor?.role==='admin') {
    const data=await api<{users:User[]}>('/api/users?limit=100&offset=0&include_inactive=false',{signal});
    list.push(...data.users);
  }
  const seen=new Set<string>();
  return list.flatMap(item=>{
    const id=item.user_id||item.id;
    const title=item.display_name||item.username;
    if(!id || !safe(id) || seen.has(id) || !title || !normalize(title+' '+(item.username??'')).includes(query))return [];
    seen.add(id);
    return [link('user',id,title,true)];
  }).slice(0,5);
}

async function candidates(props:OutlineProps,row:Row,token:Trigger,signal:AbortSignal):Promise<Item[]> {
  const term=token.query.trim();
  const query=normalize(term);
  const branch=props.tree.status(row.parent)?.page;
  const parent=branch?.parent;
  if(!branch || !parent)return [];
  const path=[...branch.ancestors,parent];
  switch(token.kind) {
    case 'command':
      return commands.filter(def=>normalize(def.join(' ')).includes(query))
        .map(([command,detail])=>({label:'/'+command,detail,command}));
    case 'url': {
      const title=new URL(term).hostname;
      const rest=token.rest??'';
      return [
        {label:'タイトル付きリンク',insert:'['+title+']('+term+')'+rest},
        // カードは行の全体がURLの時だけ表示できる。
        ...(rest?[]:[{label:'ブックマークカード',insert:title+' '+term,operation:{kind:'bookmark' as const,url:term,title}}]),
        {label:'プレーンテキスト',insert:term+rest},
      ];
    }
    case 'tag':
      return (props.tree.status('')?.page?.supertags??[])
        .filter(tag=>safe(tag.id) && normalize(tag.name).includes(query)).slice(0,12)
        .map(tag=>({label:'#'+tag.name,operation:{kind:'tag',tagId:tag.id}}));
    case 'field':
    case 'ai': {
      const ai=token.kind==='ai';
      const owner=ai?row.node:parent;
      if(!owner || !allowed(owner,'field',ai?path:branch.ancestors))return [];
      const data=await properties(owner.id,signal);
      const available=data.fields.filter(field=>normalize(field.name).includes(query));
      if(!ai)return available.slice(0,12).map(field=>fieldItem(data,field));
      const empty=available.filter(field=>!fieldInput(data.field_values.find(item=>item.field_id===field.id)));
      if(!empty.length)return [];
      const reply=await api<{result:{fields:{name:string;value:string}[]}}>('/api/ai/docs/command',{
        ...json('POST',{node_id:owner.id,command:'fill_fields',prompt:empty.map(field=>field.name).join('、')}),signal});
      return reply.result.fields.flatMap(item=>{
        const found=empty.filter(field=>field.name===item.name);
        return found.length===1 && item.value?[fieldItem(data,found[0]!,item.value)]:[];
      });
    }
    case 'task': {
      const params=new URLSearchParams({projection:'compact',limit:'20'});
      if(term)params.set('search',term);
      const list=await api<Array<{id:string;title:string;status:string}>>('/api/tasks?'+params,{signal});
      return list.filter(item=>safe(item.id) && item.title && !['closed','cancelled'].includes(item.status))
        .slice(0,8).map(item=>link('task',item.id,item.title,true));
    }
    default: {
      const mention=token.kind==='mention';
      const pages=new Map<string,string>();
      const local=props.tree.loaded().flatMap(page=>page.nodes);
      for(const node of local)if(!node.archived_at && node.title.trim() && safe(node.id) &&
        [node.title,...(node.aliases??[])].some(title=>normalize(title).includes(query)))pages.set(node.id,node.title);
      const [matches,people]=await Promise.allSettled([
        search(term,'',null,10,signal),mention?users(props,parent.project_id,query,signal):Promise.resolve([]),
      ]);
      if(matches.status==='fulfilled')for(const item of matches.value)if(safe(item.id))pages.set(item.id,item.title);
      const options=[...pages].slice(0,mention?6:10).map(([id,title])=>link('node',id,title,mention));
      if(people.status==='fulfilled')options.push(...people.value);
      if(!options.length && matches.status==='rejected')throw matches.reason;
      return options;
    }
  }
}

export type Session = {
  row:Row; editor:EditorView; token:Trigger; source:string;
};
export function createCompletions(props:OutlineProps,apply:(session:Session,item:Item)=>void,resume:()=>void) {
  const [popup,setPopup]=createSignal<Session>();
  const [items,setItems]=createSignal<Item[]>([]);
  const [index,setIndex]=createSignal(0);
  const [status,setStatus]=createSignal('');
  let session:Session|undefined;
  let loading=false;
  let controller:AbortController|undefined;
  let timer:number|undefined;
  let menu:HTMLDivElement|undefined;
  function reset() {
    clearTimeout(timer);
    controller?.abort();
    session=undefined;
    loading=false;
    setPopup(undefined);
  }
  function close() {
    if(!session)return;
    reset();
    resume();
  }
  function place() {
    const current=session;
    if(!current || !menu)return;
    const {editor,token}=current;
    const pos=editor.coordsAtPos(token.to)??editor.contentDOM.getBoundingClientRect();
    const left=Math.max(8,Math.min(innerWidth-menu.offsetWidth-8,pos.left));
    const top=pos.bottom+menu.offsetHeight+8<innerHeight?pos.bottom+5:pos.top-menu.offsetHeight-5;
    menu.style.left=left+'px';
    menu.style.top=Math.max(8,top)+'px';
  }
  function show(editor:EditorView,row:Row,token:Trigger) {
    const next={row,editor,token,source:editor.state.sliceDoc(token.from,token.to)};
    clearTimeout(timer);
    controller?.abort();
    controller=new AbortController();
    const {signal}=controller;
    session=next;
    loading=true;
    setIndex(0);setItems([]);setPopup(next);
    setStatus(token.kind==='ai'?'AI候補を取得中…':'検索中…');
    const load=()=>void candidates(props,row,token,signal).then(options=>{
      if(signal.aborted)return;
      loading=false;
      setItems(options);
      setStatus(options.length?'':token.kind==='field'?'親ページに該当する属性がありません。':
        token.kind==='ai'?'空の属性に対する候補はありません。':'候補がありません。');
      onSettled(place);
    },error=>{if(!signal.aborted){loading=false;setStatus(describe(error));}});
    if(['command','url','tag','ai'].includes(token.kind))load();
    else timer=window.setTimeout(load,130);
    onSettled(place);
  }
  function pick(item:Item) {
    const current=session;
    if(!current)return;
    const {editor,row,token}=current;
    if(editor.state.sliceDoc(token.from,token.to)!==current.source ||
      editor.state.selection.main.head!==token.to || !props.online) {close();return;}
    if(item.command==='field' || item.command==='field ai') {
      show(editor,row,{...token,kind:item.command==='field'?'field':'ai',query:''});
      return;
    }
    reset();
    apply(current,item);
  }
  function continueField(editor:EditorView,row:Row) {
    const current=session;
    const head=editor.state.selection.main.head;
    if(current?.token.kind!=='field' || current.row.id!==row.id || !editor.state.selection.main.empty)return false;
    const from=current.token.from;
    if(head<from || editor.state.doc.lineAt(head).from>from)return false;
    const raw=editor.state.sliceDoc(from,head);
    if (/^\/field\s+ai?$/i.test(raw)) return false;
    // After choosing /field a name can be typed directly, without a space.
    if(!raw.startsWith(current.source.slice(0,current.source.length-current.token.query.length)))return false;
    const prefix=current.source.slice(0,current.source.length-current.token.query.length);
    show(editor,row,{kind:'field',query:raw.slice(prefix.length),from,to:head});
    return true;
  }
  function key(event:KeyboardEvent) {
    if(!session || event.isComposing || event.keyCode===229 || event.defaultPrevented)return false;
    const list=items();
    if(event.key==='Escape') {
      // Rejecting an AI preview discards the command, not the surrounding text.
      if(session.token.kind==='ai')pick({label:''});
      else close();
    }
    else if(event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) {close();return false;}
    else if(['ArrowUp','ArrowDown'].includes(event.key) && list.length) {
      const i=(index()+list.length+(event.key==='ArrowDown'?1:-1))%list.length;
      setIndex(i);
      menu?.querySelectorAll('button')[i]?.scrollIntoView?.({block:'nearest'});
    } else if(event.key==='Enter' || event.key==='Tab') {
      if(event.repeat)return true;
      const item=list[index()];
      if(item)pick(item);
      else if(!loading) {close();return false;}
    } else return false;
    event.preventDefault();
    event.stopPropagation();
    return true;
  }
  onSettled(()=>()=>{clearTimeout(timer);controller?.abort();});
  function Menu() {
    let panel!:HTMLDivElement;
    onSettled(()=>{
      menu=panel;
      if(typeof panel.showPopover==='function'){panel.popover='manual';panel.showPopover();}
      place();
      window.addEventListener('resize',place);
      window.addEventListener('scroll',place,true);
      return ()=>{menu=undefined;window.removeEventListener('resize',place);window.removeEventListener('scroll',place,true);};
    });
    return <div ref={panel} class={css.menu} data-url={popup()?.token.kind==='url'?'yes':undefined} role="listbox" aria-label="Docsの入力候補">
      <Show when={popup()?.token.kind==='url'}><small>URL貼り付け</small></Show>
      <Show when={status()}><p role="status">{status()}</p></Show>
      <For each={items()}>{(item,i)=>
        <button type="button" role="option" tabindex={-1} aria-selected={index()===i()?'true':'false'}
          onMouseDown={e=>e.preventDefault()} onMouseEnter={()=>setIndex(i())} onClick={()=>pick(item)}>
          <span>{item.label}</span><Show when={item.detail}><small>{item.detail}</small></Show>
        </button>}
      </For>
    </div>;
  }
  return {active:()=>!!session,popup,show,key,close,reset,continueField,Menu};
}
