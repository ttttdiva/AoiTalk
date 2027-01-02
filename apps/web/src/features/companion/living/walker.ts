import data from './walk.json';

// The walk in profile, facing left: one drawing cut into parts, every part bent as a mesh.
// Lengths are pixels of that drawing. Angles are radians, positive towards the front.

export interface Walk {
  /** Steps taken, in cycles of two: the far heel lands at 0, the near one at .5. */
  phase:number;
  /** 0 standing still to 1 walking at full speed. */
  pace:number;
}
type Point = readonly [number,number];
interface Leg { hip:Point; knee:Point; ankle:Point; toe:Point; heel:Point; at:number }

const deg = Math.PI/180, GROUND = 1214, HIP = 646;
const legs:Record<'far'|'near',Leg> = {
  far:{hip:[352,640],knee:[315,880],ankle:[250,1070],toe:[92,1150],heel:[220,1215],at:369},
  near:{hip:[400,640],knee:[445,860],ankle:[525,1060],toe:[492,1228],heel:[624,1168],at:385},
};
const arms = {
  far:{shoulder:[375,365],elbow:[322,488],rest:24.6*deg},
  near:{shoulder:[398,360],elbow:[424,512],rest:-17*deg},
} as const;

const mix = (a:number,b:number,t:number)=>a+(b-a)*t;
const bound = (v:number,a:number,b:number)=>v<a?a:v>b?b:v;
const ease = (a:number,b:number,v:number)=>{const t=bound((v-a)/(b-a),0,1);return t*t*(3-2*t)};
/** How far a downward line leans forward. */
const lean = (a:Point,b:Point)=>Math.atan2(a[0]-b[0],b[1]-a[1]);
const spin = (x:number,y:number,a:number):[number,number]=>{const s=Math.sin(a),c=Math.cos(a);return [x*c-y*s,x*s+y*c]};
/** A smooth closed curve through values at given moments of one cycle. */
function curve(keys:readonly (readonly [number,number])[]) {
  const n = keys.length, at = (i:number)=>{const k=keys[((i%n)+n)%n]!;return [k[0]+Math.floor(i/n),k[1]] as const};
  return (p:number)=>{
    p -= Math.floor(p);
    let i = n-1;
    while (i>=0&&keys[i]![0]>p) i--;
    const a = at(i-1), b = at(i), c = at(i+1), d = at(i+2), w = c[0]-b[0], t = (p-b[0])/w;
    const m = (c[1]-a[1])/(c[0]-a[0])*w, k = (d[1]-b[1])/(d[0]-b[0])*w;
    return (2*t**3-3*t*t+1)*b[1]+(t**3-2*t*t+t)*m+(3*t*t-2*t**3)*c[1]+(t**3-t*t)*k;
  };
}

/** The share of a cycle one foot stays on the ground, and where it comes down before the hip. */
const STANCE = .6, REACH = 158, LONG = 530;
/** Ground covered by one cycle at this pace. */
export const cycleLength = (pace:number)=>LONG*(.5+.5*pace);
// How far the toe points up. It lands on the heel, lies flat, and leaves over the toe.
const pitch = curve([[0,15],[.07,2],[.13,0],[.4,0],[.5,-3],[.6,-13],[.68,-36],[.76,-34],[.86,-4],[.94,13]]);

interface Bones { hip:Point; knee:Point; ankle:Point; thigh:number; shin:number; foot:number }
/** The hip's height: lowest while both feet carry, highest over one straight leg. */
const height = (w:Walk)=>HIP-w.pace*(3+6*Math.cos((w.phase-.3)*4*Math.PI));

function sole(leg:Leg) {
  const tilt = lean(leg.toe,[leg.toe[0]+(leg.toe[1]-leg.heel[1]),leg.toe[1]+(leg.heel[0]-leg.toe[0])]);
  const flat = (p:Point)=>spin(p[0]-leg.ankle[0],p[1]-leg.ankle[1],-tilt);
  return {tilt,toe:flat(leg.toe),heel:flat(leg.heel)};
}
const soles = {far:sole(legs.far),near:sole(legs.near)};

/** Where the ankle is while its foot stands, `t` cycles after landing. */
function planted(side:'far'|'near',t:number,pace:number):[number,number] {
  const {toe,heel} = soles[side], a = pitch(t)*pace*deg, pivot = a>0?heel:toe;
  const [x,y] = spin(-pivot[0],-pivot[1],a);
  const flat = legs[side].at-REACH*(.5+.5*pace)+t*cycleLength(pace);
  return [flat+pivot[0]+x,GROUND+y];
}
export function bones(side:'far'|'near',w:Walk):Bones {
  const leg = legs[side], t = ((w.phase+(side==='near'?.5:0))%1+1)%1, step = .5+.5*w.pace;
  let ankle:[number,number];
  if (t<STANCE) ankle = planted(side,t,w.pace);
  else {
    // The foot leaves and lands with the speed of the ground.
    const u = (t-STANCE)/(1-STANCE), from = planted(side,STANCE,w.pace), to = planted(side,0,w.pace), v = cycleLength(w.pace)*(1-STANCE);
    const h = [2*u**3-3*u*u+1,u**3-2*u*u+u,3*u*u-2*u**3,u**3-u*u] as const;
    ankle = [h[0]*from[0]+h[1]*v*.7+h[2]*to[0]+h[3]*v*.7,h[0]*from[1]+h[1]*-55*step+h[2]*to[1]+h[3]*30*step-22*step*Math.sin(Math.PI*u)**2];
  }
  const hip:[number,number] = [leg.at,height(w)];
  const a = Math.hypot(leg.knee[0]-leg.hip[0],leg.knee[1]-leg.hip[1]), b = Math.hypot(leg.ankle[0]-leg.knee[0],leg.ankle[1]-leg.knee[1]);
  const d = Math.min(Math.hypot(ankle[0]-hip[0],ankle[1]-hip[1]),(a+b)*.9995);
  // Two bones between the hip and the ankle; the knee gives forwards.
  const thigh = lean(hip,ankle)+Math.acos(bound((a*a+d*d-b*b)/(2*a*d),-1,1));
  const knee:[number,number] = [hip[0]-Math.sin(thigh)*a,hip[1]+Math.cos(thigh)*a];
  return {hip,knee,ankle,thigh,shin:lean(knee,ankle),foot:pitch(t)*w.pace*deg};
}
/** The lowest point of a foot, for the ground it stands on. */
export function soleAt(side:'far'|'near',w:Walk) {
  const b = bones(side,w), {toe,heel} = soles[side];
  return {toe:[toe,heel].map(p=>spin(p[0],p[1],b.foot)).map(p=>[p[0]+b.ankle[0],p[1]+b.ankle[1]] as Point)};
}

type Bend = (x:number,y:number)=>[number,number];
function legBend(side:'far'|'near',w:Walk):Bend {
  const leg = legs[side], b = bones(side,w), tilt = soles[side].tilt;
  const r1 = lean(leg.hip,leg.knee), r2 = lean(leg.knee,leg.ankle), mid = (r1+r2)/2;
  const thigh = b.thigh-r1, shin = b.shin-r2, foot = b.foot-tilt;
  return (x,y)=>{
    const k = ease(-44,44,-(x-leg.knee[0])*Math.sin(mid)+(y-leg.knee[1])*Math.cos(mid));
    const f = ease(-30,26,-(x-leg.ankle[0])*Math.sin(r2)+(y-leg.ankle[1])*Math.cos(r2));
    // Every joint turns gradually around its own centre, so nothing gets thinner there.
    const [from,to,angle] = f>0?[leg.ankle,b.ankle,mix(shin,foot,f)] as const:[leg.knee,b.knee,mix(thigh,shin,k)] as const;
    const [dx,dy] = spin(x-from[0],y-from[1],angle);
    return [to[0]+dx,to[1]+dy];
  };
}
/** An arm swings against the leg of its side. */
const swing = (side:'far'|'near',w:Walk,late=0)=>{
  const c = Math.cos((w.phase-late)*2*Math.PI)*(side==='near'?1:-1);
  return {upper:(-6+13*c*w.pace)*deg,fore:(6+7*c*w.pace)*deg};
};
interface Air { time:number; lag:number }

function trunk(w:Walk,{time,lag}:Air):Bend {
  const drop = height(w)-640, turn = (1.6*w.pace+.7*w.pace*Math.cos((w.phase-.08)*4*Math.PI))*deg;
  const nod = -turn*.8+.9*w.pace*deg*Math.cos((w.phase-.2)*4*Math.PI);
  const hem = Math.sin((w.phase-.1)*2*Math.PI)*w.pace, bounce = Math.sin((w.phase-.12)*4*Math.PI)*w.pace;
  return (x,y)=>{
    const head = 1-ease(292,345,y);
    let [dx,dy] = spin(x-372,y-325,nod*head);
    dx += 372;dy += 325;
    // Loose hair behind, the horns stay with the skull.
    const hair = head*ease(405,540,x)*ease(90,170,y);
    dy += hair*(bounce*7+Math.sin(time*2.1+x*.02)*1.5);dx += hair*(lag*26+Math.sin(time*1.7)*1.5);
    // Locks at the front, the tassels and the hem swing on their own.
    const tassel = (1-ease(300,318,x))*ease(385,590,y)*(1-ease(596,640,y)), skirt = ease(560,740,y);
    dx += tassel*(hem*9+lag*20)+skirt*(hem*(x<370?6:10)+lag*12)+skirt*bounce*3*Math.sin(x*.03);
    dy += skirt*bounce*2.5;
    const [tx,ty] = spin(dx-376,dy-640,turn);
    return [tx+376,ty+640+drop];
  };
}
function armBend(side:'far'|'near',w:Walk,air:Air,body:Bend):Bend {
  const {shoulder,elbow,rest} = arms[side], [sx,sy] = body(shoulder[0],shoulder[1]), still = Math.sin(air.time*1.3);
  const now = swing(side,w,.02), a = now.upper-rest, b = now.upper+now.fore-(rest+(side==='near'?-3:2)*deg);
  const e = spin(elbow[0]-shoulder[0],elbow[1]-shoulder[1],a), droop = (11-6*w.pace)*deg;
  const line = lean(shoulder,elbow);
  return (x,y)=>{
    const up = ease(-14,36,y-shoulder[1]);
    // The skin above the armlet belongs to the shoulder.
    if (up<1) {
      const [bx,by] = body(x,y), [dx,dy] = spin(x-shoulder[0],y-shoulder[1],a);
      return [mix(bx,sx+dx,up),mix(by,sy+dy,up)];
    }
    const across = (x-shoulder[0])*Math.cos(line)+(y-shoulder[1])*Math.sin(line);
    const far = side==='near'?bound((across-(y<640?62:74))/600,0,1.1):0;
    const fold = ease(-46,46,(y-elbow[1])*Math.cos(line)-(x-elbow[0])*Math.sin(line));
    const arm = (angle:number,turn:number,ex:number,ey:number):[number,number]=>{
      if (fold<=0) {const [dx,dy]=spin(x-shoulder[0],y-shoulder[1],angle);return [sx+dx,sy+dy]}
      const [dx,dy] = spin(x-elbow[0],y-elbow[1],mix(angle,turn,fold));
      return [sx+ex+dx,sy+ey+dy];
    };
    const [ax,ay] = arm(a,b,e[0],e[1]);
    if (far<=0) return [ax,ay];
    // The long sleeve answers later and less the farther it is from the arm, and a wave runs along it.
    const then = swing('near',w,.02+far*.24), free = Math.sqrt(far);
    // What hangs below the hand stays behind it.
    const under = ease(690,800,y)*(1-far)*.5;
    const turn = mix(then.upper-rest,-1*deg,Math.max(free*.82,under))+droop*free;
    const [dx,dy] = spin(x-shoulder[0],y-shoulder[1],turn);
    const wave = far*(Math.sin((w.phase*2-far*1.25)*2*Math.PI)*17*w.pace+Math.sin(air.time*2.2-far*5)*5+still*2);
    const blend = ease(0,.16,far), vx = sx+dx+far*air.lag*30, vy = sy+dy+wave;
    // It never reaches through the floor.
    const low = GROUND-26, fy = vy>low-60?low-60*Math.exp(-(vy-low+60)/60):vy;
    return [mix(ax,vx,blend),mix(ay,fy,blend)];
  };
}
function ribbonBend(w:Walk,{time,lag}:Air,body:Bend):Bend {
  const [rx,ry] = body(412,318);
  return (x,y)=>{
    const s = bound(Math.hypot(x-412,y-318)/650,0,1.1), [dx,dy] = spin(x-412,y-318,(7-3*w.pace)*deg*s);
    const thin = ease(620,730,x)*(1-ease(-14,14,y-530-(x-700)*.175));
    const wave = s*(Math.sin((w.phase*2-s*1.1-thin*.22)*2*Math.PI)*21*w.pace+Math.sin(time*(1.9+thin*.4)-s*4.5)*8);
    return [rx+dx+s*lag*34,ry+dy+wave];
  };
}

const vertex = `#version 300 es
in vec2 at, uv; out vec2 p;
uniform vec2 foot, view; uniform vec3 place; uniform float flip;
void main(){
  p = uv;
  vec2 q = place.xy+(at-foot)*vec2(flip,1.)*place.z;
  gl_Position = vec4(q/view*vec2(2.,-2.)+vec2(-1.,1.),0.,1.);
}`;
const fragment = `#version 300 es
precision highp float;
in vec2 p; out vec4 color;
uniform sampler2D sheet; uniform vec3 light; uniform float alpha;
void main(){vec4 c=texture(sheet,p);color=vec4(c.rgb*light,c.a)*alpha;}`;

const CELL = 22;
interface Mesh { name:string; first:number; count:number; from:number; to:number }

export interface Gait extends Walk, Air { blink:number }

/** Draws the walking figure with the context of `Figure`. */
export class Walker {
  private readonly program:WebGLProgram;
  private readonly array:WebGLVertexArrayObject;
  private readonly buffer:WebGLBuffer;
  private readonly rest:Float32Array;
  private readonly now:Float32Array;
  private readonly meshes:Mesh[] = [];
  private readonly at:Record<string,WebGLUniformLocation|null> = {};

  constructor(private readonly gl:WebGL2RenderingContext) {
    const program = this.program = gl.createProgram();
    for (const [type,source] of [[gl.VERTEX_SHADER,vertex],[gl.FRAGMENT_SHADER,fragment]] as const) {
      const shader = gl.createShader(type)!;
      gl.shaderSource(shader,source);gl.compileShader(shader);gl.attachShader(program,shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program,gl.LINK_STATUS)&&!gl.isContextLost()) throw new Error(gl.getProgramInfoLog(program)??'');
    for (const name of ['foot','view','place','flip','light','alpha']) this.at[name] = gl.getUniformLocation(program,name);
    const points:number[] = [], index:number[] = [], [width,height] = data.size as [number,number];
    for (const {name,at,box} of data.parts) {
      const [x0,y0,x1,y1] = box as [number,number,number,number], first = index.length, from = points.length/4;
      const nx = Math.max(2,Math.ceil((x1-x0)/CELL)), ny = Math.max(2,Math.ceil((y1-y0)/CELL));
      for (let j=0;j<=ny;j++) for (let i=0;i<=nx;i++) {
        const x = mix(x0,x1,i/nx), y = mix(y0,y1,j/ny);
        points.push(x,y,(at[0]!+x-x0)/width,(at[1]!+y-y0)/height);
      }
      for (let j=0;j<ny;j++) for (let i=0;i<nx;i++) {
        const a = from+j*(nx+1)+i;
        index.push(a,a+1,a+nx+1,a+1,a+nx+2,a+nx+1);
      }
      this.meshes.push({name,first,count:index.length-first,from,to:points.length/4});
    }
    this.rest = new Float32Array(points);this.now = this.rest.slice();
    this.array = gl.createVertexArray();this.buffer = gl.createBuffer();
    gl.bindVertexArray(this.array);
    gl.bindBuffer(gl.ARRAY_BUFFER,this.buffer);gl.bufferData(gl.ARRAY_BUFFER,this.now,gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,gl.createBuffer());
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,new Uint16Array(index),gl.STATIC_DRAW);
    for (const [name,offset] of [['at',0],['uv',8]] as const) {
      const place = gl.getAttribLocation(program,name);
      gl.enableVertexAttribArray(place);gl.vertexAttribPointer(place,2,gl.FLOAT,false,16,offset);
    }
    gl.bindVertexArray(null);
  }
  draw(sheet:WebGLTexture,view:Point,place:readonly [number,number,number],flip:boolean,light:readonly [number,number,number],alpha:number,gait:Gait) {
    const {gl,rest,now} = this, body = trunk(gait,gait);
    const bends:Record<string,Bend> = {body,blink:body,ribbon:ribbonBend(gait,gait,body),farleg:legBend('far',gait),nearleg:legBend('near',gait),
      fararm:armBend('far',gait,gait,body),neararm:armBend('near',gait,gait,body)};
    for (const {name,from,to} of this.meshes) {
      const bend = bends[name]!;
      for (let i=from*4;i<to*4;i+=4) {const [x,y]=bend(rest[i]!,rest[i+1]!);now[i]=x;now[i+1]=y}
    }
    gl.useProgram(this.program);gl.bindVertexArray(this.array);
    gl.bindBuffer(gl.ARRAY_BUFFER,this.buffer);gl.bufferSubData(gl.ARRAY_BUFFER,0,now);
    gl.uniform2f(this.at.foot!,376,GROUND);gl.uniform2f(this.at.view!,...view);gl.uniform3f(this.at.place!,...place);
    gl.uniform1f(this.at.flip!,flip?-1:1);gl.uniform3f(this.at.light!,...light);
    gl.activeTexture(gl.TEXTURE0);gl.bindTexture(gl.TEXTURE_2D,sheet);
    for (const {name,first,count} of this.meshes) {
      const shown = name==='blink'?gait.blink:1;
      if (shown<=0) continue;
      gl.uniform1f(this.at.alpha!,alpha*shown);
      gl.drawElements(gl.TRIANGLES,count,gl.UNSIGNED_SHORT,first*2);
    }
    gl.bindVertexArray(null);
  }
}
