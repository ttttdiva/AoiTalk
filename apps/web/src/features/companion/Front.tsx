import { createEffect, createSignal, onSettled, Show, untrack } from 'solid-js';
import { api, basePath, json } from '../../platform';
import { himeSlug } from './voice';
import type { Gesture } from './dialogue';
import type { CompanionReaction } from './feeling';
import type { LineMap } from './lines';
import type { R18State } from './r18';
import css from './room.module.css';

interface Subject { id:string; slug:string; name:string }
/** A line and/or a gesture for the front model. An empty text only moves it. */
export interface FrontSay {
  seq: number;
  text: string;
  mood: string;
  strength: number;
  gesture: Gesture;
  face?: string | undefined;
  motion?: string | undefined;
  voiced?: boolean | undefined;
  captionOnly?: boolean | undefined;
}
/** Signals that the active voice ended (or was cleared immediately). */
export interface FrontSaid {
  seq: number;
  clear?: boolean | undefined;
}

/** The Hime state of this conversation. Ambiguous candidates are never guessed. */
export async function findHime(session:string, signal?:AbortSignal) {
  const path = '/api/conversations/' + encodeURIComponent(session) + '/character-engine';
  const {characters} = await api<{characters:Subject[]}>(path,signal?{signal}:{});
  const slug = himeSlug(characters);
  const matches = characters.filter(c=>c.slug===slug);
  const id = matches.length===1 && matches[0]?.id;
  return id ? {id, path:path+'/'+encodeURIComponent(id)} : null;
}

export async function readReaction(session:string, signal:AbortSignal) {
  const hime = await findHime(session,signal);
  if (!hime) return null;
  const data = await api<CompanionReaction>(hime.path+'/companion',{signal});
  return data.version===1 && data.session_id===session && data.character_id===hime.id ? data : null;
}

/** Keeps a front touch in the character's memory, relationship and emotion. */
export async function sendTouch(session:string, touch:{part:unknown; reaction:unknown}) {
  const hime = await findHime(session);
  if (hime) await api(hime.path+'/touch',json('POST',{part:touch.part,reaction:touch.reaction}));
}

/** How far the room's floating bars cover the frame, so the model stays clear of them. */
export function covered(frame:HTMLElement) {
  const area = frame.getBoundingClientRect(), inset = {top:0,bottom:0};
  for (const bar of frame.closest('section')?.querySelectorAll(':scope > header, :scope > nav, :scope > aside') ?? []) {
    const box = bar.getBoundingClientRect();
    // A column of buttons at the side leaves the height to her.
    if (bar.localName==='nav' && box.bottom-box.top>box.right-box.left) continue;
    if (box.right<=area.left || box.left>=area.right || box.bottom<=area.top || box.top>=area.bottom) continue;
    // A side panel stands beside the frame; only a narrow room puts it over the lower part.
    if (bar.localName==='aside' && Math.min(box.right,area.right)-Math.max(box.left,area.left)<(area.right-area.left)/2) continue;
    if (bar.localName==='header') inset.top = Math.max(0,box.bottom-area.top);
    else inset.bottom = Math.max(inset.bottom,area.bottom-box.top);
  }
  return inset;
}

/** What the front page shows: a named range, or an empty name and a free zoom (1 = the whole figure). */
export type FrontRange = 'full'|'knee'|'upper'|'face'|'room';
export interface FrontView { view:FrontRange|''; zoom:number }
/** How the 3D model spends its time: the ways on offer, the chosen one, and what it is doing right now. */
export interface FrontLife { now:string; doing:string; choices:{id:string;label:string}[] }
export type FrontMove = (to:{view:FrontRange}|{zoom:number}|{life:string})=>void;

/** The pages with a model to look at and touch. They share one script and one message contract. */
const pages = {front:'正面ホーム',front3d:'3Dモデル',front3d112:'3Dモデル（112）',front3d113:'3Dモデル（113）',front3db:'3Dモデル（琴葉葵）'};
/** The 3D models on offer in the 3D tab: 108 (room life), 112 (rigged, normal-map), 113 (rigged, expressions and motions) and Aoi (view only, no rig). */
export type Model3d = '108'|'112'|'113'|'aoi';
export const model3dPages:Record<Model3d,'front3d'|'front3d112'|'front3d113'|'front3db'> = {'108':'front3d','112':'front3d112','113':'front3d113','aoi':'front3db'};

/** The 3D model is not part of every distribution, nor served by a server older than this client. */
export async function hasModel3d():Promise<Model3d[]> {
  const found = await Promise.all((Object.keys(model3dPages) as Model3d[]).map(async model => {
    const page = await fetch(`${basePath()}/${model3dPages[model]}/index.html`).catch(()=>null);
    return page?.ok && (await page.text()).includes('model.js') ? model : null;
  }));
  return found.filter((model):model is Model3d => !!model);
}

/** 112 paints its own opaque ground and takes the colour from its address. */
const ground = ()=>{
  const {theme} = document.documentElement.dataset;
  const dark = theme==='dark' || theme!=='light' && typeof matchMedia==='function' && matchMedia('(prefers-color-scheme: dark)').matches;
  return dark ? '1a2744' : 'dfeafa';
};
/** The look of the page inside the room: the scenery shows through, and her line has the room's own bubble.
 * The files of the page are shared with Mobile, so the room dresses them from outside. */
const dress = `
html,body{background:transparent!important}
output{box-sizing:border-box;max-width:min(560px,calc(100% - 40px))!important;padding:13px 24px 14px!important;border-radius:20px!important;
  background:light-dark(#fffffff0,#101b36e6)!important;color:light-dark(#1c2a45,#f2f7ff)!important;
  border:1px solid light-dark(#b9cfee,#7fb2f059);box-shadow:0 10px 34px #050b1c59;font-size:16.5px;line-height:1.65;overflow-wrap:anywhere}
output::after{border-bottom-color:light-dark(#fffffff0,#101b36e6)!important}
`;

export function Front(props:{session:string; page?:keyof typeof pages; say?:FrontSay|undefined; said?:FrontSaid|undefined; lines?:LineMap|undefined; bars?:boolean; muted?:boolean;
  mouth?:(()=>({open:number;form:number;wide?:number;round?:number;speaking:boolean}))|undefined;
  speaking?:boolean;
  thinking?:boolean;
  typing?:boolean;
  talkingZoom?:boolean;
  /** The room the page itself draws around her (113). */
  room?:{scene:string;light:string;weather:string}|undefined;
  /** R-18 state for the 113 page: wardrobe and shape sliders. */
  r18?:R18State|undefined;
  /** Receives the way to move the view, and then every change of it. */
  control?:(move:FrontMove)=>void; viewed?:(view:FrontView)=>void; lived?:(life:FrontLife)=>void;
  /** Called when the front model picks a stocked line by id. */
  onLineUsed?:(id:string,text:string,recorded:boolean)=>void;
  /** The engine's state each time it is read, for the room behind this page. */
  state?:(value:CompanionReaction|null)=>void}) {
  let loaded=false, queued:FrontSay|undefined, tries=0;
  let lastSaySeq=0, lastSaidSeq=0;
  const [failed,setFailed]=createSignal(false);
  const sendSay=(say:FrontSay)=>{
    lastSaySeq=say.seq;
    if(loaded)frame.contentWindow?.postMessage({type:'companion-say',...say},'*');
    else queued=say;
  };
  const sendSaid=(said:FrontSaid)=>{
    lastSaidSeq=said.seq;
    if(said.clear&&(!queued||queued.seq<said.seq))queued=undefined;
    if(loaded&&!(said.clear&&lastSaySeq>said.seq)){
      frame.contentWindow?.postMessage({type:'companion-said',...(said.clear?{clear:true}:{})},'*');
    }
  };
  createEffect(()=>({say:props.say,said:props.said}),({say,said})=>{
    const newSay=say&&say.seq>lastSaySeq?say:undefined;
    const newSaid=said&&said.seq>lastSaidSeq?said:undefined;
    if(newSay&&newSaid){
      if(newSaid.seq<newSay.seq){sendSaid(newSaid);sendSay(newSay)}
      else{sendSay(newSay);sendSaid(newSaid)}
    }else if(newSay){
      sendSay(newSay);
    }else if(newSaid){
      sendSaid(newSaid);
    }
  });
  const pushLines=(lines=untrack(()=>props.lines))=>{
    if(loaded&&lines)frame.contentWindow?.postMessage({type:'companion-lines',lines},'*');
  };
  createEffect(()=>props.lines,pushLines);
  let frame!: HTMLIFrameElement;
  const kind=untrack(()=>props.page??'front'), page=`${basePath()}/${kind}/index.html`+(kind==='front3d112'?'?bg='+ground():kind==='front3d113'?'?embed&view=full':'');
  const [dressed,setDressed]=createSignal(false);
  function layout() {
    if (loaded) frame.contentWindow?.postMessage({type:'companion-layout',...covered(frame)},'*');
  }
  /** The page itself can arrive while its scripts do not: a gate or a dropped line in between. */
  function complete() {
    try {
      const win = frame.contentWindow as {himeModel?:unknown;__MODEL__?:unknown;__MODEL2__?:unknown;__MODEL_B64?:unknown;document?:Document}|null;
      // 112 and 113 have no himeModel; their pages mark themselves ready once the model is drawn.
      return kind==='front3d113' ? !!win?.__MODEL__ && !!win?.__MODEL2__ && !!win.document?.body.classList.contains('ready')
        : kind==='front3d112' ? !!win?.__MODEL__ && !!win.document?.body.classList.contains('ready')
        : kind==='front3db' ? !!win?.__MODEL_B64 && !!win.document?.body.classList.contains('ready')
        : !!win?.himeModel;
    } catch {return false}
  }
  /** The model's script arrived, even if it has not finished drawing yet (112 parses after load). */
  function present() {
    try {
      const win = frame.contentWindow as {himeModel?:unknown;__MODEL__?:unknown;__MODEL2__?:unknown;__MODEL_B64?:unknown}|null;
      return !!(win?.himeModel || win?.__MODEL__ || win?.__MODEL_B64);
    } catch {return false}
  }
  function reload() {setFailed(false);frame.src=page}
  createEffect(()=>props.bars,()=>{requestAnimationFrame(layout)});
  function mute(muted=false) {if (loaded) frame.contentWindow?.postMessage({type:'companion-mute',muted},'*')}
  createEffect(()=>props.muted,mute);
  function sendState(thinking=false, typing=false, talkingZoom=false) {
    if (loaded) frame.contentWindow?.postMessage({type:'companion-state',thinking,typing,talkingZoom},'*');
  }
  createEffect(()=>({thinking:!!props.thinking,typing:!!props.typing,talkingZoom:!!props.talkingZoom}),
    s=>{sendState(s.thinking,s.typing,s.talkingZoom)});
  createEffect(()=>!!props.speaking,speaking=>{
    if (!speaking) {
      if (loaded) frame.contentWindow?.postMessage({type:'companion-mouth',open:0,form:0,wide:0,round:0,speaking:false},'*');
      return;
    }
    let raf=0;
    const step=()=>{
      if (loaded) {
        const m=props.mouth?.()??{open:0,form:0,speaking:false};
        const msg=m.wide!==undefined&&m.round!==undefined
          ? {type:'companion-mouth',open:m.open,form:m.form,wide:m.wide,round:m.round,speaking:m.speaking}
          : {type:'companion-mouth',open:m.open,form:m.form,speaking:m.speaking};
        frame.contentWindow?.postMessage(msg,'*');
      }
      raf=requestAnimationFrame(step);
    };
    raf=requestAnimationFrame(step);
    return ()=>{
      cancelAnimationFrame(raf);
      if (loaded) frame.contentWindow?.postMessage({type:'companion-mouth',open:0,form:0,wide:0,round:0,speaking:false},'*');
    };
  });
  const furnish=(room=untrack(()=>props.room))=>{if (loaded&&room) frame.contentWindow?.postMessage({type:'companion-room',...room},'*')};
  createEffect(()=>props.room&&({scene:props.room.scene,light:props.room.light,weather:props.room.weather}),furnish);
  const dressR18=(r18=untrack(()=>props.r18))=>{if (loaded&&r18) frame.contentWindow?.postMessage({type:'companion-r18',...r18},'*')};
  createEffect(()=>props.r18&&({...props.r18}),dressR18);
  onSettled(()=>{
    const controller = new AbortController();
    let timer:number|undefined, again:number|undefined;
    if (kind === 'front3d113') {
      // キーを押した時点では、まだ iframe にフォーカスがない場合がある。
      // 同一オリジンのキー状態は同期で渡す。直後の pointerdown で左右連動を確定するため。
      const send = (down:boolean) => {
        const page = frame.contentWindow as (Window & { receiveLinkKey?:(down:boolean)=>void }) | null;
        page?.receiveLinkKey?.(down);
      };
      const options = {signal:controller.signal};
      window.addEventListener('keydown', e => {
        if (e.code !== 'KeyA' || e.repeat || e.isComposing || e.ctrlKey || e.metaKey || !props.r18?.enabled) return;
        if (e.target instanceof HTMLElement && (e.target.isContentEditable || e.target.matches('textarea,input:not([type=range]),select'))) return;
        send(true);
      }, options);
      window.addEventListener('keyup', e => { if (e.code === 'KeyA') send(false); }, options);
      window.addEventListener('blur', () => send(false), options);
    }
    // One at a time in touch order. Leaving the tab does not drop a touch already made,
    // and a conversation without an enabled state simply records nothing.
    let sending = Promise.resolve();
    function touched(event:MessageEvent) {
      const data = event.data, session = props.session;
      if (event.source!==frame.contentWindow) return;
      if (data?.type==='companion-line-used' && typeof data.id==='string') {
        props.onLineUsed?.(data.id,String(data.text??''),!!data.recorded);
        return;
      }
      if (data?.type!=='companion-touch' || session==='offline') return;
      sending = sending.then(()=>sendTouch(session,data)).catch(()=>{});
    }
    window.addEventListener('message',touched);
    function viewed(event:MessageEvent) {
      const data = event.data;
      if (event.source!==frame.contentWindow) return;
      if (data?.type==='companion-life' && Array.isArray(data.choices)) props.lived?.({now:data.now,doing:data.doing,choices:data.choices});
      if (data?.type!=='companion-zoom' || !Number.isFinite(data.zoom)) return;
      props.viewed?.({view:['full','knee','upper','face','room'].includes(data.view)?data.view:'',zoom:data.zoom});
    }
    window.addEventListener('message',viewed);
    props.control?.(to=>frame.contentWindow?.postMessage({type:'companion-view',...to},'*'));
    const resized = new ResizeObserver(layout);
    resized.observe(frame);
    async function refresh() {
      if (controller.signal.aborted || props.session==='offline') return;
      const state = await readReaction(props.session,controller.signal).catch(()=>null);
      if (controller.signal.aborted) return;
      frame.contentWindow?.postMessage(state,'*');
      props.state?.(state);
      timer=window.setTimeout(()=>void refresh(),10000);
    }
    let waits=0;
    /** As soon as the page has a body: she appears when she is drawn, not when every script has come. */
    function dressUp() {
      try {
        const page = frame.contentDocument;
        if (!page?.body || page.URL==='about:blank') return false;
        if (!page.querySelector('[data-room-dress]')) {
          const style = page.createElement('style');
          style.dataset['roomDress'] = '';style.textContent = kind==='front3d113' ? dress+'html{color-scheme:light dark}' : dress;
          page.head.append(style);
        }
      } catch { /* The page keeps its own look. */ }
      setDressed(true);
      return true;
    }
    const dressing = window.setInterval(()=>{if (dressUp()) clearInterval(dressing)},60);
    function arrived() {
      dressUp();
      clearInterval(dressing);
      setDressed(true);
      if (!complete()) {
        // Scripts present but still parsing: wait for the model instead of reloading it away.
        if (present() && waits++<120) {again=window.setTimeout(arrived,500);return}
        waits=0;
        if (tries++<2) again=window.setTimeout(reload,1500);
        else setFailed(true);
        return;
      }
      waits=0;
      tries=0;
      // The page also reloads itself after losing the GPU: it needs the layout again, not a second poll.
      const first=!loaded;
      loaded=true;
      layout();
      mute(untrack(()=>props.muted));
      sendState(untrack(()=>!!props.thinking),untrack(()=>!!props.typing),untrack(()=>!!props.talkingZoom));
      furnish();
      dressR18();
      pushLines();
      if (!first) return;
      const initialSay=untrack(()=>props.say);
      const initialSaid=untrack(()=>props.said);
      const clearedInitial=!!(initialSay&&initialSaid?.clear&&initialSaid.seq>initialSay.seq);
      const say=queued??(lastSaySeq===0&&!clearedInitial?initialSay:undefined);
      if(say){
        lastSaySeq=Math.max(lastSaySeq,say.seq);
        frame.contentWindow?.postMessage({type:'companion-say',...say},'*');
      }
      queued=undefined;
      void refresh();
    }
    frame.addEventListener('load',arrived);
    // A cached page can be there before this listener: its load event does not come again.
    try {
      const page = frame.contentDocument;
      if (page?.readyState==='complete' && page.URL!=='about:blank') arrived();
    } catch { /* Not our page: the load event tells. */ }
    return ()=>{controller.abort();resized.disconnect();clearInterval(dressing);clearTimeout(timer);clearTimeout(again);frame.removeEventListener('load',arrived);
      window.removeEventListener('message',touched);window.removeEventListener('message',viewed)};
  });
  // Our own page, so no sandbox: a sandboxed frame has an opaque origin, its scripts are then requested
  // without the SameSite cookies, and every gated route answers 401 and leaves it loading for ever.
  return <>
    <Show when={!dressed()}><p class={css.calling} role="status">{kind==='front3d113'?'character-01 を読み込んでいます…':'ヒメを呼んでいます…'}</p></Show>
    <iframe class={css.front} data-dressed={dressed()||undefined} ref={frame} title={pages[kind]} src={page}/>
    <Show when={failed()}><div class={css.frontFailed} role="alert">
      <p>{kind==='front3d113'?'character-01 を読み込めませんでした。':'ヒメを読み込めませんでした。'}</p><button onClick={()=>{tries=0;reload()}}>再試行</button>
    </div></Show>
  </>;
}
