import { createSignal } from 'solid-js';
import type { Ref } from './refs';
import { capture, visibleText } from './side/picture';
import css from './side/point.module.css';
export { PointMenu } from './PointMenu';

type Options = {
  mode?:'fix'|'ask';
  anchor?:Element|DOMRect|{x:number;y:number};
  picture?:Promise<Blob|null>;
};
export const [pointEnabled,setPointEnabled]=createSignal(false);
export const [point,setPoint]=createSignal<Options & {target:Ref}>();
export function pointAt(target:Ref,options:Options={}) {
  setPoint({target:{...target,label:target.label.slice(0,300).toWellFormed(),quote:(target.quote??target.label).slice(0,8000).toWellFormed()},...options});
}

type Sources=Record<string,{path:string;components:Record<string,string>}>;
let sources:Sources={};
function sourceAt(element:Element) {
  const mark=element.closest('[data-source]')?.getAttribute('data-source');
  const parts=mark?.match(/^(\d+):(\d+:\d+)$/);
  const file=parts && sources[parts[1]!];
  const position=parts?.[2];
  if (file && position && file.components[position]) {
    return {component:file.components[position],source:file.path+':'+position};
  }
  return {component:element.localName,source:null};
}

let picker:AbortController|undefined;
export function stopPointing() {
  picker?.abort();
  picker=undefined;
  setPoint(undefined);
}

export function startPointing() {
  if (picker) {stopPointing();return;}
  if (point() || import.meta.env.VITE_AOITALK_PROFILE==='enterprise') return;
  const controller=new AbortController();
  picker=controller;
  const {signal}=controller;
  const options={signal,capture:true};
  const frame=document.createElement('div');
  const label=document.createElement('span');
  frame.className=css.frame!;
  label.className=css.label!;
  label.setAttribute('role','status');
  const container=Array.from(document.querySelectorAll('dialog[open]:modal')).at(-1)??document.body;
  container.append(frame,label);
  document.body.classList.add(css.picking!);
  signal.addEventListener('abort',()=>{
    frame.remove();label.remove();
    document.body.classList.remove(css.picking!);
    picker=undefined;
  });

  let current:Element|undefined;
  function highlight(target?:Element) {
    current=target;
    if (!target) {
      label.textContent='修正箇所を選択中';
      return;
    }
    const box=target.getBoundingClientRect();
    Object.assign(frame.style,{left:box.x+'px',top:box.y+'px',width:box.width+'px',height:box.height+'px'});
    const {component,source}=sourceAt(target);
    const name=target.getAttribute('aria-label')||target.querySelector(':scope > strong')?.textContent;
    label.textContent=(name?name.slice(0,24)+' · ':'')+component+(source?'　'+source.split('/').pop():'');
    label.style.left=Math.max(4,Math.min(box.left,innerWidth-label.offsetWidth-4))+'px';
    label.style.top=Math.max(4,Math.min(box.top>=36?box.top-label.offsetHeight-4:box.bottom+4,innerHeight-label.offsetHeight-4))+'px';
  }
  highlight();
  const ready=import.meta.env.PROD && Object.keys(sources).length?Promise.resolve():fetch(import.meta.env.VITE_WORK_SOURCES,{signal:AbortSignal.any([signal,AbortSignal.timeout(4000)]),mode:'same-origin'}).then(async response=>{
    if (!response.ok) return;
    const table=await response.json() as Sources;
    if (!signal.aborted) {sources=table;highlight(current);}
  }).catch(()=>{}); // The selection still works offline.
  let choosing=false;
  async function choose(element:Element) {
    if (choosing) return;
    choosing=true;
    const box=element.getBoundingClientRect();
    const text=visibleText(element)||element.getAttribute('aria-label')||'';
    const picture=capture(element);
    const route=(location.pathname+location.hash.split('?')[0]).slice(0,1000);
    await ready;
    if (signal.aborted) return;
    const {component,source}=sourceAt(element);
    controller.abort();
    pointAt({kind:'screen',own:true,route,component,source,text,
      label:component+(text?' › '+text:''),quote:text||component,
      selector:element.id?'#'+CSS.escape(element.id):element.localName,
      box:[box.x,box.y,box.width,box.height],window:[innerWidth,innerHeight]},
      {anchor:box,mode:'fix',picture});
  }
  window.addEventListener('pointermove',e=>{
    if (!choosing && e.target instanceof Element && e.target!==current) highlight(e.target);
  },options);
  window.addEventListener('focusin',e=>{if (e.target instanceof Element) highlight(e.target);},options);
  const redraw=()=>highlight(current);
  window.addEventListener('scroll',redraw,options);
  window.addEventListener('resize',redraw,options);
  window.addEventListener('keydown',e=>{
    if (e.isComposing || e.keyCode===229 || !['Escape','ArrowUp','Enter',' '].includes(e.key)) return;
    e.preventDefault();e.stopImmediatePropagation();
    if (e.key==='Escape') {controller.abort();return;}
    const target=current??document.activeElement;
    if (!target) return;
    if (e.key==='ArrowUp') highlight(target.parentElement && target.parentElement!==document.body?target.parentElement:target);
    else void choose(target);
  },options);
  for (const type of ['pointerdown','mousedown','pointerup','mouseup','click']) {
    window.addEventListener(type,e=>{
      e.preventDefault();e.stopImmediatePropagation();
      if (type==='click' && e.target instanceof Element) {
        void choose(current?.contains(e.target)?current:e.target);
      }
    },options);
  }
}
