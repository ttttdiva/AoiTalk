import type { Gesture, Mood } from '../src/features/companion/dialogue';
import { feelingOf, type CompanionReaction, type Feeling } from '../src/features/companion/feeling';
import { bindPointers } from '../src/features/companion/living/pointer';
import { Living } from '../src/features/companion/living/stage';
import { react, touchRecord, type Reaction } from '../src/features/companion/pose';
import { bound, type View } from '../src/features/companion/space';
import { decodeRoom, type Room } from '../src/features/companion/sync';

// The room of the mobile app: the same life/ as on the Web, driven by the native screen.
interface Cue {
  text:string; mood:Mood; gesture:Gesture; strength:number;
  /** The words came from the character engine: her face shows the feeling it reports. */
  felt?:boolean;
  /** Her palm is up and waits for a hand. */
  inviting?:boolean;
  attending?:boolean; watching?:boolean; bloom?:boolean;
  look?:{x:number;y:number};
}
interface Native { postMessage(message:string):void }
type Voice = {open:number;form:number;speaking:boolean};
declare global {
  interface Window {
    AoiLife?:Native;
    receiveRoom?:(state:Partial<Room>)=>void;
    receiveCue?:(cue:Cue)=>void;
    receiveReaction?:(state:CompanionReaction|null)=>void;
    receiveVoice?:(voice:Voice)=>void;
    receiveWelcome?:(ms:number)=>void;
  }
}
const tell = (message:object)=>window.AoiLife?.postMessage(JSON.stringify(message));
const canvas = document.querySelector<HTMLCanvasElement>('#room')!;
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const calm:Reaction = {mood:'neutral',gesture:'none',text:'',strength:0};
let room = decodeRoom({},Date.now());
let action = calm, felt = false, inviting = false, attending = false, watching = false;
let feeling:Feeling|undefined, voice:Voice = {open:0,form:0,speaking:false};
let zoom = 1, offset = 0, rise = 0, welcomeUntil = 0, label = '', last = -1000;
let focus = {x:0,y:0,until:0}, burst = {at:-1e6,contact:false};

window.receiveRoom = state=>{room=decodeRoom(state,Date.now())};
const feel = ()=>{if (felt&&feeling&&feeling.mood!=='neutral') action={...action,mood:feeling.mood,strength:Math.max(.55,feeling.strength)}};
window.receiveReaction = state=>{feeling=feelingOf(state);feel()};
window.receiveVoice = next=>{voice=next};
window.receiveWelcome = ms=>{welcomeUntil=performance.now()+ms};
window.receiveCue = cue=>{
  const now = performance.now();
  action = {text:cue.text,mood:cue.mood,gesture:cue.gesture,strength:cue.strength};
  felt = !!cue.felt;feel();
  inviting = !!cue.inviting;attending = !!cue.attending;watching = !!cue.watching;
  if (cue.look) focus = {...cue.look,until:now+2400};
  if (cue.bloom||cue.gesture==='touch') burst = {at:now,contact:cue.gesture==='touch'};
};

const view = ():View=>({zoom,offset,rise,editing:false,selected:'desk'});

try {
  const living = new Living(canvas);
  bindPointers(canvas,{
    living,editing:()=>undefined,reduced:()=>reduced.matches,
    touch:contact=>tell({type:'touch',...touchRecord(contact),reply:react(contact,inviting)}),
    zoom:amount=>{zoom=bound(zoom+amount,.8,2.2)},
    pan:(dx,dy)=>{({offset,rise}=living.pan(view(),dx,dy))},home:()=>{zoom=1;offset=rise=0},
    move(){},use:item=>tell({type:'use',item}),
  });
  const frame = (now:number)=>{
    requestAnimationFrame(frame);
    if (document.hidden||now-last<(reduced.matches&&!voice.speaking?120:15)) return;
    last = now;
    living.frame(now,{room,view:view(),action,attending,watching,welcomeUntil,focus,burst,voice,
      feeling:feeling&&{mood:feeling.mood,strength:feeling.strength},energy:feeling?.energy,reduced:reduced.matches});
    if (label!==living.label) {label=living.label;tell({type:'doing',label})}
  };
  requestAnimationFrame(frame);
  tell({type:'ready'});
} catch {tell({type:'failed'})}
