import { onSettled } from 'solid-js';
import { covered, type Item, type View } from './space';
import type { Room } from './sync';
import type { Contact, Reaction } from './pose';
import type { Mood } from './dialogue';
import { latestPhotoId, readPhoto } from './mediaStore';
import { bindPointers } from './living/pointer';
import { Living } from './living/stage';

interface Props {
  owner:string; room:Room; view:View; action:Reaction; attending:boolean; watching:boolean;
  welcomeUntil:number;
  focus:{x:number;y:number;until:number}; burst:{at:number;contact:boolean};
  feeling?:{mood:Mood;strength:number}|undefined; energy?:number|undefined;
  sample:()=>{open:number;form:number;speaking:boolean};
  touch:(contact:Contact)=>void;
  zoom:(amount:number)=>void;
  pan:(to:{offset:number;rise:number})=>void;
  move:(item:Item,p:{x:number;z:number})=>void;
  use:(item:Item)=>void;
  doing:(label:string)=>void;
  ready:(capture:()=>Promise<Blob>)=>void;
  failed:()=>void;
}

/** The room of the life tab. Drawing and behaviour live in living/; this binds them to the page. */
export function Stage(props:Props) {
  let canvas!:HTMLCanvasElement;
  onSettled(()=>{
    let living:Living;
    try {living=new Living(canvas)} catch {props.failed();return}
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    let frame = 0, last = -1000, stopped = false, label = '', top = 0, measured = -Infinity;
    let photo:HTMLImageElement|undefined, photoUrl = '', current = '', pending = false, checked = -Infinity;
    async function updatePhoto() {
      if (pending||!window.indexedDB) return;
      pending = true;
      try {
        const id = await latestPhotoId(props.owner)??'';
        if (stopped||current===id) return;
        const data = id?await readPhoto(props.owner,id):undefined;
        if (stopped) return;
        if (photoUrl) URL.revokeObjectURL(photoUrl);
        current = id;photo = undefined;
        if (data) {
          const image = new Image();
          image.src = photoUrl = URL.createObjectURL(data);
          await image.decode();photo = image;
        }
      } catch { /* Storage errors are surfaced in the album. */ }
      finally {pending=false}
    }
    function render(now:number) {
      if (stopped) return;
      frame = requestAnimationFrame(render);
      const voice = props.sample();
      if (document.hidden||now-last<(reduced.matches&&!voice.speaking?120:15)||!canvas.clientWidth) return;
      last = now;
      if (now-checked>5000) {checked=now;void updatePhoto()}
      if (now-measured>300) {
        measured = now;
        const bar = canvas.closest('section')?.querySelector('header');
        top = bar?covered(bar.getBoundingClientRect(),canvas.getBoundingClientRect()):0;
      }
      living.frame(now,{room:props.room,view:props.view,action:props.action,attending:props.attending,watching:props.watching,
        welcomeUntil:props.welcomeUntil,focus:props.focus,burst:props.burst,voice,feeling:props.feeling,energy:props.energy,
        photo,reduced:reduced.matches,top});
      if (living.label!==label) {label=living.label;props.doing(label)}
    }
    const unbind = bindPointers(canvas,{
      living,editing:()=>props.view.editing?props.view.selected:undefined,reduced:()=>reduced.matches,
      touch:contact=>props.touch(contact),zoom:amount=>props.zoom(amount),
      pan:(dx,dy)=>props.pan(living.pan(props.view,dx,dy)),home:()=>props.pan({offset:0,rise:0}),
      move:(item,p)=>props.move(item,p),use:item=>props.use(item),
    });
    props.ready(()=>new Promise<Blob>((resolve,reject)=>canvas.toBlob(b=>b?resolve(b):reject(new Error('撮影できませんでした。')),'image/png')));
    frame = requestAnimationFrame(render);
    return ()=>{
      stopped = true;cancelAnimationFrame(frame);unbind();living.dispose();
      if (photoUrl) URL.revokeObjectURL(photoUrl);
    };
  });
  return <canvas ref={canvas} aria-label="ヒメの部屋"/>;
}
