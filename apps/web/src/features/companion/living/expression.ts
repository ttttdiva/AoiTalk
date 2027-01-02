import type { Mood } from '../dialogue';

/** Columns of every face sheet: mouths, and the two drawings of closed eyes. The plate itself is the calm face. */
export const Face = {plain:-1,closed:0,laugh:1,wide:2,sad:3,pout:4,ee:5,uu:6,shy:7} as const;
type Cell = typeof Face[keyof typeof Face];
/**
 * Her eyes, always the ones drawn on the plate: the iris slides over the white and the lids bend.
 * The numbers mean what they mean in the front model.
 */
export interface Lids {
  /** 1 as drawn, 0 closed, more than 1 wide open. */
  open:number;
  /** Below zero the outer corners droop, above it the inner ones do. */
  tilt:number;
  /** How far the lower lid is pushed up. */
  low:number;
  iris:number; lookX:number; lookY:number;
}
export interface FaceMix {
  lids:Lids;
  /** How much of the drawn closed eyes and of the laughing ones covers the lids. */
  shut:number; laugh:number;
  cheek:number;
  mouth:[Cell,Cell]; mouthBlend:number;
}
export interface FaceInput {
  mood:Mood; strength:number;
  /** Where she looks, -1 to 1 across and down the picture, in the plate's own direction. */
  lookX:number; lookY:number;
  open:number; form:number; speaking:boolean;
  asleep:boolean; reduced:boolean;
  /** Absorbed in what her hands are doing. */
  down?:boolean;
}

interface Look { open:number; tilt:number; low:number; iris:number; x:number; y:number; cheek:number; laugh:number }
const calm:Look = {open:1,tilt:0,low:0,iris:1,x:0,y:0,cheek:0,laugh:0};
// The same faces as EXPRESSIONS of the front model.
const looks:Record<Mood,Partial<Look>> = {
  neutral:{}, happy:{open:.93,low:.7,tilt:-.45,cheek:.38},
  surprised:{open:1.25,iris:.88}, sad:{open:.8,tilt:-1.15,low:.15,y:.45},
  annoyed:{open:.76,tilt:.6,cheek:.2}, shy:{open:.8,low:.35,tilt:-.7,x:-.3,y:.35,cheek:1},
};
function lookFor(input:FaceInput):Look {
  if (input.asleep) return {...calm,open:0};
  if (input.mood==='happy' && input.strength>=.75) return {...calm,laugh:1,cheek:.5};
  const look = {...calm,...looks[input.mood]};
  return input.mood==='neutral'&&input.down?{...look,open:.76,y:1.15}:look;
}
function mouthFor(input:FaceInput,time:number):Cell {
  if (input.speaking) {
    if (input.open<.14) return Face.plain;
    if (input.open>.62) return input.mood==='happy'?Face.laugh:Face.closed;
    // The vowel follows the spectrum when a voice is playing, otherwise it wanders.
    const vowel = input.form||Math.sin(time*7.3);
    return vowel>.25?Face.ee:vowel<-.45?Face.wide:Face.uu;
  }
  if (input.asleep) return Face.plain;
  if (input.mood==='happy' && input.strength>=.75) return Face.laugh;
  if (input.mood==='surprised') return Face.wide;
  if (input.mood==='sad') return Face.sad;
  if (input.mood==='annoyed') return Face.pout;
  return input.mood==='shy'?Face.shy:Face.plain;
}
const ramp = (from:number,to:number,v:number)=>{const t=Math.min(1,Math.max(0,(v-from)/(to-from)));return t*t*(3-2*t)};

/** One slot that eases from the previous drawing to the next one. */
class Slot {
  from:Cell = Face.plain; to:Cell = Face.plain; blend = 1;
  aim(cell:Cell,dt:number,seconds:number) {
    if (cell!==this.to && this.blend>=1) {this.from=this.to;this.to=cell;this.blend=0}
    this.blend = seconds<=0?1:Math.min(1,this.blend+dt/seconds);
  }
}

/** Turns mood, gaze and voice into the face. It keeps no emotion of its own. */
export class Expression {
  private readonly look = {...calm};
  private readonly mouth = new Slot();
  private blinkAt = 2.2;
  private twice = false;
  constructor(private readonly random:()=>number = Math.random) {}
  /** 1 open, 0 closed: down in .075 s, held for .035 s, up again in .17 s. */
  private blink(time:number) {
    const t = time-this.blinkAt;
    if (t<0) return 1;
    if (t<.075) return 1-(t/.075)**1.6;
    if (t<.11) return 0;
    if (t<.28) return 1-(1-(t-.11)/.17)**2;
    this.twice = !this.twice && this.random()<.16;
    this.blinkAt = time+(this.twice?.09:2.2+this.random()*3.6);
    return 1;
  }
  update(time:number,dt:number,input:FaceInput):FaceMix {
    const want = lookFor(input), {look} = this, weight = input.reduced?1:1-Math.exp(-dt*13);
    for (const key of Object.keys(look) as (keyof Look)[]) look[key] += (want[key]-look[key])*weight;
    this.mouth.aim(mouthFor(input,time),dt,input.reduced?0:input.speaking?.055:.18);
    // Laughing starts and ends through closed eyes, so the lids never stop half way.
    const laugh = ramp(.45,.85,look.laugh), open = look.open*this.blink(time)*(1-ramp(0,.45,look.laugh));
    return {
      lids:{open,tilt:look.tilt,low:look.low,iris:look.iris,lookX:input.lookX+look.x,lookY:Math.min(1.35,input.lookY*(1-Math.min(1,look.y)*.6)+look.y)},
      shut:1-ramp(.05,.17,open),laugh,cheek:look.cheek,
      mouth:[this.mouth.from,this.mouth.to],mouthBlend:this.mouth.blend,
    };
  }
}

/** The outline of one eye as drawn, in heads from the middle between the eyes. Nine points from left to right. */
export interface Eye { x:[number,number]; up:number[]; lo:number[]; iris:[number,number]; size:number }
const front = 1/181; // a pixel of the front model in heads

/** Where the lids of an eye are now. `inner` is 1 when its right end is the one at the nose. */
export function lidCurves({up,lo}:Eye,{open,tilt,low}:Lids,inner:1|-1) {
  const last = up.length-1, closed = Math.min(1,Math.max(0,1-open)), k = Math.max(0,open);
  const from = (up[0]!+lo[0]!)/2, to = (up[last]!+lo[last]!)/2, tops:number[] = [], bottoms:number[] = [];
  for (let i=0;i<=last;i++) {
    const t = i/last, arc = 4*t*(1-t), line = from+(to-from)*t+(5+14*arc)*front;
    const slant = tilt*(inner>0?t-.42:.58-t)*20*front*Math.min(k,1);
    const top = k>1?up[i]!-(k-1)*26*front*Math.sqrt(arc+.05)+slant:up[i]!+(line-up[i]!)*closed+slant;
    const rest = lo[i]!-low*13*front*arc*(.3+.7*Math.min(k,1))+Math.max(0,k-1)*10*front*arc;
    tops.push(top);bottoms.push(Math.max(top+.004,rest+(line-rest)*closed**1.6));
  }
  return {up:tops,lo:bottoms};
}
