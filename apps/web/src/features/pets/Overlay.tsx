import { createEffect, createMemo, createSignal, onSettled, Show } from 'solid-js';
import { clamp, DEFAULT_PREFERENCES, lookFrame, motionForPhase, type PetMotion, type PetPreferences } from '../../../../../frontend/src/lib/pets/codex-pet';
import { ambientReaction, createHeadRub, createPetPokes, PET_IDLE_NAP_MS, PET_PARTICLE_MS, rubReaction, type PetReaction } from '../../../../../frontend/src/lib/pets/pet-interactions';
import { mountPetRenderer } from '../../../../../frontend/src/lib/pets/pet-renderer';
import { createPetSound } from '../../../../../frontend/src/lib/pets/pet-sound';
import css from './pets.module.css';

export function Sprite(props: {image:Blob; label:string; motion:PetMotion; look?:number; reduced:boolean}) {
  let canvas!: HTMLCanvasElement;
  const [failed,setFailed] = createSignal(false);
  const [renderer,setRenderer] = createSignal<ReturnType<typeof mountPetRenderer>>();
  createEffect(() => props.image, image => {
    setFailed(false);
    const engine = mountPetRenderer(canvas,image,() => setFailed(true));
    setRenderer(engine);
    return () => engine.dispose();
  });
  createEffect(() => ({engine:renderer(), motion:props.motion, look:props.look ?? 0, reduced:props.reduced}),
    state => state.engine?.update(state));
  return <>
    <canvas class={css.sprite} ref={canvas} role="img" aria-label={props.label} hidden={failed()}/>
    <Show when={failed()}><span role="alert">画像を表示できません。</span></Show>
  </>;
}

type Position = {x:number;y:number};
type Drag = Position & {id:number; clientX:number; clientY:number; last:number};
const arrows = new Map<string,Position>([
  ['ArrowLeft',{x:-16,y:0}], ['ArrowRight',{x:16,y:0}], ['ArrowUp',{x:0,y:-16}], ['ArrowDown',{x:0,y:16}],
]);
const symbols = {happy:'♫',love:'♥',busy:'…',annoyed:'!',success:'✓',error:'!',sleep:'Zzz',curious:'?'};

export function Overlay(props:{image:Blob;label:string;phase:string;prefs:PetPreferences;change:(patch:Partial<PetPreferences>)=>void}) {
  const viewport = () => ({width:window.innerWidth,height:window.innerHeight});
  const [bounds,setBounds] = createSignal(viewport());
  const [reduced,setReduced] = createSignal(false);
  const [look,setLook] = createSignal<number>();
  const [reaction,setReaction] = createSignal<PetReaction>();
  const [moving,setMoving] = createSignal<(Position & {motion:PetMotion})>();
  const rub = createHeadRub(), poke = createPetPokes(), sound = createPetSound();
  let drag: Drag|undefined;
  let suppressed = false;
  let clear: number|undefined;
  let last = Date.now();
  const activity = createMemo(() => motionForPhase(props.phase));
  const working = () => activity() === 'running' || activity() === 'waiting';
  createEffect(activity, motion => {
    if (motion === 'failed' || motion === 'waving') react({motion,emotion:motion==='failed'?'error':'success'});
    else if (motion !== 'idle') setReaction(undefined);
  });
  const still = () => reduced() || props.prefs.reduceMotion;
  const size = createMemo(() => Math.max(32,Math.min(props.prefs.size,bounds().width-16,(bounds().height-80)*192/208)));
  const maxX = () => Math.max(0,bounds().width-size()-16);
  const maxY = () => Math.max(0,bounds().height-size()*208/192-76);
  const x = () => clamp(moving()?.x ?? props.prefs.x*maxX(),0,maxX());
  const y = () => clamp(moving()?.y ?? props.prefs.y*maxY(),0,maxY());
  function save(px:number,py:number) {
    props.change({x:maxX()?clamp(px/maxX(),0,1):0,y:maxY()?clamp(py/maxY(),0,1):0});
  }
  function react(value:PetReaction|null, click=false) {
    if (!value) return;
    window.clearTimeout(clear);
    setReaction(value);
    if (click && props.prefs.sound) void sound.unlock().then(() => sound.play(value.emotion));
    if (value.emotion !== 'sleep') clear = window.setTimeout(() => setReaction(undefined),PET_PARTICLE_MS);
  }
  onSettled(() => {
    const media = window.matchMedia('(prefers-reduced-motion: reduce)');
    const update = () => setReduced(media.matches);
    const resize = () => setBounds(viewport());
    const wake = () => { last = Date.now(); if (reaction()?.emotion === 'sleep') setReaction(undefined); };
    const follow = (e:PointerEvent) => {
      wake();
      if (!still() && props.prefs.followPointer && !drag && e.pointerType==='mouse')
        setLook(lookFrame(e.clientX-x()-8-size()/2,e.clientY-y()-60-size()*104/192));
    };
    const leave = () => setLook(undefined);
    const idle = window.setInterval(() => {
      if (document.hidden || working() || still() || !props.prefs.ambient || drag) return;
      react(Date.now()-last >= PET_IDLE_NAP_MS ? {emotion:'sleep'} : ambientReaction(Math.random()));
    },30000);
    update();
    media.addEventListener('change',update);
    window.addEventListener('resize',resize);
    window.addEventListener('pointermove',follow,{passive:true});
    window.addEventListener('keydown',wake);
    document.documentElement.addEventListener('pointerleave',leave);
    return () => {
      window.clearInterval(idle);
      window.clearTimeout(clear);
      sound.close();
      media.removeEventListener('change',update);
      window.removeEventListener('resize',resize);
      window.removeEventListener('pointermove',follow);
      window.removeEventListener('keydown',wake);
      document.documentElement.removeEventListener('pointerleave',leave);
    };
  });
  function stop(e:PointerEvent,cancel:boolean) {
    if (!drag || drag.id!==e.pointerId) return;
    if (!cancel && moving()) save(drag.x+e.clientX-drag.clientX,drag.y+e.clientY-drag.clientY);
    suppressed = cancel || !!moving();
    drag = undefined;
    setMoving(undefined);
  }
  return <div class={css.overlay} data-testid="pet-overlay"
    style={{left:(8+x())+'px',top:(60+y())+'px',width:size()+'px'}}>
    <button class={css.close} aria-label="ペットを非表示" title="ペットを非表示"
      onClick={() => props.change({enabled:false})}>×</button>
    <button class={css.handle} type="button" aria-label={props.label+'の移動・手振り・なでる'}
      onPointerDown={e => {
        if (e.button!==0 || !e.isPrimary) return;
        suppressed=false;
        rub.reset();
        drag={id:e.pointerId,x:x(),y:y(),clientX:e.clientX,clientY:e.clientY,last:e.clientX};
        e.currentTarget.setPointerCapture(e.pointerId);
      }}
      onPointerMove={e => {
        if (!drag) {
          const box=e.currentTarget.getBoundingClientRect();
          if (e.pointerType==='mouse' && !e.buttons && !still() &&
              rub.move((e.clientX-box.left)/box.width,(e.clientY-box.top)/box.height,performance.now())) react(rubReaction(activity()));
          return;
        }
        if (drag.id!==e.pointerId || (!moving() && Math.hypot(e.clientX-drag.clientX,e.clientY-drag.clientY)<=4)) return;
        setMoving({x:drag.x+e.clientX-drag.clientX,y:drag.y+e.clientY-drag.clientY,
          motion:e.clientX>=drag.last?'running-right':'running-left'});
        drag.last=e.clientX;
      }} onPointerLeave={() => rub.reset()} onPointerUp={e => stop(e,false)}
      onLostPointerCapture={e => stop(e,true)} onPointerCancel={e => stop(e,true)}
      onClick={e => { if (!suppressed || !e.detail) react(poke(activity(),Date.now()),true); suppressed=false; }}
      onKeyDown={e => {
        if (e.isComposing || e.keyCode===229 || e.altKey || e.ctrlKey || e.metaKey || drag) return;
        const delta=arrows.get(e.key);
        if (!delta && e.key!=='Home') return;
        e.preventDefault();
        e.stopPropagation();
        if (delta) save(x()+delta.x,y()+delta.y);
        else props.change({x:DEFAULT_PREFERENCES.x,y:DEFAULT_PREFERENCES.y});
      }}>
      <Sprite image={props.image} label={props.label} reduced={still()} look={look() ?? 0}
        motion={moving()?.motion ?? reaction()?.motion ?? (working() ? activity() : props.prefs.followPointer && look()!=null && !still()?'look':'idle')}/>
    </button>
    <Show when={props.prefs.emotions && !still() && reaction()}>{value =>
      <span aria-hidden="true" class={css.emotion}>{symbols[value().emotion]}</span>}
    </Show>
  </div>;
}
