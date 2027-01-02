import { createSignal } from 'solid-js';
import { message } from '../../platform';
import { stableId } from '../../stableId';
import { kanban, workApi, type Ask, type Change, type ChatDetail, type ChatEvent, type ChatMessage, type ChatRow,
  type Limits, type Schema, type Today, type WorkApi } from './api';

export type Draft = Omit<Schema['ChatSay'],'client_message_id'>;
export type Line = ChatMessage & {sending?:boolean; failure?:string};
type Stream = {run_id:string; member_id:string; text:string};
const newer = (a:string,b:string) => Date.parse(a)>Date.parse(b);

// PostgreSQL orders messages by timestamp (including microseconds), then id.
function compare(a:ChatMessage,b:ChatMessage) {
  const micros=(at:string)=>Number(at.match(/\.\d{3}(\d{1,3})/)?.[1]?.padEnd(3,'0') ?? 0);
  return Date.parse(a.at)-Date.parse(b.at) || micros(a.at)-micros(b.at) || (a.id<b.id?-1:a.id>b.id?1:0);
}

function thread(key:string,actor:string,api:WorkApi,identify:(info:ChatDetail)=>void) {
  const [detail,setDetail] = createSignal<ChatDetail>();
  const [messages,setMessages] = createSignal<Line[]>([]);
  const [streams,setStreams] = createSignal<Stream[]>([]);
  const [loading,setLoading] = createSignal(key!=='new');
  const [error,setError] = createSignal('');
  const [moreBefore,setMoreBefore] = createSignal(false);
  const storage = 'aoitalk:work:'+actor+':'+key;
  function restore():Draft {
    try {
      const saved = JSON.parse(sessionStorage.getItem(storage) ?? 'null');
      if (typeof saved?.text==='string') return saved;
    } catch { /* storage may be unavailable */ }
    return {text:''};
  }
  let latest = restore();
  const [draft,updateDraft] = createSignal<Draft>(latest);
  function setDraft(value:Draft) {
    latest=value;
    updateDraft(value);
    try { sessionStorage.setItem(storage,JSON.stringify(value)); } catch { /* keep in memory */ }
  }
  const gone = new Set<string>(), finished = new Set<string>();
  const pending = new Map<string,Schema['ChatSay']>();
  const sending = new Set<string>(), withdrawing = new Set<string>();
  const submitting = new Set<string>();
  let revision = 0;
  let saving = 0;
  // A live event can jump over pages that have not been fetched yet.
  let loadedTail:ChatMessage|undefined;
  function merge(rows:ChatMessage[], replaceFrom?:ChatMessage|null) {
    for (const row of rows) {
      if (row.run_id) finished.add(row.run_id);
      if (row.client_message_id) pending.delete(row.client_message_id);
    }
    setStreams(items=>items.filter(item=>!finished.has(item.run_id)));
    setMessages(previous=>{
      const incoming = new Set(rows.map(row=>row.id));
      const items = previous.filter(m=>replaceFrom===undefined || m.sending || m.failure ||
        replaceFrom && compare(m,replaceFrom)<0 || incoming.has(m.id));
      const byId = new Map(items.map((m,i)=>[m.id,i]));
      for (const row of rows) {
        if (gone.has(row.id)) continue;
        const index = byId.get(row.id) ?? (row.client_message_id ? byId.get(row.client_message_id) : undefined);
        if (index===undefined) {
          byId.set(row.id,items.length);
          items.push(row);
        } else {
          const prior = items[index]!;
          const heard = prior.reads?.filter(r=>r.state==='heard')??[];
          items[index] = heard.length ? {...row,can_withdraw:false,
            reads:[...heard,...(row.reads??[]).filter(r=>!heard.some(h=>h.member_id===r.member_id))]} : row;
        }
      }
      // Acknowledgements replace the optimistic bubble in place.
      if (rows.length===1 && rows[0]?.client_message_id && previous.some(m=>m.id===rows[0]?.client_message_id)) return items;
      return items.sort(compare);
    });
  }
  async function load(older=false) {
    if (key==='new' || (older && (loading() || !moreBefore()))) return;
    const ticket = ++revision;
    const confirmed = saving;
    setLoading(true);
    setError('');
    try {
      const streaming = streams();
      const saved = messages().filter(m=>!m.sending && !m.failure);
      const first = older && saved[0];
      const [info,page] = await Promise.all([api.detail(key),api.messages(key,first ? {before:first.id} : {})]);
      if (ticket!==revision) return;
      setDetail(prev=>prev && newer(prev.updated_at,info.updated_at) ? prev : info);
      // A stopped or failed attempt may end without a final message. Only
      // reconcile streams already present when this snapshot was requested.
      for (const stream of streaming) {
        if (!info.members_full?.some(m=>m.state==='running' && m.run_id===stream.run_id)) finished.add(stream.run_id);
      }
      identify(info);
      // Fill any gap left by a long disconnect before joining the previously loaded history.
      const tail = loadedTail;
      let start = page.messages[0];
      while (!older && tail && start && page.more_before && compare(start,tail)>0) {
        const prior=await api.messages(key,{before:start.id});
        if (ticket!==revision) return;
        if (!prior.messages.length || prior.messages[0]!.id===start.id) break;
        page.messages.unshift(...prior.messages);
        page.more_before=prior.more_before;
        start=prior.messages[0];
      }
      const keep = !older && page.more_before && start && saved.some(m=>compare(start!,m)>0);
      merge(page.messages,older || confirmed!==saving ? undefined : page.more_before ? start : null);
      if (!older) loadedTail=page.messages.at(-1);
      if (!keep) setMoreBefore(page.more_before);
    } catch (reason) {
      if (ticket===revision) setError(message(reason));
    } finally { if (ticket===revision) setLoading(false); }
  }
  function remove(id:string) {
    gone.add(id);
    setMessages(items=>items.filter(m=>m.id!==id));
  }
  async function withdraw(id:string) {
    if (withdrawing.has(id) || !messages().find(m=>m.id===id)?.can_withdraw) return;
    withdrawing.add(id);
    try { await api.withdraw(key,id); remove(id); }
    finally { withdrawing.delete(id); }
  }
  async function retry(id:string) {
    const data = pending.get(id);
    if (!data || sending.has(id)) return;
    sending.add(id);
    setMessages(items=>items.map(m=>m.id===id ? {...m,sending:true,failure:''} : m));
    try {
      const row=await api.say(key,data);
      ++saving;
      merge([row]);
    }
    catch (reason) {
      setMessages(items=>items.map(m=>m.id===id ? {...m,sending:false,failure:message(reason)} : m));
    } finally { sending.delete(id); }
  }
  function edit(id:string) {
    const data = pending.get(id);
    if (!data || sending.has(id)) return;
    const current = latest;
    const {client_message_id:_,...value} = data;
    const occupied=current.text || current.refs?.length || current.attachments?.length || current.reply_to || current.to?.length;
    if (occupied && JSON.stringify(current)!==JSON.stringify(value)) return false;
    pending.delete(id);
    remove(id);
    setDraft(value);
    return true;
  }
  function send(value = latest) {
    if (key==='new' || (!value.text.trim() && !value.refs?.length && !value.attachments?.length)) return;
    const fingerprint=JSON.stringify(value);
    if (submitting.has(fingerprint)) return;
    submitting.add(fingerprint);
    const id = stableId();
    pending.set(id,{...value,client_message_id:id});
    if (value===latest) setDraft({text:''});
    const reply = messages().find(m=>m.id===value.reply_to);
    setMessages(items=>[...items,{id,at:new Date().toISOString(),by:'owner',handle:'本人',logo:'',kind:'say',
      text:value.text,refs:value.refs??[],attachments:value.attachments??[],reply_to:reply??null,
      client_message_id:id,sending:true,can_withdraw:false}]);
    return retry(id).finally(()=>submitting.delete(fingerprint));
  }
  function apply(e:ChatEvent) {
    if (e.type==='chat.stream' && e.run_id && e.delta && !finished.has(e.run_id)) {
      const run = e.run_id;
      setStreams(items=>items.some(s=>s.run_id===run)
        ? items.map(s=>s.run_id===run ? {...s,text:s.text+e.delta} : s)
        : [...items,{run_id:run,member_id:e.member_id??'',text:e.delta!}]);
      return;
    }
    if (e.type==='chat.stream') return;
    ++revision;
    if (e.message) merge([e.message]);
    if (e.type==='chat.gone' && e.message_id) remove(e.message_id);
    if (e.member) {
      const member=e.member;
      setDetail(prev=>{
        if (!prev) return prev;
        const members=prev.members_full??[];
        const prior=members.find(m=>m.id===member.id);
        if (prior && member.turns<=prior.turns) return prev;
        return {...prev,members_full:prior?members.map(m=>m.id===member.id?member:m):[...members,member]};
      });
    }
    const row=e.chat;
    if (row) {
      const prev=detail();
      if (prev && newer(prev.updated_at,row.updated_at)) return;
      if (row.status==='cancelled') {
        for (const stream of streams()) finished.add(stream.run_id);
        setStreams([]);
      }
      setDetail(current=>current && {...current,...row});
    }
  }
  return {detail,members:()=>detail()?.members_full??[],messages,streams,loading,error,moreBefore,
    reload:()=>load(),older:()=>load(true),draft,setDraft,send,retry,edit,withdraw,apply,
    reconnect:()=>{setStreams([]);return load();}};
}

export function createWork(actor='',api:WorkApi=workApi) {
  const [chats,setChats] = createSignal<ChatRow[]>([]);
  const [taskRevision,refreshTasks]=createSignal(0);
  const [today,setToday] = createSignal<Today>();
  const [asks,setAsks] = createSignal<Ask[]>([]);
  const [loading,setLoading] = createSignal(false);
  const [error,setError] = createSignal('');
  const [more,setMore] = createSignal(false);
  const [limits,setLimits] = createSignal<Limits>();
  const [updating,setUpdating] = createSignal(false);
  const [limitsError,setLimitsError] = createSignal('');
  const [paused,setPaused] = createSignal<boolean>();
  let checking = false;
  async function updateLimits(change?:Change) {
    if (checking || change && !limits()?.can_update) return;
    checking=true;
    setUpdating(true);
    setLimitsError('');
    try {
      const value = import.meta.env.DEV && new URLSearchParams(location.search).get('fake') === '1'
        ? {max_concurrent:8, max_concurrent_limit:10, paused:false, can_update:true, ...limits(), ...change}
        : await kanban(change);
      setLimits(value);
      setPaused(value.paused);
      if (change?.paused===false) void reload();
    } catch {
      setLimitsError(change ? '設定を保存できませんでした。' : '設定を読み込めませんでした。');
    } finally {
      checking=false;
      setUpdating(false);
    }
  }
  const threads = new Map<string,ReturnType<typeof thread>>();
  const versions = new Map<string,Ask>();
  let revision = 0;
  function chat(id:string) {
    let current = threads.get(id);
    if (!current) {
      current = thread(id,actor,api,info=>{
        if (!threads.has(id)) return;
        for (const alias of [info.id,info.card_id]) if (!threads.has(alias)) threads.set(alias,opened);
      });
      threads.set(id,current);
      const opened=current;
      queueMicrotask(()=>{if (threads.has(id)) void opened.reload();});
    }
    return current;
  }
  function updateAsks(values:Ask[]) {
    for (const value of values) {
      const old = versions.get(value.id);
      if (!old || old.version<value.version || (old.version===value.version && old.state==='open')) versions.set(value.id,value);
    }
    const open = [...versions.values()].filter(a=>a.state==='open');
    setAsks(open);
    setToday(day=>day && {...day,asks:open});
  }
  async function reload() {
    const ticket = ++revision;
    setLoading(true);
    setError('');
    const results = await Promise.allSettled([api.chats(),api.today()]);
    if (ticket!==revision) return;
    const [list,day] = results;
    // Today includes every open question. Query them separately only if the dashboard failed.
    const values = day.status==='fulfilled' ? day.value?.asks : await api.asks().catch(()=>undefined);
    if (ticket!==revision) return;
    if (list.status==='fulfilled' && Array.isArray(list.value?.chats)) {
      const previous = new Map(chats().map(row=>[row.id,row]));
      setChats(list.value.chats.map(row=>{
        const old = previous.get(row.id);
        return old && newer(old.updated_at,row.updated_at) ? old : row;
      }));
      setMore(list.value.more);
    }
    if (day.status==='fulfilled' && Array.isArray(day.value?.asks)) {
      setToday(day.value);
      if (!checking) setPaused(day.value.paused);
    }
    if (Array.isArray(values)) {
      for (const [id,ask] of versions) if (ask.state==='open' && !values.some(a=>a.id===id)) versions.set(id,{...ask,state:'withdrawn'});
      updateAsks(values);
    }
    for (const result of results) if (result.status==='rejected') setError(message(result.reason));
    setLoading(false);
  }
  const dirty = new Set<ReturnType<typeof thread>>();
  let timer:number|undefined;
  function apply(event:ChatEvent) {
    // An id-only change follows the commit of the linked task.
    if (event.type==='chat.changed' && event.chat_id && !event.chat) {
      refreshTasks(n=>n+1);
      return;
    }
    const id = event.chat_id ?? event.chat?.id ?? event.ask?.chat_id ?? event.made?.chat_id;
    const current = id && threads.get(id);
    if (current) current.apply(event);
    if (event.type==='chat.stream') return;
    if (event.ask) updateAsks([event.ask]);
    const row = event.chat;
    if (row) setChats(items=>{
      const old = items.find(item=>item.id===row.id);
      return old && newer(old.updated_at,row.updated_at) ? items : [row,...items.filter(item=>item.id!==row.id)];
    });
    // Member, diary and made events carry no mutation sequence. Read committed state.
    ++revision;
    if (current) dirty.add(current);
    timer ??= window.setTimeout(()=>{
      timer=undefined;
      void reload();
      for (const item of dirty) void item.reload();
      dirty.clear();
    },100);
  }
  let starting:Promise<ChatDetail>|undefined;
  let request:{signature:string;id:string}|undefined;
  function start(value:Omit<Schema['ChatStart'],'client_message_id'>) {
    const signature=JSON.stringify(value);
    if (starting) return request?.signature===signature ? starting :
      Promise.reject(new Error('別の依頼を送信中です。送信が終わってからもう一度お試しください。'));
    if (request?.signature!==signature) request={signature,id:stableId()};
    starting=api.start({...value,client_message_id:request.id}).then(info=>{
      request=undefined;
      apply({type:'chat.changed',chat:info});
      return info;
    }).finally(()=>{starting=undefined;});
    return starting;
  }
  function reconnect() {
    refreshTasks(n=>n+1);
    for (const item of new Set(threads.values())) void item.reconnect();
    return reload();
  }
  return {api,chats,today,taskRevision,asks,chat,start,more,loading,error,reload,reconnect,apply,
    limits,updating,limitsError,paused,updateLimits,
    dispose:()=>{++revision;clearTimeout(timer);threads.clear();}};
}
export type Work = ReturnType<typeof createWork>;
