import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { api, ApiError } from '../../platform';
import { type createCompletion, inChatCode } from '../../shell/Snippets';
import style from './chat.module.css';

const kinds = {task:'タスク',chat_session:'チャットセッション',docs:'Docs',file:'ファイル',project:'プロジェクト',app:'App',assistant:'AI'};
export const referenceCommands = {task:'task',chat:'chat_session',docs:'docs'} as const;
export const referenceHints = Object.entries(referenceCommands).map(([name,type]):[string,string]=>[name,kinds[type]+'を参照']);
/** 人同士の会話でAIを呼ぶ言葉。サーバーは本文のこの語で呼び出しを判定する。 */
export const assistantName = 'アシスタント';
type Kind = keyof typeof kinds;
export type Mention = {type:Kind; id:string; name:string};
type Row = {id?:string;name?:string;title?:string;path?:string;session_id?:string;project_id?:string;is_shortcut?:boolean};
const bad = (value:string) => /[\p{Cc}\]]/u.test(value);
export function token(item:Mention) {
  return item.type === 'docs' ? '[[node:' + item.id + '|' + item.name + ']]' :
    item.type === 'assistant' ? '@' + assistantName :
    '@[[' + item.type + ':' + item.id + ':' + item.name + ']]';
}
export function retainedMentions(text:string,items:Mention[]|undefined) {
  if (!items || /^\/masking(?:\s|$)/i.test(text.trimStart())) return [];
  return items.filter(item => item.type !== 'docs' && item.type !== 'assistant' && text.includes(token(item)));
}

function matches(rows:Row[],type:Kind,query:string) {
  const term = query.normalize('NFKC').toLowerCase();
  const sessions = new Set<string>();
  return rows.flatMap((row):Mention[] => {
    const id = type === 'file' ? row.path : type === 'chat_session' ? row.session_id || row.id : row.id;
    const name = (row.name || row.title || '').trim().replace(/[\r\n\]]/g,' ');
    if (!name || !id || bad(id) || bad(name) || row.is_shortcut) return [];
    const label = (name+' '+id).normalize('NFKC').toLowerCase();
    if (term && !label.includes(term) && !id.replaceAll('-','').toLowerCase().startsWith(term)) return [];
    if (type==='chat_session') {
      if (sessions.has(id)) return [];
      sessions.add(id);
    }
    return [{type,id,name}];
  }).slice(0,8);
}

type Scope = {kind:Kind;q:string;project:string;session:string;actor:string};
async function search({kind,q,project,session,actor}:Scope,signal:AbortSignal):Promise<Mention[]> {
  const params = (args:Record<string,string>) => '?' + new URLSearchParams(args);
  const filter:Record<string,string> = project ? {project_id:project} : {};
  const options = {signal,cache:'no-store' as const};
  switch (kind) {
    case 'task': return matches(await api<Row[]>('/api/tasks'+params({...filter,projection:'compact',search:q,limit:'8'}),options),kind,q);
    case 'project': return matches((await api<{projects:Row[]}>('/api/projects',options)).projects,kind,q);
    case 'app': return matches((await api<{apps:Row[]}>('/api/apps'+(project?params(filter):''),options)).apps,kind,q);
    case 'chat_session': {
      const hits = q
        ? (await api<{results:Row[]}>('/api/conversations/search'+params({q,limit:'50',...filter}),options)).results
        : (await api<{conversations:Row[]}>('/api/conversations'+params({limit:'50',offset:'0',...filter}),options)).conversations;
      const rows = hits.flatMap(row=>{
        // A hit's id may denote a message, not the session to insert.
        const id = row.session_id?.trim() || row.id?.trim().replace(/^session:/,'');
        if (!id || id.startsWith('message:') || id===session || (project && row.project_id!==project)) return [];
        return [{...row,session_id:id,name:row.title || row.name || ''}];
      });
      return matches(rows,kind,q);
    }
    case 'docs': {
      try {
        const query = project ? {project,q,limit:'8'} : {q,limit:'8'};
        return matches((await api<{results:Row[]}>('/api/docs/search'+params(query),options)).results,kind,q);
      } catch (reason) {
        if (reason instanceof ApiError && reason.status===404) return [];
        throw reason;
      }
    }
    case 'file': {
      if (!q || !(project || actor)) return [];
      const root = project ? '_projects/project_'+project : '_users/user_'+actor;
      const data = await api<{results:Row[]}>('/api/explorer/search'+params({root,q,limit:'8',mode:'name'}),options);
      return matches(data.results.filter(row=>row.path?.startsWith(root+'/')),kind,q);
    }
    case 'assistant': return [];
  }
}

type Category = Kind | 'people';
type Trigger = {q:string;start:number;end:number;raw:string;prefix:string;kind:Category|null|undefined;commands:boolean};
export type Person = {label:string;handle?:string;detail:string;disabled?:boolean;joined?:boolean};
type Option = {label:string;detail?:string|undefined;kind?:Category;command?:string;item?:Mention;person?:Person};
export function createMentions(props:{
  project:()=>string|undefined;session:()=>string;actor:()=>string;
  field:()=>HTMLTextAreaElement; select:(value:string,item?:Mention)=>void;
  idPrefix?:string; assistant?:()=>boolean; closeCompletion:()=>void;
  people?:()=>Person[]; menuClass?:string;
  replace?:(item:Mention)=>string|undefined;
}) {
  const menuId = props.idPrefix ?? 'chat-mention-';
  const [trigger,setTrigger] = createSignal<Trigger>();
  const [index,setIndex] = createSignal(0);
  const [result,setResult] = createSignal<{scope:Scope;items:Mention[];failed:boolean}>();
  function close() { setTrigger(undefined); }
  function input(field:HTMLTextAreaElement) {
    const {value,selectionStart:end} = field;
    if (end!==field.selectionEnd || /^\/masking(?:\s|$)/i.test(value.trimStart()) || inChatCode(field)) return close();
    const before=value.slice(0,end);
    const match=before.match(/(?:^|[\s、。])(@([^\s@[\]]{0,100})|\/(task|chat|docs)[ \t　]+([^\r\n@[\]]{0,100}))$/iu);
    const commands = !match && !!props.people && /^\s*\/[^\s/]*$/.test(before) && referenceHints.some(([name])=>('/'+name).startsWith(before.trim().toLowerCase()));
    if (!match && !commands) return close();
    props.closeCompletion();
    const raw=match?.[1] ?? before.trimStart();
    const q=(match?.[2] ?? match?.[4] ?? '').trim();
    if (props.assistant?.() && q.startsWith(assistantName) && q.length>assistantName.length) return close();
    const start=end-raw.length, prefix=before.slice(0,start)+(match?.[3]?.toLowerCase() ?? raw[0]);
    const current=trigger();
    const kind=current && current.prefix===prefix && !current.commands ? current.kind :
      match?.[3] ? referenceCommands[match[3].toLowerCase() as keyof typeof referenceCommands] : undefined;
    setIndex(0);
    setTrigger({q,start,end,raw,prefix,kind,commands});
  }
  const people=createMemo(()=>{
    const at=trigger();
    if (!at || !props.people || at.commands || at.kind && at.kind!=='people') return [];
    const q=at.q.normalize('NFKC').toLowerCase();
    return props.people().filter(p=>p.label.toLowerCase().includes(q) || p.handle?.toLowerCase().includes(q));
  });
  const category=createMemo(()=>{
    const at=trigger();
    if (at?.kind===undefined && at?.q) {
      if (people().length) return 'people';
      if (props.assistant?.() && assistantName.startsWith(at.q)) return 'assistant';
    }
    return at?.kind;
  });
  const needsName=()=>!trigger()?.q && (category()==='file' || category()==='docs');
  const scope=createMemo(():Scope|undefined=>{
    const kind=category();
    if (!kind || kind==='people' || kind==='assistant' || needsName()) return;
    return {kind,q:trigger()!.q,project:props.project() || '',session:props.session(),actor:props.actor()};
  });
  createEffect(scope,key=>{
    setResult(undefined);
    if (!key) return;
    const controller=new AbortController();
    const timer=window.setTimeout(()=>{
      void search(key,controller.signal).then(items=>{
        if (!controller.signal.aborted) setResult({scope:key,items,failed:false});
      },()=>{
        if (!controller.signal.aborted) setResult({scope:key,items:[],failed:true});
      });
    },180);
    return ()=>{clearTimeout(timer);controller.abort();};
  });
  const options=createMemo<Option[]>(()=>{
    const at=trigger(), kind=category();
    if (!at) return [];
    if (at.commands) return referenceHints.filter(([name])=>('/'+name).startsWith(at.raw.toLowerCase()))
      .map(([name,detail])=>({label:'/'+name,detail,command:name}));
    if (kind==='people') return people().map(person=>({...person,person}));
    if (kind==='assistant') return [{label:assistantName,item:{type:'assistant',id:'assistant',name:assistantName}}];
    if (kind) return (result()?.scope===scope()?result()?.items:undefined)?.map(item=>({label:item.name,detail:item.id.slice(0,8),item})) ?? [];
    const rows:Option[]=[];
    if (props.people) {
      // Bare @ can complete a participant immediately; keep the category for other assignees.
      if (at.kind===undefined && !at.q)
        for (const person of people()) if (person.joined) rows.push({...person,person});
      rows.push({kind:'people',label:'担当'});
    }
    if (props.assistant?.()) rows.push({label:assistantName,item:{type:'assistant',id:'assistant',name:assistantName}});
    for (const type of Object.keys(kinds) as Kind[]) {
      if (type==='assistant' || type==='file' && !(props.project() || props.actor())) continue;
      rows.push({label:kinds[type],kind:type,detail:referenceHints.find(([name])=>referenceCommands[name as keyof typeof referenceCommands]===type)?.[0]});
    }
    return rows;
  });
  const selected=()=>options()[index()]?.person?.disabled ? options().findIndex(o=>!o.person?.disabled) : index();
  function change(kind:Category|null) {
    const at=trigger();
    if (!at) return;
    setIndex(0);setTrigger({...at,kind});
    props.field().focus();
    document.getElementById(menuId)?.parentElement?.scrollTo?.({top:0});
  }
  function valid(field:HTMLTextAreaElement,at:Trigger) {
    return !field.readOnly && field.selectionStart===at.end && field.selectionEnd===at.end && field.value.slice(at.start,at.end)===at.raw;
  }
  function pick(option:Option) {
    const field=props.field(), at=trigger();
    if (!at || !valid(field,at)) return close();
    if (option.kind) return change(option.kind);
    if (option.person?.disabled) return;
    const item=option.item;
    const replacement=option.command ? '/'+option.command+' ' : option.person ? '@'+(option.person.handle??option.label)+' ' :
      item ? (props.replace ? props.replace(item) : token(item)+' ') : undefined;
    if (replacement===undefined) return;
    field.setRangeText(replacement,at.start,at.end,'end');
    props.select(field.value,item);
    close();
    if (option.command) input(field);
    field.focus();
  }
  function key(event:KeyboardEvent) {
    const at=trigger();
    if (!at || event.defaultPrevented || event.isComposing || event.keyCode===229 || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
    if (!valid(props.field(),at) || ['Home','End','ArrowLeft','ArrowRight'].includes(event.key)) return close();
    const rows=options();
    if (event.key==='Escape') category()?change(null):close();
    else if (event.key==='ArrowUp' || event.key==='ArrowDown') {
      let next=selected();
      for (let i=0;i<rows.length;i++) {
        next=(next+(event.key==='ArrowUp'?-1:1)+rows.length)%rows.length;
        if (!rows[next]?.person?.disabled) break;
      }
      setIndex(next);
      document.getElementById(menuId+next)?.scrollIntoView?.({block:'nearest'});
    } else if (event.key==='Enter' || event.key==='Tab') {
      const item=rows[selected()];
      if (item && !event.repeat) pick(item);
      else if (!item && event.key==='Tab') return;
    } else return;
    event.preventDefault();
  }
  const title=()=>{ const kind=category();return kind==='people'?'担当':kind?kinds[kind]:'参照の種類'; };
  function list() {
    return <Show when={trigger()}><div class={props.menuClass || style.commands} onMouseDown={e=>e.preventDefault()}>
      <div class={style.mentionHeader}>
        <Show when={category()}><button type="button" aria-label="種類に戻る" onClick={()=>change(null)}>←</button></Show>
        <span>{title()}</span><button type="button" onClick={close}>取消</button>
      </div>
      <div role="listbox" aria-label="参照候補" id={menuId}>
        <For each={options()}>{(option,at)=>
          <button type="button" role="option" tabindex="-1" id={menuId+at()} aria-selected={selected()===at()?'true':'false'}
            disabled={option.person?.disabled} title={option.item?.id} onClick={()=>pick(option)}>
            <span>{option.label}</span><small>{option.kind ? (option.detail?'/'+option.detail:'›') : option.detail}</small>
          </button>}
        </For>
      </div>
      <Show when={!options().length}><span role="status">{needsName()?title()+'を検索…':scope() && result()?.scope!==scope()?'候補を取得中…':
        result()?.failed?'候補を取得できませんでした。':'候補がありません'}</span></Show>
    </div></Show>;
  }
  return {input,key,list,close,trigger,menuId,active:()=>options()[selected()]?menuId+selected():undefined};
}

/** Keep the textarea as the focus owner. A reference trigger takes precedence over snippets. */
export function chatSuggestions(completion:ReturnType<typeof createCompletion>, mentions:ReturnType<typeof createMentions>) {
  function close() { completion.close(); mentions.close(); }
  function refresh(field:HTMLTextAreaElement) {
    if (field.disabled || field.readOnly || inChatCode(field)) return close();
    completion.input(field);
    mentions.input(field);
  }
  function key(e:KeyboardEvent & {currentTarget:HTMLTextAreaElement}) {
    if (e.defaultPrevented || e.isComposing || e.keyCode===229) return true;
    if (inChatCode(e.currentTarget)) { close(); return true; }
    completion.key(e);
    if (!e.defaultPrevented) mentions.key(e);
    return e.defaultPrevented;
  }
  return {refresh,close,key,menu:()=>mentions.trigger()?mentions.menuId:completion.menu(),
    active:()=>mentions.active() ?? completion.active()};
}
