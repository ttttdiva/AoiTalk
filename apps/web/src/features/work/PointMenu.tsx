import { createSignal, onSettled, Show, untrack } from 'solid-js';
import { message, type Route } from '../../platform';
import { stableId } from '../../stableId';
import { showFeedback } from '../../shell/copyFeedback';
import { showModal } from '../../shell/layers';
import { point, setPoint, setPointEnabled, startPointing, stopPointing } from './point';
import { side } from './Side';
import type { Work } from './store';
import css from './side/point.module.css';

export function PointMenu(props:{work:Work;route:Route;navigate:(section:string,id:string)=>boolean}) {
  const notify=(text:string,id?:string)=>
    showFeedback(text,id?{actions:[{label:'開く',run:()=>void props.navigate('work',id)}]}:{});
  onSettled(()=>{
    setPointEnabled(true);
    const shortcut=(e:KeyboardEvent)=>{
      if (!e.isComposing && e.altKey && e.shiftKey && !e.metaKey && !e.ctrlKey && e.key.toLowerCase()==='f') {
        e.preventDefault();
        if (!e.repeat) startPointing();
      }
    };
    window.addEventListener('keydown',shortcut,true);
    return ()=>{
      window.removeEventListener('keydown',shortcut,true);
      setPointEnabled(false);
      stopPointing();
    };
  });
  return <>
    <Show when={point()} keyed>{item=>{
      let dialog!:HTMLDialogElement, input!:HTMLInputElement;
      const [error,setError]=createSignal('');
      const [busy,setBusy]=createSignal(false);
      const target=item.target;
      const own=target.kind==='screen' && target.own;
      const current=untrack(()=>props.route.section==='work' && props.route.id!=='new'?props.route.id:undefined);
      const made='made_id' in target && target.made_id;
      const controller=new AbortController();
      const anchor=item.anchor instanceof Element?item.anchor.getBoundingClientRect():item.anchor;
      const origin=document.activeElement;
      let sending=false;
      let picture:string|undefined;
      let request=stableId();
      let previous='';
      function close() {
        dialog.close();
        setPoint(undefined);
        if (origin instanceof HTMLElement && origin.isConnected) origin.focus({preventScroll:true});
      }
      onSettled(()=>{
        const place=()=>{
          if (!anchor || matchMedia('(max-width:760px)').matches) {
            dialog.style.left=dialog.style.top=dialog.style.margin='';
            return;
          }
          const bottom=anchor instanceof DOMRect?anchor.bottom:anchor.y;
          const top=bottom+dialog.offsetHeight+16>innerHeight?anchor.y-dialog.offsetHeight-8:bottom+8;
          dialog.style.margin='0';
          dialog.style.left=Math.max(8,Math.min(anchor.x,innerWidth-dialog.offsetWidth-8))+'px';
          dialog.style.top=Math.max(8,Math.min(top,innerHeight-dialog.offsetHeight-8))+'px';
        };
        showModal(dialog);
        place();
        input.focus({preventScroll:true});
        const observer=typeof ResizeObserver==='undefined'?null:new ResizeObserver(place);
        observer?.observe(dialog);
        window.addEventListener('resize',place,{signal:controller.signal});
        return ()=>{observer?.disconnect();controller.abort();dialog.close();};
      });
      async function copy() {
        try {
          await navigator.clipboard.writeText(target.quote||target.label);
          close();
          notify('コピーしました');
        } catch {setError('コピーできませんでした。');}
      }
      async function submit(mode:'fix'|'ask') {
        if (sending) return;
        sending=true;
        setBusy(true);
        setError('');
        const text=input.value.trim() || (mode==='fix'?'ここを直してください。':'ここについて教えてください。');
        if (previous && previous!==text) request=stableId();
        previous=text;
        try {
          if (target.kind==='screen' && item.picture && !picture && !(import.meta.env.DEV && new URLSearchParams(location.search).get('fake')==='1')) {
            const blob=await item.picture;
            if (blob) {
              const {upload}=await import('../chat/conversation');
              picture=(await upload(new File([blob],'screen.png',{type:'image/png'}),null,controller.signal)).path;
            }
          }
          if (controller.signal.aborted) return;
          const ref=target.kind==='screen' && picture?{...target,picture}:target;
          if (own || (!made && !current && input.value.trim())) {
            // own selects the installation's repository on the server. No client filesystem path is trusted.
            const chat=await props.work.api.start({client_message_id:request,text,refs:[ref]});
            if (controller.signal.aborted) return;
            props.work.apply({type:'chat.changed',chat});
            const name=(chat.members_full??chat.members)?.find(m=>m.state==='running')?.label;
            notify(name?name+' が始めました':'チャットを作りました',chat.id);
            close();
            return;
          }
          let id=current;
          if (made) {
            const list=await props.work.api.versions(made);
            id=list.made.find(v=>v.id===made)?.chat_id;
            if (!id) {setError('作ったチャットが見つかりません。');return;}
          }
          if (controller.signal.aborted) return;
          if (id && (input.value.trim() || made)) {
            const row=await props.work.api.say(id,{client_message_id:request,text,refs:[ref]});
            if (controller.signal.aborted) return;
            props.work.apply({type:'chat.message',chat_id:id,message:row});
            close();
            if (id!==current) notify('送りました',id);
            if (id===current && side.current() && matchMedia('(max-width:760px)').matches) side.close();
            return;
          }
          const thread=props.work.chat(id||'new');
          const draft=thread.draft();
          if ((draft.refs?.length??0)>=20) {setError('一度に指せるのは20件までです。');return;}
          if (!id && !props.navigate('work','new')) {close();return;}
          thread.setDraft({...draft,text:draft.text||text,refs:[...draft.refs??[],ref]});
          close();
          if (id && side.current() && matchMedia('(max-width:760px)').matches) side.close();
          requestAnimationFrame(()=>document.querySelector<HTMLElement>('[data-work-composer]')?.focus());
        } catch(reason) {
          setError(message(reason));
        } finally {
          sending=false;
          setBusy(false);
        }
      }
      return <dialog ref={dialog} class={css.menu} aria-label="指した所" onCancel={e=>{e.preventDefault();if (!sending) close();}}>
        <form onSubmit={e=>{e.preventDefault();void submit(item.mode??'fix');}}>
          <strong title={target.label}>{target.label}</strong>
          <Show when={target.kind==='diff'}><code class={css.snippet}>{target.quote}</code></Show>
          <Show when={target.kind==='screen' && target.source}>{source=><small title={source()}>{source()}</small>}</Show>
          <input ref={input} aria-label="頼むこと" placeholder={own?'ここをどう直しますか':'どうしますか'} readonly={busy()}
            onKeyDown={e=>{if (e.key==='Enter' && (e.isComposing || e.keyCode===229)) e.preventDefault();}}/>
          <Show when={error()}><p role="alert">{error()}</p></Show>
          <div class={css.actions}>
            <button class="primary" disabled={busy()}>{busy()?'送信中…':own?'送る':item.mode==='ask'?'聞く':'直す'}</button>
            <Show when={!own}>
              <button type="button" disabled={busy()} onClick={()=>submit(item.mode==='ask'?'fix':'ask')}>{item.mode==='ask'?'直す':'聞く'}</button>
              <button type="button" disabled={busy()} onClick={copy}>コピー</button>
            </Show>
            <button type="button" disabled={busy()} onClick={close}>閉じる</button>
          </div>
        </form>
      </dialog>;
    }}</Show>
  </>;
}
