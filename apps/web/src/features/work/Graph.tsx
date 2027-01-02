import { createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { Icon } from '../../Icon';
import { api, json, message, type ScreenProps } from '../../platform';
import { showModal } from '../../shell/layers';
import blue from '../../styles/blue.module.css';
import type { Schema } from './api';
import type { Work } from './store';
import script from '../../../../../shared/kohaku/graph.js?url';
import style from '../../../../../shared/kohaku/graph.css?url';
import license from '../../../../../shared/kohaku/LICENSE.txt?url';
import css from './Graph.module.css';

type Snapshot = Schema['ChatGraph'];
type Action = Schema['GraphAction'];

// Like Mermaid, the upstream UI has an opaque origin and no network access.
// Only the host knows the authenticated endpoint and the selected member.
function source() {
  const js=new URL(script,location.href).href;
  const sheet=new URL(style,location.href).href;
  return `<!doctype html><html lang="ja"><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; connect-src 'none'; script-src ${js}; style-src 'unsafe-inline' ${sheet}; img-src data: blob:; base-uri 'none'; form-action 'none'">
    <link rel="stylesheet" href="${sheet}"><body><div id="app"></div><script src="${js}"></script></body></html>`;
}

export function Graph(props:{screen:ScreenProps;chat:ReturnType<Work['chat']>;close:()=>void}) {
  const chatId=untrack(()=>props.chat.detail()!.id);
  const path='/api/aoidots/chats/'+encodeURIComponent(chatId)+'/graph';
  const [snapshot,setSnapshot]=createSignal<Snapshot>();
  const [members,setMembers]=createSignal<Snapshot['members']>([]);
  const [selected,setSelected]=createSignal('');
  const [error,setError]=createSignal('');
  const [notice,setNotice]=createSignal('');
  const [confirm,setConfirm]=createSignal(false);
  const [busy,setBusy]=createSignal(false);
  const current=()=>props.chat.members().find(m=>m.id===selected());
  const lifetime=new AbortController();
  const {signal}=lifetime;
  let dialog!:HTMLDialogElement;
  let timer:number|undefined, revision=0;
  let port:MessagePort|undefined;
  function send(data:Snapshot) {
    const theme=document.documentElement.dataset.theme;
    const dark=theme==='dark' || (theme!=='light' && !!window.matchMedia?.('(prefers-color-scheme: dark)').matches);
    port?.postMessage({type:'snapshot',data,dark});
  }
  async function read(member=selected()) {
    const request=++revision;
    clearTimeout(timer);
    try {
      const data=await api<Snapshot>(path+(member?'?member_id='+encodeURIComponent(member):'?overview=true'),{signal});
      if (signal.aborted || request!==revision) return;
      if (typeof data.graph.graph_id!=='string' || !data.graph.graph_id || data.member_id!==member ||
          (!member && (data.editable || data.graph.kind!=='work'))) {
        throw new Error('担当の構成を確認できませんでした');
      }
      if (snapshot()?.graph.graph_id===data.graph.graph_id) send(data);
      setSelected(data.member_id);
      setMembers(data.members);
      setSnapshot(data);
      timer=window.setTimeout(()=>void read(),member?1500:5000);
    } catch(reason) {
      if (signal.aborted || request!==revision) return;
      setError(message(reason));
      setSnapshot(undefined);
    }
  }
  function choose(id:string) {
    setSelected(id);
    setConfirm(false);
    setNotice('');
    setError('');
    setSnapshot(undefined);
    void read(id);
  }
  async function receive(channel:MessagePort, data:unknown) {
    if (signal.aborted || port!==channel || !data || typeof data!=='object') return;
    const {type,id,action,args,session}=data as Record<string,unknown>;
    if (type==='close') return props.close();
    if (type!=='action' || typeof id!=='number') return;
    const now=snapshot();
    if (!now?.editable || typeof session!=='string' || session!==now.graph.graph_id ||
        typeof action!=='string' || !args || typeof args!=='object' || Array.isArray(args)) {
      channel.postMessage({type:'result',id,error:'このグラフは変更できません'});
      return;
    }
    const body:Action={member_id:now.member_id,session_id:session,action,args:args as Action['args']};
    try {
      const result=await api(path,{...json('POST',body),signal});
      channel.postMessage({type:'result',id,result});
    } catch(reason) {
      channel.postMessage({type:'result',id,error:message(reason)});
    }
    if (!signal.aborted && port===channel) void read();
  }
  function Canvas() {
    let frame!:HTMLIFrameElement;
    onSettled(()=>{
      const timeout=window.setTimeout(()=>{
        ++revision;
        clearTimeout(timer);
        setError('グラフを開けませんでした');
        setSnapshot(undefined);
      },20000);
      function ready(event:MessageEvent) {
        if (!frame.contentWindow || event.source!==frame.contentWindow || event.origin!=='null' || event.data?.type!=='ready') return;
        window.removeEventListener('message',ready);
        clearTimeout(timeout);
        const {port1,port2}=new MessageChannel();
        port=port1;
        port1.onmessage=e=>void receive(port1,e.data);
        frame.contentWindow.postMessage({type:'init'},'*',[port2]);
        const data=snapshot();
        if (data) send(data);
      }
      window.addEventListener('message',ready);
      frame.srcdoc=source();
      return ()=>{
        clearTimeout(timeout);
        window.removeEventListener('message',ready);
        port?.close();
        port=undefined;
      };
    });
    // KT uses submit.prevent for Quick Add. The CSP blocks native form navigation.
    return <iframe ref={frame} title="KohakuTerrarium Graph" sandbox="allow-scripts allow-forms"/>;
  }
  async function control(stop:boolean) {
    if (busy() || !props.screen.online || !current()) return;
    const id=selected();
    setBusy(true);
    setNotice('');
    try {
      if (stop) {
        await props.screen.work!.api.member(chatId,id,{state:'stopped'});
        await props.chat.reload();
      } else await props.chat.send({text:'続けてください。',to:[id]});
      setConfirm(false);
      if (!signal.aborted) void read();
    } catch(reason) {setNotice(message(reason));}
    finally {setBusy(false);}
  }
  onSettled(()=>{
    showModal(dialog);
    void read();
    return ()=>{lifetime.abort();clearTimeout(timer);dialog.close();};
  });
  return <dialog ref={dialog} class={css.graph+' '+blue.accentBlue} aria-label="担当のグラフ"
    onCancel={ev=>{ev.preventDefault();props.close();}}>
    <header>
      <a href="https://github.com/Kohaku-Lab/KohakuTerrarium" target="_blank" rel="noopener noreferrer">KohakuTerrarium Graph</a>
      <a href={license} target="_blank" rel="noopener noreferrer">ライセンス</a>
      <Show when={members().length || selected()} fallback={<strong>担当全体</strong>}>
        <select aria-label="グラフの担当" disabled={busy()} value={selected()} onChange={e=>choose(e.currentTarget.value)}>
          <option value="" selected={!selected()}>担当全体</option>
          <For each={members()} keyed={m=>m.id}>{m=><option value={m().id} selected={selected()===m().id}>KT詳細 · {m().name}</option>}</For>
        </select>
      </Show>
      <Show when={selected() && snapshot() && !snapshot()?.editable}><span>閲覧のみ</span></Show>
      <Show when={snapshot() && current()}>{m=>
        <Show when={m().state==='stopped' || m().state==='resting'} fallback={
          <Show when={confirm()} fallback={<button onClick={()=>setConfirm(true)}>担当を止める</button>}>
            <button disabled={busy()} onClick={()=>setConfirm(false)}>やめる</button>
            <button class={css.danger} disabled={busy() || !props.screen.online} onClick={()=>control(true)}>この担当を止める</button>
          </Show>
        }>
          <button disabled={busy() || !props.screen.online} onClick={()=>control(false)}>続ける</button>
        </Show>
      }</Show>
      <button class="icon" aria-label="グラフを閉じる" title="閉じる" onClick={()=>props.close()}><Icon name="close"/></button>
    </header>
    <Show when={notice()}><div role="alert">{notice()}</div></Show>
    <Show when={snapshot()?.graph.graph_id} keyed fallback={
      <div class={css.state}>
        <Show when={error()} fallback={<span role="status">読み込んでいます…</span>}>
          <span role="alert">{error()}</span><button onClick={()=>choose(selected())}>再試行</button>
        </Show>
      </div>
    }><Canvas/></Show>
  </dialog>;
}
