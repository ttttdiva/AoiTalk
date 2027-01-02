import { createEffect, createSignal, For, onSettled } from 'solid-js';
import { backdrop } from './backdrop';
import { scenery } from './living/poses';
import { wall, type Light } from './living/scenery';
import type { Room } from './sync';
import css from './scenery.module.css';

/** The light and the weather of a moment, by the same rules as the room of the life tab. */
export function skyOf(room:Pick<Room,'light'|'weather'>, date = new Date()) {
  const hour = date.getHours();
  const light:Light = room.light!=='auto'?room.light:hour<6||hour>=19?'night':hour>=16?'evening':'day';
  const weather = room.weather!=='auto'?room.weather:date.getDate()%5===0?(date.getMonth()===0?'snow':'rain'):'clear';
  return {light,weather} as const;
}

const pictures = new Map<Light,Promise<HTMLImageElement>>();
function picture(light:Light) {
  let found = pictures.get(light);
  if (!found) {
    const image = new Image();
    image.src = scenery('room-'+light)!;
    found = image.decode().then(()=>image);
    found.catch(()=>pictures.delete(light));
    pictures.set(light,found);
  }
  return found;
}

/** Paints a place into the canvas: her room with the sky behind its window, or the view outdoors. */
async function paint(canvas:HTMLCanvasElement, scene:Room['scene'], light:Light, weather:'clear'|'rain'|'snow', blur:number, current:()=>boolean) {
  const c = canvas.getContext('2d');
  if (!c) return;
  const image = scene==='home'?await picture(light).catch(()=>undefined):undefined;
  if (!current()) return;
  const sky = document.createElement('canvas');
  sky.width = 1600;sky.height = 900;
  const s = sky.getContext('2d');
  if (!s) return;
  backdrop(s,scene==='home'?'window':scene,light,weather);
  c.setTransform(1,0,0,1,0,0);
  c.filter = blur?`blur(${blur}px)`:'none';
  const {width,height} = canvas;
  if (image) {
    // The wall and the floor as they stand in the life tab, whole.
    const k = height/wall.height;
    c.drawImage(sky,(0-wall.left)*k,(0-wall.top)*k,1600*k,900*k);
    c.drawImage(image,0,0,width,height);
  } else c.drawImage(sky,-8,-8,width+16,height+16);
  c.filter = 'none';
}

/** What stands behind the front and 3D models: the same place she lives in, out of focus. */
export function Scenery(props:{room:Room}) {
  let canvas!:HTMLCanvasElement;
  const [now,setNow] = createSignal(new Date());
  onSettled(()=>{
    const timer = setInterval(()=>setNow(new Date()),60000);
    return ()=>clearInterval(timer);
  });
  const sky = ()=>skyOf(props.room,now());
  createEffect(()=>[props.room.scene,sky().light,sky().weather].join('/'),key=>{
    let live = true;
    const [scene,light,weather] = key.split('/') as [Room['scene'],Light,'clear'|'rain'|'snow'];
    if (scene!=='plain') void paint(canvas,scene,light,weather,3,()=>live);
    return ()=>{live=false};
  });
  return <div class={css.scenery} data-scene={props.room.scene} data-light={sky().light} aria-hidden="true">
    <canvas ref={canvas} width="1215" height="800"/>
    <i class={css.air}/>
    <div class={css.motes}><For each={[...Array(12).keys()]}>{()=><i/>}</For></div>
  </div>;
}

/** A small sharp view of a place, for choosing it. */
export function SceneThumb(props:{scene:Room['scene']; room:Room}) {
  let canvas!:HTMLCanvasElement;
  createEffect(()=>[props.scene,...Object.values(skyOf(props.room))].join('/'),key=>{
    let live = true;
    const [scene,light,weather] = key.split('/') as [Room['scene'],Light,'clear'|'rain'|'snow'];
    void paint(canvas,scene,light,weather,0,()=>live);
    return ()=>{live=false};
  });
  return <canvas ref={canvas} width="304" height="200" aria-hidden="true"/>;
}
