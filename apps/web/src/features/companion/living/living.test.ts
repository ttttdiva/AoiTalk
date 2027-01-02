import { expect, test, vi } from 'vitest';
import { feelingOf } from '../feeling';
import { Expression, Face, lidCurves, type FaceInput } from './expression';
import { HEAD, eyes, faces, plate, poses, type PoseName } from './poses';
import { attend, gesturePose, Resident, sceneAt, type Wish } from './routine';
import { fixtures, giftArt } from './scenery';
import { scenery } from './poses';
import { partAt } from './touch';
import { bindPointers } from './pointer';
import { bones, cycleLength, soleAt } from './walker';
import walkSheet from './walk.json';
import { covered, project, unproject } from '../space';

const activities = ['write','read','draw','music','rest'] as const;
const names = Object.keys(poses) as PoseName[];
const yes = ()=>true;
const walk = (r:Resident,wish:Wish,seconds:number,hold=false)=>{
  const seen:string[] = [];
  for (let t=0;t<seconds;t+=1/60) {const s=r.update(1/60,wish,hold,yes);if (seen.at(-1)!==s.pose) seen.push(s.pose)}
  return seen;
};

test('使う姿勢はすべて絵と寸法がそろい、表情の範囲が板に収まる',()=>{
  for (const name of names) {
    const p = poses[name];
    expect(plate(name),name).toBeTruthy();
    expect(!!faces(name),name).toBe(!!p.face);
    expect(!!eyes(name),name).toBe(!!p.face);
    expect(p.scale,name).toBeGreaterThan(0);
    if (!p.face) continue;
    const [x,y,w,h] = p.face;
    expect(x>-w/2&&y>-h/2&&x+w/2<p.size[0]&&y+h/2<p.size[1],name).toBe(true);
    expect(Math.hypot(p.mouth![0]-p.eye[0],p.mouth![1]-p.eye[1])*p.scale,name).toBeLessThan(HEAD);
  }
  for (const key of [...Object.keys(fixtures),...Object.keys(giftArt).map(k=>'gift-'+k),'room-day','room-evening','room-night']) {
    expect(scenery(key),key).toBeTruthy();
  }
});

test('同じ時刻なら同じ場面になり、どの活動も途中で切れない',()=>{
  for (const activity of activities) for (const night of [false,true]) {
    const seen = new Set<string>();
    for (let t=0;t<1200;t+=5) {
      const scene = sceneAt(activity,t*1000,{night});
      expect(sceneAt(activity,t*1000,{night})).toEqual(scene);
      expect(names).toContain(scene.pose);expect(names).toContain(attend(scene.pose));
      seen.add(scene.pose);
    }
    expect(seen.size).toBeGreaterThan(2);
  }
});

test('休む時は疲れや夜に応じて眠る。元気なら眠らない',()=>{
  const has = (rhythm:{night:boolean;energy?:number})=>Array.from({length:300},(_,i)=>sceneAt('rest',i*5000,rhythm).pose).includes('sleep');
  expect(has({night:true})).toBe(true);
  expect(has({night:false,energy:.1})).toBe(true);
  expect(has({night:true,energy:.8})).toBe(false);
});

test('席を立ち、歩いて、次の席に着く',()=>{
  const desk:Wish = {pose:'write',at:'desk',spot:{x:0,z:290}}, sofa:Wish = {pose:'book',at:'sofa',spot:{x:-350,z:190}};
  const r = new Resident(desk), seen = walk(r,sofa,8);
  expect(seen[0]).toBe('stand');
  expect(seen.indexOf('stand')).toBeLessThan(seen.indexOf('walk'));
  expect(r.now).toMatchObject({pose:'book',at:'sofa',spot:sofa.spot,walking:false,flip:false});
  walk(r,desk,1.5);
  expect(r.now.flip).toBe(true);
});

test('歩いている途中で話しかけるとその場で止まり、終わると続きへ向かう',()=>{
  const r = new Resident({pose:'stand',at:'front',spot:{x:0,z:460}}), sofa:Wish = {pose:'book',at:'sofa',spot:{x:-350,z:190}};
  walk(r,sofa,1.2);
  expect(r.now.walking).toBe(true);
  walk(r,sofa,1,true);
  const stopped = {...r.now.spot};
  expect(r.now).toMatchObject({pose:'stand',walking:false});
  walk(r,sofa,2,true);
  expect(r.now.spot).toEqual(stopped);
  walk(r,sofa,8);
  expect(r.now).toMatchObject({pose:'book',at:'sofa'});
});

test('次の絵が読めるまで今の姿勢を保つ。動きを減らす設定では歩かずに移る',()=>{
  const desk:Wish = {pose:'write',at:'desk',spot:{x:0,z:290}}, chin:Wish = {...desk,pose:'chin'};
  const r = new Resident(desk);
  r.update(1,chin,false,()=>false);
  expect(r.now.pose).toBe('write');
  r.update(1/60,{pose:'back',at:'window',spot:{x:196,z:20}},false,yes,true);
  expect(r.now).toMatchObject({pose:'back',at:'window',walking:false});
});

test('座っている時の身ぶりは席に合った絵を使う',()=>{
  expect(gesturePose('wave','desk','write')).toBe('dwave');
  expect(gesturePose('highfive','sofa','tea')).toBe('swave');
  expect(gesturePose('wave','front','stand')).toBe('wave');
  expect(gesturePose('point','sofa','book')).toBeUndefined();
});

test('板の上の部位を区別する',()=>{
  const p = poses.sit, u = HEAD/p.scale, at = (x:number,y:number)=>partAt(p,p.eye[0]+x*u,p.eye[1]+y*u,false);
  expect(at(0,-1)).toBe('head');
  expect(at(.6,.35)).toBe('cheek');
  expect(at(.8,-2.3)).toBe('horn');
  expect(at(0,2.6)).toBe('chest');
  expect(at(.2,9)).toBe('leg');
  expect(partAt(p,p.hands[0]![0],p.hands[0]![1],false)).toBe('hand');
  const palm = poses.dwave.hands[0]!;
  expect(partAt(poses.dwave,palm[0]+HEAD/poses.dwave.scale*.9,palm[1],true)).toBe('hand');
});

const calm:FaceInput = {mood:'neutral',strength:0,lookX:0,lookY:0,open:0,form:0,speaking:false,asleep:false,reduced:false};
test('まばたきし、眠ると閉じたままになり、声に合わせて口が動く',()=>{
  const e = new Expression(()=>.5);
  let least = 1, most = 0, shut = 0;
  for (let t=0;t<12;t+=1/60) {const f=e.update(t,1/60,calm);least=Math.min(least,f.lids.open);most=Math.max(most,f.lids.open);shut=Math.max(shut,f.shut)}
  expect(most).toBeCloseTo(1);expect(least).toBeLessThan(.1);expect(shut).toBeGreaterThan(.5);
  let mix = e.update(12,1,{...calm,asleep:true});
  for (let t=13;t<20;t+=.1) mix = e.update(t,.1,{...calm,asleep:true});
  expect(mix.shut).toBeCloseTo(1);
  const mouth = new Set<number>();
  for (let t=20;t<24;t+=1/60) mouth.add(e.update(t,1/60,{...calm,speaking:true,open:Math.abs(Math.sin(t*9))}).mouth[1]);
  expect(mouth.size).toBeGreaterThan(2);
});

test('視線もまぶたも元の絵の目を動かし、描き直した別の目へは差し替えない',()=>{
  const e = new Expression(()=>.5), at = (input:Partial<FaceInput>)=>e.update(.5,1,{...calm,reduced:true,...input});
  expect(at({lookX:-1}).lids.lookX).toBeLessThan(-.9);
  expect(at({lookX:1,lookY:1}).lids).toMatchObject({lookX:expect.closeTo(1),lookY:expect.closeTo(1)});
  for (const input of [{lookX:-1},{down:true},{mood:'sad',strength:1},{mood:'shy',strength:1},{mood:'surprised',strength:1}] as Partial<FaceInput>[]) {
    expect(at(input)).toMatchObject({shut:0,laugh:0});
  }
  // Both eyes of a pose close from the outline they were drawn with, and never past the lower lid.
  for (const name of names) for (const [i,eye] of (poses[name].eyes?.of??[]).entries()) {
    const open = at({}).lids, now = lidCurves(eye,{...open,open:0},i?-1:1);
    now.up.forEach((y,k)=>{expect(y,name).toBeGreaterThanOrEqual(eye.up[k]!-.001);expect(y,name).toBeLessThanOrEqual(now.lo[k]!+.001)});
  }
  expect(Face.plain).toBe(-1);
});

test('歩行は切り替えの絵ではなく、足が滑らず床を抜けない連続した動きになる',()=>{
  expect(names.filter(name=>name.startsWith('walk'))).toEqual(['walk']);
  expect(walkSheet.parts.map(part=>part.name)).toEqual(['ribbon','fararm','farleg','nearleg','body','blink','neararm']);
  for (const pace of [.22,.6,1]) for (const side of ['far','near'] as const) {
    const start = side==='near'?.5:0, step = 1/240;
    for (let p=start;p<start+1;p+=step) {
      const a = bones(side,{phase:p,pace}), b = bones(side,{phase:p+step,pace});
      // No jump between neighbouring frames, at any speed.
      for (const joint of ['knee','ankle'] as const) expect(Math.hypot(a[joint][0]-b[joint][0],a[joint][1]-b[joint][1]),`${side} ${joint} ${p}`).toBeLessThan(14);
      expect(Math.max(...soleAt(side,{phase:p,pace}).toe.map(point=>point[1])),`${side} ${p}`).toBeLessThan(1214+6);
      const t = p-start;
      if (t<.14||t>.38) continue;
      // Flat on the floor it goes back exactly as fast as she goes on.
      const [now,next] = [p,p+step].map(phase=>soleAt(side,{phase,pace}).toe[0]![0]);
      expect(next!-now!).toBeCloseTo(cycleLength(pace)*step,3);
    }
  }
  const r = new Resident({pose:'stand',at:'front',spot:{x:0,z:300}}), sofa:Wish = {pose:'book',at:'sofa',spot:{x:-400,z:300}};
  let before = r.update(1/60,sofa,false,yes), paces:number[] = [];
  for (let i=0;i<400&&!(r.now.at==='sofa');i++) {
    const {phase,spot} = before, s = {...r.update(1/60,sofa,false,yes)};
    if (s.walking&&before.walking) {
      expect((s.phase-phase)*cycleLength(s.pace)*poses.walk.scale).toBeCloseTo(Math.abs(s.spot.x-spot.x),4);
      paces.push(s.pace);
    }
    before = {...s};
  }
  expect(paces[0]).toBeLessThan(.2);expect(Math.max(...paces)).toBe(1);expect(paces.at(-1)).toBeLessThan(.4);
});

test('背景のドラッグで見る場所が動き、体は触れ合い、家具は押した時だけ使う',()=>{
  const canvas = document.createElement('canvas');
  canvas.setPointerCapture = ()=>{};
  vi.stubGlobal('ResizeObserver',class {observe(){} disconnect(){}});
  let hit:object = {};
  const room = {living:{hit:()=>({x:0,y:0,floor:{x:0,z:0},onFloor:false,...hit}),asleep:false,carry(){},watch(){},under:()=>({x:0,z:0})} as never,
    editing:()=>undefined,reduced:()=>false,touch:vi.fn(),zoom:vi.fn(),pan:vi.fn(),home:vi.fn(),move:vi.fn(),use:vi.fn()};
  const unbind = bindPointers(canvas,room);
  const fire = (type:string,x:number,button=0,pointerId=1)=>{
    const e = new MouseEvent(type,{clientX:x,clientY:0,button,cancelable:true});
    Object.defineProperty(e,'pointerId',{value:pointerId});canvas.dispatchEvent(e);
  };
  const drag = (to:number,button=0)=>{fire('pointerdown',0,button);fire('pointermove',to/2,button);fire('pointermove',to,button);fire('pointerup',to,button)};
  drag(80);
  expect(room.pan.mock.calls).toEqual([[40,0],[40,0]]);
  hit = {item:'desk'};room.pan.mockClear();
  drag(80);expect(room.pan).toHaveBeenCalled();expect(room.use).not.toHaveBeenCalled();
  drag(2);expect(room.use).toHaveBeenCalledWith('desk');
  hit = {part:'head'};room.pan.mockClear();
  drag(80);expect(room.pan).not.toHaveBeenCalled();expect(room.touch).toHaveBeenCalledTimes(1);
  drag(80,2);expect(room.pan).toHaveBeenCalledWith(40,0);expect(room.touch).toHaveBeenCalledTimes(1);
  room.pan.mockClear();
  fire('pointerdown',0,0,1);fire('pointerdown',100,0,2);fire('pointermove',160,0,2);
  expect(room.pan).toHaveBeenLastCalledWith(30,0);expect(room.zoom).toHaveBeenLastCalledWith(60/270);
  fire('pointerup',0,0,1);fire('pointerup',160,0,2);
  hit = {};
  fire('pointerdown',5);fire('pointerup',5);expect(room.home).not.toHaveBeenCalled();
  fire('pointerdown',5);fire('pointerup',5);expect(room.home).toHaveBeenCalledOnce();
  unbind();vi.unstubAllGlobals();
});

test('感情はVelliumの値をそのまま表情へ写し、弱い時は表情を変えない',()=>{
  const state = {version:1,session_id:'s',character_id:'h',emotion:'loneliness',strength:.6,mood:-.5,values:{sadness:.5}};
  expect(feelingOf(state)).toMatchObject({mood:'sad',strength:.6,tone:-.5});
  expect(feelingOf({...state,strength:.2})?.mood).toBe('neutral');
  expect(feelingOf(null)).toBeUndefined();
  expect(feelingOf({...state,version:2})).toBeUndefined();
});

test('上の操作バーは、中央に掛かる幅の時だけ顔をよけさせる',()=>{
  const stage = new DOMRect(0,112,390,357);
  expect(covered(new DOMRect(6,118,250,49),stage)).toBe(55);
  expect(covered(new DOMRect(96,54,300,50),new DOMRect(84,42,1016,858))).toBe(0);
});

test('床の外を押しても、家具の横の位置は広がらない',()=>{
  for (const p of [{x:-440,z:90},{x:700,z:480}]) {
    const at = project(p,30), back = unproject(at.x,at.y,30);
    expect(back.x).toBeCloseTo(p.x);expect(back.z).toBeCloseTo(p.z);
  }
  const wall = project({x:480,z:0});
  expect(unproject(wall.x,wall.y-170)).toEqual({x:expect.closeTo(480),z:0});
});
