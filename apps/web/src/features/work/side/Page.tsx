import { createSignal, onSettled, Show, untrack } from 'solid-js';
import { Icon } from '../../../Icon';
import { Failed } from '../Failed';
import { pointAt } from '../point';
import type { SideProps } from '../Side';
import { Skeleton } from '../Skeleton';
import { Picture } from './Image';
import { capture, visibleText } from './picture';
import { createAsset, Visual, type View } from './visual';
import css from './visual.module.css';

export function developmentUrl(value:string) {
  try {
    const url=new URL(value);
    const port=Number(url.port);
    if (url.origin!==location.origin && url.origin==='http://127.0.0.1:'+port &&
        value.startsWith(url.origin) && port>=1024 && port!==3000 && port!==3002 &&
        !url.username && !url.password) return url.href;
  } catch { /* A local file key is not a URL. */ }
}

// Mirror the saved page's CSP inside srcdoc. The parent can inspect this inert frame;
// scripts run only in the separate, opaque-origin development frame.
export function savedPage(markup:string) {
  const doc=document.implementation.createHTMLDocument('');
  doc.documentElement.innerHTML=markup;
  for (const node of doc.querySelectorAll('script,meta,base,iframe,frame,object,embed,link,template')) node.remove();
  for (const node of doc.querySelectorAll('[href],[autofocus],[contenteditable]')) {
    node.removeAttribute('href');
    node.removeAttribute('autofocus');
    node.removeAttribute('contenteditable');
  }
  const policy=doc.createElement('meta');
  policy.httpEquiv='Content-Security-Policy';
  policy.content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'";
  doc.head.prepend(policy);
  return '<!doctype html>'+doc.documentElement.outerHTML;
}

function selector(node:Element):string {
  const parts=[];
  for (let item:Element|null=node;item && item.localName!=='html';item=item.parentElement) {
    if (item.id) {
      parts.unshift('#'+CSS.escape(item.id));
      break;
    }
    const index=item.parentElement?Array.from(item.parentElement.children).indexOf(item)+1:1;
    parts.unshift(item.localName+':nth-child('+index+')');
  }
  return parts.join(' > ').slice(0,2000);
}

function PageView(props:{view:View;close:()=>void}) {
  const view=untrack(()=>props.view), {made}=view;
  const live=developmentUrl(made.key.replace(/^screen:/,'')) || developmentUrl(made.url??'');
  const screenshot=!!made.mime?.startsWith('image/');
  const [mode,setMode]=createSignal(screenshot && !(view.target?.kind==='screen' && view.target.selector)?'picture':'saved');
  const [pointing,setPointing]=createSignal(false);
  const [width,setWidth]=createSignal('100%');
  const [mark,setMark]=createSignal<DOMRect>();
  let frame!:HTMLIFrameElement, button!:HTMLButtonElement, current:Element|undefined;
  function highlight(node?:Element) {
    current=node;
    setMark(node?.getBoundingClientRect());
  }
  function change(value:string) {
    highlight();
    setPointing(false);
    setMode(value);
  }
  function send(node:Element) {
    const box=node.getBoundingClientRect(), outer=frame.getBoundingClientRect();
    const text=visibleText(node);
    const component=(node.getAttribute('aria-label') || node.getAttribute('alt') || node.localName).slice(0,300);
    const label=(text || component).slice(0,100);
    highlight();
    setPointing(false);
    button.focus({preventScroll:true});
    pointAt({kind:'screen',own:false,made_id:made.id,route:made.key.slice(0,1000),component,selector:selector(node),text,
      label,quote:made.title+' 第'+made.version+'版 › '+component+' '+text,
      box:[box.x,box.y,box.width,box.height],window:[frame.clientWidth,frame.clientHeight]},
      {anchor:{x:outer.x+box.x,y:outer.y+box.y},picture:capture(node)});
  }
  function key(event:KeyboardEvent) {
    if (event.isComposing) return;
    if (event.key==='Escape') {
      event.preventDefault();
      if (!pointing()) return props.close();
      highlight();
      setPointing(false);
      button.focus();
    } else if (pointing() && event.key==='Enter' && current) {
      event.preventDefault();
      send(current);
    } else if (pointing() && event.key.startsWith('Arrow')) {
      event.preventDefault();
      const nodes=Array.from(frame.contentDocument?.body.querySelectorAll('*')??[]).filter(n=>n.getClientRects().length);
      const next=event.key==='ArrowDown' || event.key==='ArrowRight';
      const index=current?nodes.indexOf(current):next?-1:nodes.length;
      const node=nodes[index+(next?1:-1)];
      if (node) {
        node.scrollIntoView({block:'nearest',inline:'nearest'});
        highlight(node);
      }
    }
  }
  function loaded() {
    const doc=frame.contentDocument;
    if (!doc?.body) return;
    view.seen();
    const target=view.target;
    if (target?.kind==='screen' && target.selector) {
      try {
        const node=doc.querySelector(target.selector);
        if (node) {
          node.scrollIntoView({block:'nearest',inline:'nearest'});
          highlight(node);
        }
      } catch { /* The original selector may no longer be valid. */ }
    }
    doc.addEventListener('keydown',key);
    doc.addEventListener('scroll',()=>highlight(current),true);
    doc.addEventListener('click',event=>event.preventDefault(),true);
  }
  function hit(event:MouseEvent) {
    const rect=frame.getBoundingClientRect();
    return frame.contentDocument?.elementFromPoint(event.clientX-rect.x,event.clientY-rect.y)??undefined;
  }
  const modes=()=> <Show when={screenshot || live}>
    <select aria-label="表示する画面" value={mode()} onChange={e=>change(e.currentTarget.value)}>
      <Show when={screenshot}><option value="picture">保存画像</option></Show>
      <option value="saved">保存画面</option>
      <Show when={live}><option value="live">開発サーバー</option></Show>
    </select>
  </Show>;
  return <Show when={mode()!=='picture'} fallback={<Picture view={view} mode={modes()} pointing={pointing()}/>}>
    {_shown=>{
      const file=createAsset(view,true);
      onSettled(()=>{
        const escape=(event:KeyboardEvent)=>{if (pointing() && event.key==='Escape') key(event);};
        window.addEventListener('keydown',escape,true);
        return ()=>window.removeEventListener('keydown',escape,true);
      });
      return <>
        <div class={css.bar}>
          {view.versions}
          {modes()}
          <select aria-label="画面の幅" value={width()} onChange={e=>{highlight();setWidth(e.currentTarget.value);}}>
            <option value="100%">枠の幅</option><option value="1280px">PC</option><option value="390px">スマホ</option>
          </select>

          <button aria-label="別窓で開く" title="別窓で開く" onClick={()=>window.open(
            mode()==='live'?live:view.api.contentUrl(made.id,screenshot?{path:'index.html'}:{}),'_blank','noopener,noreferrer')}>
            <Icon name="external"/>
          </button>
          <button ref={button} class={css.point} aria-pressed={pointing()?'true':'false'} disabled={mode()==='saved' && !file.asset()}
            title={mode()==='live'?'保存した版で指す':'指す'}
            onKeyDown={e=>{if (pointing()) key(e);}}
            onClick={()=>{
              highlight();
              if (mode()==='live') setMode(screenshot?'picture':'saved');
              setPointing(v=>!v);
            }}>指す</button>
        </div>
        <Show when={mode()==='saved' && file.loading()}><Skeleton/></Show>
        <Show when={mode()==='saved' && file.error()}><Failed reason={file.error()} retry={file.load}/></Show>
        <div class={css.stage}>
          <div class={css.page} style={{width:width()}}>
            <Show when={mode()==='live'} fallback={
              <Show when={file.asset()} keyed>{markup=>
                <iframe ref={el=>{frame=el;el.addEventListener('load',loaded);}} sandbox="allow-same-origin" title={made.title} referrerpolicy="no-referrer"
                  srcdoc={savedPage(markup)}/>
              }</Show>
            }>
              <iframe sandbox="allow-scripts" title={made.title} referrerpolicy="no-referrer" src={live}/>
            </Show>
            <Show when={mode()==='saved' && file.asset() && pointing()}>
              <div class={css.picker} aria-hidden="true" onPointerMove={event=>highlight(hit(event))}
                onPointerLeave={()=>highlight()}
                onWheel={e=>frame.contentWindow?.scrollBy(e.deltaX,e.deltaY)}
                onClick={event=>{const node=hit(event);if (node) send(node);}}/>
            </Show>
            <Show when={mark()}>{box=><i class={css.mark} aria-hidden="true"
              style={{left:box().x+'px',top:box().y+'px',width:box().width+'px',height:box().height+'px'}}/>}</Show>
          </div>
        </div>
      </>;
    }}
  </Show>;
}

export default function Page(props:SideProps) {
  return <Visual {...props}>{view=><PageView view={view} close={props.close}/>}</Visual>;
}
