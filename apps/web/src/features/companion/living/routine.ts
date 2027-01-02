import type { Activity } from '../life';
import type { Gesture } from '../dialogue';
import { poses, type PoseName } from './poses';
import { cycleLength } from './walker';

export type Place = 'desk'|'sofa'|'window'|'shelf'|'plant'|'front';
export interface Step { pose:PoseName; at:Place; seconds:number; label:string }

// What one activity looks like over time. The activity itself, its progress and the works
// belong to life.ts; these are only the scenes she moves through while it lasts.
const step = (pose:PoseName,at:Place,seconds:number,label:string):Step=>({pose,at,seconds,label});
const programs:Record<Activity,readonly Step[]> = {
  write:[
    step('write','desk',95,'ノートを書いてる'), step('chin','desk',34,'言葉を考え中'),
    step('write','desk',80,'ノートを書いてる'), step('stretch','front',9,'のびをしてる'),
    step('tea','sofa',52,'お茶で一息'), step('write','desk',110,'ノートを書いてる'), step('back','window',38,'窓の外を見てる'),
  ],
  read:[
    step('pick','shelf',12,'本を選んでる'), step('book','sofa',130,'ソファで読書'),
    step('book','sofa',90,'ソファで読書'),
    step('read','desk',120,'机で読書'), step('chin','desk',26,'物語の余韻'), step('hug','sofa',45,'クッションでひと休み'),
  ],
  draw:[
    step('draw','desk',120,'絵を描いてる'), step('chin','desk',28,'構図を考え中'),
    step('draw','desk',90,'絵を描いてる'), step('back','window',34,'外の色を見てる'),
    step('draw','desk',100,'絵を描いてる'), step('stretch','front',9,'のびをしてる'),
  ],
  music:[
    step('music','sofa',120,'曲を作ってる'), step('sit','sofa',22,'耳で確かめてる'),
    step('music','sofa',95,'曲を作ってる'), step('angle','window',26,'メロディを口ずさんでる'),
    step('write','desk',60,'楽譜を書いてる'),
  ],
  rest:[
    step('water','plant',26,'植物に水やり'), step('tea','sofa',70,'お茶の時間'),
    step('tea','sofa',36,'お茶の時間'), step('hug','sofa',60,'のんびりしてる'), step('nap','sofa',80,'うとうとしてる'),
    step('lie','sofa',70,'ごろごろしてる'), step('back','window',44,'窓の外を見てる'),
  ],
};
/** Late or tired: the same rest becomes a real sleep. */
const asleep:readonly Step[] = [
  step('hug','sofa',30,'眠くなってきた'), step('lie','sofa',45,'ごろごろしてる'), step('sleep','sofa',900,'お昼寝中'),
];

export interface Rhythm { night:boolean; energy?:number|undefined }

/** The scene of this moment. It depends on the clock alone, so every screen shows the same one. */
export function sceneAt(activity:Activity,now:number,{night,energy}:Rhythm):Step {
  const sleepy = activity==='rest' && ((energy??.6)<(night?.78:.32));
  const program = sleepy?asleep:programs[activity];
  const total = program.reduce((sum,s)=>sum+s.seconds,0);
  let left = (now/1000)%total;
  for (const s of program) {
    if (left<s.seconds) return sleepy&&night&&s.pose==='sleep'?{...s,label:'眠ってる'}:s;
    left -= s.seconds;
  }
  return program[0]!;
}

export const sleeping = (pose:PoseName)=>pose==='nap'||pose==='sleep';

// Someone spoke to her: she stops where she is and turns to the visitor.
const attending:Partial<Record<PoseName,PoseName>> = {
  write:'chin', draw:'chin', read:'chin', book:'sit', nap:'sit', sleep:'lie', music:'sit', back:'over', pick:'stand',
  water:'angle', stretch:'stand', look:'sit', walk:'stand',
};
export const attend = (pose:PoseName):PoseName=>attending[pose]??pose;

/** The gesture as this place allows it. Seated she answers from her seat. */
export function gesturePose(gesture:Gesture,at:Place|'floor',pose:PoseName):PoseName|undefined {
  if (at==='desk') return gesture==='wave'||gesture==='highfive'||gesture==='touch'?'dwave':undefined;
  if (at==='sofa' && gesture!=='point') return gesture==='wave'||gesture==='highfive'||gesture==='touch'?'swave':gesture==='give'?'hug':undefined;
  if (at==='sofa') return undefined;
  if (gesture==='highfive'||gesture==='touch') return 'wave';
  if (gesture==='wave') return 'wave';
  if (gesture==='point') return 'point';
  if (gesture==='give') return 'gift';
  return pose==='gift'?'stand':undefined;
}

export type Floor = {x:number;z:number};
const speed = 172; // room units a second

export interface Wish { pose:PoseName; at:Place; spot:Floor }
export interface Shown {
  pose:PoseName; previous?:PoseName; blend:number; at:Place|'floor'; spot:Floor; before:Floor; flip:boolean; walking:boolean;
  /** The step she is in, in cycles of two, and how fast she walks from 0 to 1. */
  phase:number; pace:number;
}

/** Moves her through the room: get up, walk over, settle down. Knows nothing of drawing. */
export class Resident {
  private shown:Shown;
  private wait = 0;
  constructor(wish:Wish) {
    this.shown = {...wish,blend:1,before:wish.spot,flip:false,walking:false,phase:0,pace:0};
  }
  get now():Readonly<Shown> {return this.shown}
  private swap(pose:PoseName,at:Shown['at'],spot:Floor,flip=false) {
    const s = this.shown;
    this.shown = {pose,...(s.pose===pose&&s.flip===flip?{}:{previous:s.pose}),blend:s.pose===pose?1:0,at,spot,before:s.spot,flip,walking:false,phase:s.phase,pace:s.pace};
  }
  /** `ready` keeps the present pose until the next drawing has been loaded. */
  update(dt:number,wish:Wish,hold:boolean,ready:(pose:PoseName)=>boolean,reduced=false):Shown {
    const s = this.shown;
    if (s.blend<1) {
      s.blend = Math.min(1,s.blend+dt/(reduced?.001:s.walking?.2:.34));
      if (s.blend<1 && !s.walking) return s;
    }
    if (s.blend>=1) delete s.previous;
    this.wait = Math.max(0,this.wait-dt);
    const distance = Math.hypot(wish.spot.x-s.spot.x,wish.spot.z-s.spot.z);
    const arrived = s.at===wish.at && !s.walking;
    if (hold && !arrived) {
      // Called in the middle of the way: she stops here and turns around.
      if (s.walking && ready('stand')) this.swap('stand','floor',s.spot);
      return this.shown;
    }
    if (arrived) {
      // Furniture may be carried away under her.
      s.spot = wish.spot;
      if (s.pose!==wish.pose && ready(wish.pose)) this.swap(wish.pose,wish.at,wish.spot);
      return this.shown;
    }
    if (reduced || distance<(s.walking?6:26)) {
      if (ready(wish.pose)) this.swap(wish.pose,wish.at,wish.spot);
      return this.shown;
    }
    if (!s.walking) {
      if (!['stand','angle','wave','gift','point','pick','over','back','water'].includes(s.pose)) {
        // Out of the seat first.
        if (ready('stand')) {this.swap('stand',s.at,exit(s));this.wait=.35}
        return this.shown;
      }
      if (this.wait>0 || !ready('walk')) return s;
      // She sets off with one foot already in the air.
      this.shown = {...s,pose:'walk',previous:s.pose,blend:0,at:'floor',walking:true,phase:.3,pace:.1,flip:wish.spot.x>s.spot.x};
      ready(wish.pose);
      return this.shown;
    }
    // Slow first and last steps. The steps follow the ground she covers, so her feet do not slide.
    s.pace = Math.min(1,s.pace+dt/.55,Math.max(.22,Math.sqrt(distance/95)));
    const reach = Math.min(distance,speed*s.pace*dt);
    s.phase += reach/(cycleLength(s.pace)*poses.walk.scale);
    s.spot = {x:s.spot.x+(wish.spot.x-s.spot.x)/distance*reach,z:s.spot.z+(wish.spot.z-s.spot.z)/distance*reach};
    s.before = s.spot;
    s.flip = wish.spot.x>s.spot.x;
    return s;
  }
}
/** Where she stands after leaving a seat. */
function exit(s:Shown):Floor {
  return s.at==='sofa'?{x:s.spot.x,z:s.spot.z+16}:s.spot;
}
