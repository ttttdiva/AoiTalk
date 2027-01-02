import type { Gesture, Mood } from './dialogue';

export type Part = 'horn'|'head'|'cheek'|'hand'|'sleeve'|'lock'|'chest'|'hip'|'leg';
export interface Contact {
  part:Part;
  duration:number;
  distance:number;
  direction:number;
  /** Touches within the last seven seconds, this one included. */
  count:number;
  asleep?:boolean;
}
export interface Reaction { mood:Mood; gesture:Gesture; text:string; strength:number }
/** What the character engine keeps of a touch. The meaning is that of the front model. */
export interface TouchRecord { part:Exclude<Part,'leg'>; reaction:'accept'|'rough'|'guard'|'avoid' }

export function touchRecord(c:Contact):TouchRecord {
  const part = c.part==='leg'?'hip':c.part;
  const rough = c.distance/Math.max(c.duration,1)>.78, stroke = c.distance>22 && !rough;
  return {part,reaction:c.count>=4?'avoid':part==='chest'||part==='hip'?'guard':rough||(part==='cheek'&&!stroke)?'rough':'accept'};
}

const lines:Record<Part,readonly [first:readonly string[],again:readonly string[]]> = {
  head:[['へへ、気持ちいいな。','なでなで、好きだよ。'],['ふふ、もっと撫でて？','えへへ、くすぐったい。']],
  cheek:[['ぷにっ。','ふふ、くすぐったい。'],['ほっぺが伸びちゃう！']],
  horn:[['角、気になる？','そこ、そっとね。'],['こら、角はだめだよ。']],
  hand:[['はい、タッチ！'],['手、つないでくれるの？']],
  sleeve:[['この袖、気になる？','さらさらでしょ。'],['袖は引っ張らないでね。']],
  lock:[['きれいにしてくれるの？','髪、さらさらでしょ。'],['髪は優しくね。']],
  chest:[['わっ、そこは……恥ずかしいよ。'],['こら、そこはだめだってば。']],
  hip:[['わっ、そこはだめだよ。'],['もう、びっくりしちゃうからやめてね。']],
  leg:[['きゃっ、恥ずかしい……。'],['もう、びっくりしちゃうからやめてね。']],
};
const refusals = ['少し休ませてね。','今はちょっと待ってね。','そろそろひと休みしよ？'];
const waking = ['ん……？ あ、おはよ。','ふぁ……寝ちゃってた。','んん……もうちょっとだけ……。'];

/** The visible answer. `pick` chooses among equal lines; tests pass a constant. */
export function react(c:Contact,inviting:boolean,pick:()=>number = Math.random):Reaction {
  const one = (pool:readonly string[])=>pool[Math.min(pool.length-1,Math.floor(pick()*pool.length))]!;
  if (c.asleep) return {mood:'surprised',gesture:'none',text:one(waking),strength:.5};
  if (c.part==='hand' && inviting) return {mood:'happy',gesture:'touch',text:'やった！',strength:1};
  const {part,reaction} = touchRecord(c);
  if (reaction==='avoid') return {mood:'annoyed',gesture:'none',text:one(refusals),strength:.7};
  const text = one(lines[c.part][c.count>1?1:0]);
  if (part==='chest'||part==='hip') return {mood:'shy',gesture:'none',text,strength:.8};
  if (part==='hand') return {mood:'happy',gesture:'highfive',text,strength:.8};
  if (part==='cheek') return {mood:reaction==='rough'&&c.count>1?'annoyed':'shy',gesture:'pet',text,strength:.6};
  if (reaction==='rough') return {mood:'annoyed',gesture:'none',text:one(lines[c.part][1]),strength:.6};
  if (part==='head') return {mood:'happy',gesture:'pet',text,strength:c.distance>22?.8:.5};
  return {mood:part==='horn'?'surprised':'neutral',gesture:'nod',text,strength:.5};
}
