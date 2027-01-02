import { api, wsUrl } from '../../platform';
import type { Work } from './store';
import type { Schema } from './api';
import { applyRoomEvent, loadRooms } from '../notifications/rooms';

/** The conversation our own connection is opened on: AoiDots when the person has it, else their latest one. */
async function ownSession(work:Work|undefined,signal:AbortSignal) {
  if (work) {
    const thread = await api<Schema['AoidotsThreadOut']>('/api/aoidots/thread',{signal}).catch(()=>undefined);
    if (thread?.session_id) return thread.session_id;
  }
  const page = await api<{conversations:{id:string}[]}>('/api/conversations?limit=1',{signal});
  return page.conversations[0]?.id;
}

// Follow just one authenticated session. Only open our own while no conversation is connected.
export function listen(work:Work|undefined,signal:AbortSignal) {
  let active:WebSocket|undefined, fallback:WebSocket|undefined;
  let timer:number|undefined, failures=0;
  const shared = new Set<WebSocket>();
  function reconnect() { void loadRooms(); void work?.reconnect(); }
  function schedule() {
    if (signal.aborted || active || timer!==undefined || !navigator.onLine) return;
    timer = window.setTimeout(async()=>{
      timer=undefined;
      if (active || signal.aborted) return;
      try {
        const session = await ownSession(work,signal);
        if (active || fallback || signal.aborted) return;
        if (!session) { failures++;schedule();return; }
        fallback = new WebSocket(wsUrl('/ws?session_id='+encodeURIComponent(session)));
        observe(fallback);
      } catch { failures++; schedule(); }
    },Math.min(20000,500*2**failures));
  }
  function observe(socket:WebSocket) {
    socket.addEventListener('open',()=>{
      const previous=active;
      if (socket!==fallback) shared.add(socket);
      active = shared.values().next().value ?? socket;
      if (active!==fallback) fallback?.close();
      failures=0;
      if (active!==previous) reconnect();
    },{signal});
    socket.addEventListener('message',event=>{
      if (active!==socket || typeof event.data!=='string') return;
      let payload;
      try { payload=JSON.parse(event.data); } catch { return; }
      if (typeof payload?.type==='string' && payload.type.startsWith('chat.')) {
        applyRoomEvent(payload);
        work?.apply(payload);
      }
    },{signal});
    socket.addEventListener('close',()=>{
      shared.delete(socket);
      if (socket===fallback) { fallback=undefined; failures++; }
      if (socket===active) {
        active=shared.values().next().value;
        if (active) reconnect();
      }
      schedule();
    },{signal});
  }
  window.addEventListener('aoitalk-session-socket',e=>observe((e as CustomEvent<WebSocket>).detail),{signal});
  window.addEventListener('online',()=>{reconnect();schedule();},{signal});
  signal.addEventListener('abort',()=>{clearTimeout(timer);fallback?.close();},{once:true});
  schedule();
}