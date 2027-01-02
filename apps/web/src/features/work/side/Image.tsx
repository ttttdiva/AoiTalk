import { createSignal, onSettled, Show, untrack } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { Icon } from '../../../Icon';
import { Failed } from '../Failed';
import { pointAt } from '../point';
import type { SideProps } from '../Side';
import { Skeleton } from '../Skeleton';
import { createAsset, Visual, type View } from './visual';
import css from './visual.module.css';

type Area=[number,number,number,number];
type Point=[number,number];
const clamp=(n:number,max=1)=>Math.max(0,Math.min(max,n));

export function rectangle([x,y]:Point,[a,b]:Point):Area {
  const left=clamp(Math.min(x,a)), top=clamp(Math.min(y,b));
  return [left,top,clamp(Math.max(x,a))-left,clamp(Math.max(y,b))-top];
}

export function adjust([x,y,w,h]:Area,key:string,resize:boolean):Area {
  const dx=key==='ArrowLeft' ? -.02 : key==='ArrowRight' ? .02 : 0;
  const dy=key==='ArrowUp' ? -.02 : key==='ArrowDown' ? .02 : 0;
  return resize ? [x,y,clamp(Math.max(.01,w+dx),1-x),clamp(Math.max(.01,h+dy),1-y)]
    : [clamp(x+dx,1-w),clamp(y+dy,1-h),w,h];
}

function crop(image:HTMLImageElement,[x,y,w,h]:Area) {
  const canvas=document.createElement('canvas');
  const ratio=Math.min(1,1280/Math.max(w,h));
  canvas.width=Math.max(1,Math.round(w*ratio));
  canvas.height=Math.max(1,Math.round(h*ratio));
  canvas.getContext('2d')?.drawImage(image,x,y,w,h,0,0,canvas.width,canvas.height);
  return new Promise<Blob|null>(resolve=>canvas.toBlob(resolve));
}

export function Picture(props:{view:View; mode?:JSX.Element; pointing?:boolean}) {
  const view=untrack(()=>props.view), {made,target}=view;
  const file=createAsset(view);
  const initial=target?.kind==='image'?target.area:target?.kind==='screen' && !target.selector && target.box && target.window
    ? target.box.map((v,i)=>v/target.window![i%2]!) : null;
  const [zoom,setZoom]=createSignal(1);
  const [pointing,setPointing]=createSignal(untrack(()=>!!props.pointing));
  const [area,setArea]=createSignal<Area|undefined>(initial?.length===4 ? initial as Area : undefined);
  const [ready,setReady]=createSignal(false);
  let start:Point|undefined, image!:HTMLImageElement, frame!:HTMLDivElement, button!:HTMLButtonElement;
  function position(event:PointerEvent):Point {
    const rect=image.getBoundingClientRect();
    return [(event.clientX-rect.left)/rect.width,(event.clientY-rect.top)/rect.height];
  }
  function finish(box:Area,anchor:{x:number;y:number}) {
    const width=image.naturalWidth, height=image.naturalHeight;
    const pixels=box.map((v,i)=>Math.round(v*(i%2?height:width))) as Area;
    const [x,y,w,h]=pixels;
    const label=made.title.slice(0,245)+' 第'+made.version+'版';
    const quote=label+'（'+width+'×'+height+'） 左上 ('+x+', '+y+') から '+w+'×'+h+' px';
    setArea(box);
    setPointing(false);
    button.focus({preventScroll:true});
    if (made.kind==='screen') {
      pointAt({kind:'screen',own:false,made_id:made.id,label,quote,box:pixels,window:[width,height],
        route:made.key.slice(0,1000)},{anchor,picture:crop(image,pixels)});
    } else {
      pointAt({kind:'image',made_id:made.id,path:made.path??null,label,quote,area:box},{anchor});
    }
  }
  function key(event:KeyboardEvent) {
    if (event.isComposing || !pointing()) return;
    if (event.key==='Escape') {
      event.preventDefault();
      start=undefined;
      setPointing(false);
      setArea(undefined);
      button.focus();
      return;
    }
    if (!ready() || event.target!==frame) return;
    const box=area()??[.4,.4,.2,.2];
    if (event.key.startsWith('Arrow')) {
      event.preventDefault();
      setArea(adjust(box,event.key,event.shiftKey));
      requestAnimationFrame(()=>{frame.querySelector('i')?.scrollIntoView?.({block:'nearest',inline:'nearest'});});
    } else if (event.key==='Enter') {
      event.preventDefault();
      const rect=image.getBoundingClientRect();
      finish(box,{x:rect.left+box[0]*rect.width,y:rect.top+box[1]*rect.height});
    }
  }
  onSettled(()=>{
    window.addEventListener('keydown',key,true);
    return ()=>window.removeEventListener('keydown',key,true);
  });
  return <>
    <div class={css.bar}>
      {view.versions}
      {props.mode}
      <div class={css.zoom}>
        <button aria-label="縮小" title="縮小" disabled={zoom()<=.5} onClick={()=>setZoom(z=>z-.5)}>−</button>
        <button aria-label="倍率を戻す" title="倍率を戻す" onClick={()=>setZoom(1)}>{zoom()*100}%</button>
        <button aria-label="拡大" title="拡大" disabled={zoom()>=5} onClick={()=>setZoom(z=>z+.5)}>＋</button>
      </div>
      <Show when={made.kind==='screen'}>

        <button title="別窓で開く" aria-label="別窓で開く"
          onClick={()=>window.open(view.api.contentUrl(made.id),'_blank','noopener,noreferrer')}><Icon name="external"/></button>
      </Show>
      <button ref={button} class={css.point} aria-pressed={pointing()?'true':'false'} disabled={!ready()}
        onClick={()=>{
          if (!pointing()) {
            frame.focus();
            if (!area()) setArea([.4,.4,.2,.2]);
          } else setArea(undefined);
          setPointing(v=>!v);
        }}>指す</button>
    </div>
    <Show when={file.error()}><Failed reason={file.error()} retry={file.load}/></Show>
    <Show when={!ready() && !file.error()}><Skeleton/></Show>
    <Show when={file.asset() && !file.error()}>
      <div class={css.stage}>
        <div class={css.picture} ref={frame} tabindex="0" role="group" aria-label="画像の範囲" data-pointing={pointing()}
          style={{width:zoom()*100+'%'}}
          onPointerDown={e=>{
            if (!pointing() || e.button!==0 || !e.isPrimary) return;
            frame.setPointerCapture(e.pointerId);
            start=position(e);
            setArea(undefined);
          }}
          onPointerMove={e=>{
            if (start && frame.hasPointerCapture(e.pointerId)) setArea(rectangle(start,position(e)));
          }}
          onPointerCancel={()=>{start=undefined;setArea(undefined);}}
          onPointerUp={e=>{
            if (!start || !frame.hasPointerCapture(e.pointerId)) return;
            const [x,y]=position(e);
            const box=rectangle(start,[x,y]);
            start=undefined;
            setArea(box[2]*image.naturalWidth<1 || box[3]*image.naturalHeight<1
              ? [clamp(x-.05,.9),clamp(y-.05,.9),.1,.1]:box);
          }} onClick={e=>{
            const box=area();
            if (pointing() && e.detail && box) finish(box,{x:e.clientX,y:e.clientY});
          }}>
          <img ref={image} alt={made.title} src={file.asset()} draggable="false"
            onLoad={()=>{setReady(true);view.seen();if (props.pointing) frame.focus();}}
            onError={()=>{setReady(false);file.setError('画像を開けませんでした。');}}/>
          <Show when={area()}>{box=><i aria-hidden="true" class={css.mark}
            style={{left:box()[0]*100+'%',top:box()[1]*100+'%',width:box()[2]*100+'%',height:box()[3]*100+'%'}}/>}</Show>
        </div>
      </div>
    </Show>
  </>;
}

export default function Image(props:SideProps) {
  return <Visual {...props}>{view=><Picture view={view}/>}</Visual>;
}
