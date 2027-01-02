import { backdrop } from '../backdrop';
import type { Reaction } from '../pose';
import { bound, layout, place, project, unproject, type Item, type View } from '../space';
import type { Room } from '../sync';
import type { Mood } from '../dialogue';
import { Expression } from './expression';
import { Figure, type Motion, type Sprite } from './figure';
import { HEAD, poses, type PoseName } from './poses';
import { attend, gesturePose, Resident, sceneAt, sleeping, type Floor, type Place, type Shown, type Wish } from './routine';
import type { Gait } from './walker';
import { fixtures, giftArt, Pictures, wall, type Light } from './scenery';
import { partAt } from './touch';

export interface LivingInput {
  room:Room; view:View; action:Reaction;
  /** Someone is talking to her, or an answer is on its way. */
  attending:boolean;
  /** She comes to the front to greet until this time (performance.now). */
  welcomeUntil:number;
  /** Something is being looked at together at the side of the room. */
  watching:boolean;
  focus:{x:number;y:number;until:number};
  burst:{at:number;contact:boolean};
  voice:{open:number;form:number;speaking:boolean};
  /** Vellium's present feeling, already turned into a mood. Never stored here. */
  feeling?:{mood:Mood;strength:number}|undefined;
  energy?:number|undefined;
  photo?:CanvasImageSource|undefined;
  reduced:boolean;
  clock?:Date|undefined;
  /** Height in CSS pixels that a control bar covers at the top. She is framed below it. */
  top?:number|undefined;
}
export interface Hit {
  part?:ReturnType<typeof partAt>|undefined;
  x:number; y:number;
  item?:Item|undefined;
  /** From the pointer to where the furniture stands, so that it is carried by the held point. */
  grip?:{x:number;y:number}|undefined;
  floor:Floor;
  onFloor:boolean;
}

const standing:Record<Place,(room:Room)=>Floor> = {
  desk:room=>{const p=place(room,'desk');return {x:p.x,z:p.z-1}},
  sofa:room=>{const p=place(room,'sofa');return {x:p.x,z:p.z+80}},
  window:()=>({x:212,z:24}),
  shelf:room=>{const p=place(room,'shelf');return {x:p.x-86,z:p.z+34}},
  plant:room=>{const p=place(room,'plant');return {x:p.x+128,z:p.z+4}},
  front:()=>({x:8,z:462}),
};
const tint:Record<Light,readonly [number,number,number]> = {day:[1,1,1],evening:[1,.92,.85],night:[.8,.75,.88]};
const onSofa = (pose:PoseName)=>pose==='lie'||pose==='sleep';

export class Living {
  /** What she is doing, for the header. */
  label = '';
  private readonly context:CanvasRenderingContext2D;
  private readonly figure = new Figure();
  private readonly pictures = new Pictures();
  private readonly expression = new Expression();
  private readonly sky = document.createElement('canvas');
  private skyKey = '';
  private resident?:Resident;
  private last = 0;
  private camera?:{x:number;y:number;zoom:number};
  private scale = 1; private ox = 0; private oy = 0; private cam = 0;
  /** How far the view may be moved from her now. */
  private range = {left:0,right:0,up:0,down:0,depth:1};
  private gazeX = 0; private gazeY = 0; private attention = 0;
  private eyeX = 0; private eyeY = 0; private glance = {x:0,y:0,until:0};
  private lag = 0; private lagSpeed = 0; private roll = 0;
  private carried?:{item:Item;spot:Floor}|undefined;
  private hover = {x:0,y:0,until:0};
  private readonly boxes = new Map<Item,{x:number;y:number;w:number;h:number}>();
  private drawn:Sprite[] = [];
  private speechStart = 0; private speech = '';

  constructor(private readonly canvas:HTMLCanvasElement) {
    this.context = canvas.getContext('2d')!;
    this.sky.width = 1600; this.sky.height = 900;
  }
  get asleep() {return !!this.resident && sleeping(this.resident.now.pose)}
  get lost() {return this.figure.failed}

  private wish(input:LivingInput,date:Date,light:Light):Wish {
    const {room,view,action} = input, now = performance.now();
    const home = room.scene==='home';
    const scene = sceneAt(room.life.activity,date.getTime(),{night:light==='night',energy:input.energy});
    this.label = scene.label;
    let at:Place = home?scene.at:'front', pose = scene.pose;
    if (now<input.welcomeUntil || view.standing || view.editing&&!home) {at='front';pose='stand'}
    else if (!home) pose = Math.floor(date.getTime()/40000)%3===1?'angle':Math.floor(date.getTime()/40000)%3===2?'back':'stand';
    else if (input.watching) {at='sofa';pose='look';this.label='一緒に見てる'}
    if (input.attending) {
      // She answers from where she is; walking over is for greetings.
      const shown = this.resident?.now;
      if (shown && now>=input.welcomeUntil && !view.standing) {
        if (shown.at==='floor') return {pose:'stand',at,spot:standing[at](room)};
        if (shown.at!==at) {at=shown.at;pose=shown.pose}
      }
      // What is being watched together stays in view while they talk about it.
      if (pose!=='look'||!input.watching) pose = attend(pose);
    }
    const gesture = gesturePose(action.gesture,this.resident?.now.at??at,pose);
    if (gesture && (this.resident?.now.at??at)===at) pose = gesture;
    return {pose,at,spot:standing[at](room)};
  }

  frame(now:number,input:LivingInput) {
    const {canvas,context:c} = this;
    const dpr = Math.min(2,window.devicePixelRatio||1);
    const width = Math.round(canvas.clientWidth*dpr), height = Math.round(canvas.clientHeight*dpr);
    if (!width||!height) return;
    if (canvas.width!==width||canvas.height!==height) {canvas.width=width;canvas.height=height}
    const dt = Math.min(.1,Math.max(.001,(now-(this.last||now-16))/1000));this.last=now;
    const time = now/1000, date = input.clock??new Date(), hour = date.getHours(), {room,view,reduced} = input;
    const light:Light = room.light!=='auto'?room.light:hour<6||hour>=19?'night':hour>=16?'evening':'day';
    const weather = room.weather!=='auto'?room.weather:date.getDate()%5===0?(date.getMonth()===0?'snow':'rain'):'clear';

    const wish = this.wish(input,date,light);
    this.resident ??= new Resident(wish);
    const shown = this.resident.update(dt,wish,input.attending&&now>=input.welcomeUntil,pose=>this.figure.ready(pose),reduced);
    if (!shown.walking && shown.at===wish.at) this.figure.ready(wish.pose);
    // Seats and gestures nearby are loaded ahead so that an answer is never late.
    if (Math.floor(now/900)!==Math.floor((now-dt*1000)/900)) this.prepare(shown);

    this.aim(room,shown,view,width,height,Math.min(height*.4,(input.top??0)*dpr),dt,reduced);
    this.background(room,light,weather,time,width,height,reduced);
    const motion = this.motion(now,dt,time,input,shown);
    const gait:Gait = {phase:shown.phase,pace:shown.pace,time:reduced?0:time,lag:motion.lag*(shown.flip?-1:1),blink:motion.face.shut};
    this.layers(room,light,view,shown,motion,gait,input);
    this.effects(c,now,time,shown,input);
    c.setTransform(1,0,0,1,0,0);
    if (light==='night') {
      const shade = c.createRadialGradient(width/2,height*.45,Math.min(width,height)*.2,width/2,height/2,Math.max(width,height)*.75);
      shade.addColorStop(0,'#1b154000');shade.addColorStop(1,'#16113866');
      c.fillStyle = shade;c.fillRect(0,0,width,height);
    }
  }

  private prepare(shown:Shown) {
    const near:PoseName[] = shown.at==='desk'?['dwave','stand','walk']:shown.at==='sofa'?['swave','stand','walk']:['wave','walk'];
    near.find(pose=>!this.figure.ready(pose));
  }

  private aim(room:Room,shown:Shown,view:View,width:number,height:number,top:number,dt:number,reduced:boolean) {
    const info = poses[shown.pose], lying = onSofa(shown.pose);
    const p = project(shown.spot,0);
    const seated = shown.at==='sofa'||shown.at==='desk';
    // The desk hides her legs, so the frame rests on the desk instead of the floor.
    const tall = (info.foot[1]-(info.eye[1]-HEAD/info.scale*2.6))*info.scale*p.scale;
    const lifted = shown.at==='desk'?fixtures.desk.top*p.scale:0;
    const zoom = view.zoom*(view.editing?1:lying?1.02:seated?1.1:.98);
    // Arranging, the view stays on the middle and moves only as far as the chosen piece needs.
    const piece = place(room,view.selected), half = width/this.scale/2/project(piece).scale*.68;
    const wanted = {x:view.editing?bound(0,piece.x-half,piece.x+half):shown.spot.x,y:p.y-lifted-tall*.5+(seated?18:8),zoom};
    const camera = this.camera ??= {...wanted};
    const ease = reduced?1:1-Math.exp(-dt*2.6);
    camera.x += (wanted.x-camera.x)*ease;camera.y += (wanted.y-camera.y)*ease;camera.zoom += (wanted.zoom-camera.zoom)*ease;
    const cover = Math.max(width/wall.width,height/wall.height);
    this.scale = Math.max(cover,view.editing?Math.min(width/1360,height/860):Math.min(width/520,(height-top)/730)*camera.zoom);
    const spanX = width/this.scale, spanY = height/this.scale;
    const depth = project({x:0,z:0}).scale, reach = Math.max(0,(wall.width+260-spanX)/2)/depth;
    const x = bound(camera.x,-reach,reach);
    this.cam = bound(x+view.offset,-reach,reach);
    const y = view.editing?wall.top+wall.height/2+20:camera.y;
    const middle = view.editing?height/2:(height+top)/2, above = middle/this.scale;
    const upper = wall.top+above, lower = wall.top+wall.height-spanY+above, rest = bound(y,upper,lower);
    this.oy = middle-bound(rest+(view.rise??0),upper,lower)*this.scale;
    this.range = {left:-reach-x,right:reach-x,up:upper-rest,down:lower-rest,depth:view.editing?depth:p.scale};
    this.ox = width/2-800*this.scale;
  }

  private background(room:Room,light:Light,weather:'clear'|'rain'|'snow',time:number,width:number,height:number,reduced:boolean) {
    const c = this.context, home = room.scene==='home';
    c.setTransform(1,0,0,1,0,0);
    c.fillStyle = light==='night'?'#292639':'#e8d4bf';c.fillRect(0,0,width,height);
    c.setTransform(this.scale,0,0,this.scale,this.ox,this.oy);
    const key = [room.scene,light,weather].join('/');
    if (key!==this.skyKey) {backdrop(this.sky.getContext('2d')!,room.scene==='home'?'window':room.scene,light,weather);this.skyKey=key}
    const drift = this.cam*.16;
    // The view keeps its proportions; the bigger plate only leaves room for the camera.
    const grow = home?1.02:Math.max(1.32,height/this.scale/880);
    const edge = 450-450*grow;
    // A tall window looks above the plate, where the sky only goes on.
    c.drawImage(this.sky,0,0,1600,1,800-800*grow-drift,edge-400,1600*grow,401);
    c.drawImage(this.sky,800-800*grow-drift,edge,1600*grow,900*grow);
    if (room.scene!=='plain' && weather!=='clear' && !reduced) {
      c.fillStyle = '#ffffff90';
      for (let i=0;i<150;i++) {
        const x = (i*317+(weather==='snow'?Math.sin(time*.7+i)*14:0))%1600, y = (i*167+time*(weather==='snow'?34+i%9:430))%900;
        c.fillRect(x,y,weather==='snow'?3:1.6,weather==='snow'?3:14);
      }
    }
    if (!home) return;
    const picture = this.pictures.get('room-'+light)??this.pictures.get('room-day');
    if (!picture) {c.fillStyle='#f3dfd8';c.fillRect(-400,-200,2400,1300);return}
    const {left,top,floor} = wall, k = picture.width/wall.width;
    const row = (x:number,y:number,h:number)=>{
      const paint = (at:number)=>c.drawImage(picture,0,(y-top)*k,picture.width,h*k,at,y,wall.width,h+.6);
      paint(x);
      // Past its ends the room goes on mirrored.
      const beyond = x*this.scale+this.ox>0?x:(x+wall.width)*this.scale+this.ox<width?x+wall.width*2:undefined;
      if (beyond===undefined) return;
      c.save();c.translate(beyond,0);c.scale(-1,1);paint(0);c.restore();
    };
    row(left-this.cam*project({x:0,z:0}).scale,top,floor-top);
    // Floorboards slide faster the nearer they are, like the furniture on them.
    for (let y=floor;y<top+wall.height;y+=3) {
      const h = Math.min(3,top+wall.height-y);
      row(left-this.cam*(y+h/2-355)/320,y,h);
    }
  }

  private motion(now:number,dt:number,time:number,input:LivingInput,shown:Shown):Motion {
    const {action,focus,voice,reduced} = input, asleep = sleeping(shown.pose);
    const interested = input.attending||action.gesture!=='none'||voice.speaking||!!action.text;
    const weight = reduced?1:1-Math.exp(-dt*8);
    const follow = now<focus.until, hovered = now<this.hover.until;
    const absorbed = !interested&&!follow&&!hovered&&['write','draw','read','book','music','water'].includes(shown.pose)&&Math.sin(time*.21)>-.86;
    // Left alone her eyes rest ahead and now and then go elsewhere for a moment.
    if (time>this.glance.until) {
      const away = !reduced&&Math.random()<(absorbed?.2:.38), any = (n:number)=>(Math.random()*2-1)*n;
      this.glance = {x:any(away?.5:.08),y:any(away?.24:.05),until:time+(away?.8+Math.random()*1.2:1.8+Math.random()*2.4)};
    }
    const x = asleep?0:follow?focus.x:hovered?this.hover.x:interested?0:this.glance.x;
    const y = asleep?.35:follow?focus.y:hovered?this.hover.y:interested?-.05:this.glance.y;
    // The eyes go first, the head comes after them.
    const quick = reduced?1:1-Math.exp(-dt*17), slow = reduced?1:1-Math.exp(-dt*4.5);
    this.eyeX += (x-this.eyeX)*quick;this.eyeY += (y-this.eyeY)*quick;
    this.gazeX += (x-this.gazeX)*slow;this.gazeY += (y+(absorbed?.3:0)-this.gazeY)*slow;
    this.attention += (Number(interested)-this.attention)*weight;

    if (action.text!==this.speech) {this.speech=action.text;this.speechStart=now}
    // Without a voice the lips still follow the line for about as long as it takes to say.
    const silent = !voice.speaking && !!action.text && now-this.speechStart<300+action.text.length*115;
    const open = voice.speaking?voice.open:silent?Math.max(0,Math.sin(time*13)*.5+Math.sin(time*5.1)*.35+.12):0;

    const walking = shown.walking&&!reduced, pace = asleep?.55:1;
    const breath = reduced?0:Math.sin(time*1.75*pace)*(asleep?1.5:1);
    const beat = shown.pose==='music'&&!interested&&!reduced?Math.sin(time*Math.PI*1.45):0;
    const nodding = action.gesture==='nod'&&!reduced?Math.max(0,Math.sin((now-this.speechStart)/1000*7))*Math.exp(-(now-this.speechStart)/900):0;
    const petted = action.gesture==='pet';
    const roll = this.gazeX*.045+beat*.035+(petted?.05:0)+(reduced?0:Math.sin(time*.52)*.014)+(action.mood==='shy'?.03:0);
    const before = this.roll;
    this.roll += (roll-this.roll)*Math.min(1,dt*7);
    // Hair and sleeves: a light spring pushed by the turning head and by walking.
    const push = (walking?(shown.flip?-1:1)*.16:0)-(this.roll-before)/dt*.5;
    this.lagSpeed += ((push-this.lag)*42-this.lagSpeed*5.2)*dt;
    this.lag = reduced?0:bound(this.lag+this.lagSpeed*dt,-.6,.6);

    const side = shown.flip?-1:1;
    const feeling = action.mood==='neutral'&&!action.text?input.feeling:undefined;
    const mood = feeling?.mood??action.mood;
    const strength = feeling?.strength??action.strength;
    const face = this.expression.update(time,dt,{mood,strength,lookX:this.eyeX*side,lookY:this.eyeY,open,form:voice.form,
      speaking:voice.speaking||silent,asleep:asleep&&!interested,reduced,down:absorbed});
    return {
      roll:this.roll, nod:this.gazeY*.05+nodding*.16+(petted?.05:0)+(asleep?.05+breath*.012:0), lean:this.gazeX*.03,
      turnX:this.gazeX*.9,turnY:this.gazeY*.7-nodding*.3,
      lift:breath*.026,
      sway:1,wind:reduced?0:Math.sin(time*1.1)*.07+Math.sin(time*2.3+.7)*.03,lag:this.lag,
      face,
    };
  }

  private layers(room:Room,light:Light,view:View,shown:Shown,motion:Motion,gait:Gait,input:LivingInput) {
    const c = this.context, {canvas,scale} = this;
    const sprite = (pose:PoseName,spot:Floor,alpha:number):Sprite=>{
      const p = project(spot,this.cam);
      const raised = shown.at==='desk'&&(pose===shown.pose||poses[pose].foot[1]<poses[pose].size[1]*.93)&&deskPose(pose)?fixtures.desk.top*p.scale:0;
      return {pose,x:p.x*scale+this.ox,y:(p.y-raised)*scale+this.oy,scale:p.scale*scale,flip:shown.flip,alpha,motion,gait,light:tint[light]};
    };
    // The new drawing comes in over the old one, which leaves only once it is covered.
    this.drawn = shown.previous&&shown.blend<1
      ?[sprite(shown.previous,shown.before,bound(2.2-shown.blend*2.2,0,1)),sprite(shown.pose,shown.spot,bound(shown.blend*1.7,0,1))]
      :[sprite(shown.pose,shown.spot,1)];
    this.boxes.clear();
    const items = room.scene==='home'?(Object.keys(layout) as Item[]):[];
    const spot = (key:Item)=>this.carried?.item===key?this.carried.spot:place(room,key);
    const queue = items.map(key=>({key,z:spot(key).z})).sort((a,b)=>a.z-b.z);
    let painted = false;
    const person = ()=>{
      painted = true;
      if (!onSofa(shown.pose) && shown.at!=='desk') {
        const p = project(shown.spot,this.cam);
        c.fillStyle = '#4a233326';c.beginPath();c.ellipse(p.x,p.y-2*p.scale,(shown.at==='sofa'?74:58)*p.scale,9*p.scale,0,0,Math.PI*2);c.fill();
      }
      const layer = this.figure.render(canvas.width,canvas.height,this.drawn);
      c.setTransform(1,0,0,1,0,0);c.drawImage(layer,0,0);c.setTransform(scale,0,0,scale,this.ox,this.oy);
    };
    for (const {key,z} of queue) {
      // Behind the desk, yet with her arms on it: the desk is drawn before her. Once she stands it hides her legs.
      if (!painted && z>shown.spot.z && !(key==='desk'&&shown.at==='desk'&&deskPose(shown.pose))) person();
      const p = project(spot(key),this.cam), item = fixtures[key], picture = this.pictures.get(key,light);
      this.boxes.set(key,{x:p.x,y:p.y,w:item.width*p.scale,h:item.height*p.scale});
      c.save();c.translate(p.x,p.y);c.scale(p.scale,p.scale);
      c.fillStyle = '#4a233329';c.beginPath();c.ellipse(0,-3,item.width*.5,11,0,0,Math.PI*2);c.fill();
      const hidden = key==='sofa'&&onSofa(shown.pose)&&shown.blend>=1&&!shown.previous;
      if (picture&&!hidden) c.drawImage(picture,-item.width/2,-item.height,item.width,item.height);
      if (key==='frame'&&input.photo) {
        const [x,y,w,h] = fixtures.frame.canvas;
        c.drawImage(input.photo,x,y,w,h);
      }
      if (key==='desk'&&room.gift!=='none') {
        const art = giftArt[room.gift], gift = this.pictures.get('gift-'+room.gift,light);
        if (gift) c.drawImage(gift,art.x-art.width/2,-fixtures.desk.top+fixtures.desk.depth*.42-art.height,art.width,art.height);
      }
      if (view.editing&&view.selected===key) {
        c.strokeStyle='#fff';c.lineWidth=5;c.beginPath();c.ellipse(0,0,item.width*.55,24,0,0,Math.PI*2);c.stroke();
      }
      c.restore();
    }
    if (!painted) person();
  }

  /** The point of the body in room pixels, following the plate that is shown. */
  private onScreen(x:number,y:number) {
    const s = this.drawn.at(-1)!, info = poses[s.pose], k = s.scale*info.scale;
    return {x:s.x+(x-info.foot[0])*k*(s.flip?-1:1),y:s.y+(y-info.foot[1])*k,unit:HEAD*s.scale};
  }

  private effects(c:CanvasRenderingContext2D,now:number,time:number,shown:Shown,input:LivingInput) {
    const info = poses[shown.pose];
    c.setTransform(1,0,0,1,0,0);
    const float = (at:{x:number;y:number;unit:number},paint:(t:number,i:number,u:number)=>void,count:number,period:number)=>{
      for (let i=0;i<count;i++) {
        const t = ((time+i*period/count)%period)/period;
        c.save();c.globalAlpha = Math.sin(Math.PI*t)*.85;c.translate(at.x,at.y);paint(t,i,at.unit);c.restore();
      }
    };
    if (!input.reduced && shown.blend>=1) {
      if (shown.pose==='tea'&&info.hands[0]) float(this.onScreen((info.hands[0][0]+info.hands[1]![0])/2,info.hands[0][1]),(t,i,u)=>{
        c.globalAlpha *= .38;c.strokeStyle='#fff';c.lineWidth=u*.09;c.lineCap='round';c.beginPath();
        for (let k=0;k<=8;k++) {
          const y = -u*(.75+t*.7+k*.075), x = (i-1)*u*.16+Math.sin(k*.8+time*2+i*2)*u*.07;
          if (k) c.lineTo(x,y);else c.moveTo(x,y);
        }
        c.stroke();
      },3,3.2);
      const text = (glyphs:string,color:string,size:number)=>float(this.onScreen(info.eye[0]+HEAD/info.scale*1.7,info.eye[1]-HEAD/info.scale*1.3),(t,i,u)=>{
        c.font = `700 ${u*size*(.6+t*.5)}px system-ui,sans-serif`;
        c.lineWidth=u*.1;c.strokeStyle='#fff9';c.fillStyle=color;
        const x = u*(t*.9+Math.sin(t*6+i)*.12), y = -u*t*1.4, glyph = glyphs[i%glyphs.length]!;
        c.strokeText(glyph,x,y);c.fillText(glyph,x,y);
      },2,4.6);
      if (sleeping(shown.pose)) text('zZ','#8b83b8',.72);
      if (shown.pose==='music'&&!input.attending) text('♪♫','#d96a91',.78);
    }
    const {at,contact} = input.burst, t0 = (now-at)/(contact?950:1800);
    if (t0>=0&&t0<1&&!input.reduced) {
      const palm = contact&&info.hands[0], p = palm?this.onScreen(palm[0],palm[1]):this.onScreen(info.eye[0],info.eye[1]), u = p.unit/HEAD;
      const count = contact?9:24;
      for (let i=0;i<count;i++) {
        const t = Math.max(0,(t0-(i%5)*.03)/(1-(i%5)*.03));
        if (!t) continue;
        const a = 2*Math.PI*i/count+.24*t, r = (contact?11+92*t:92+76*t)*(1+i%3*.19)*u;
        c.save();c.globalAlpha=Math.min(1,9*t,2.6*(1-t));
        c.translate(p.x+Math.cos(a)*r,p.y+Math.sin(a)*r+t*t*54*u);c.rotate(a+2*t);
        const size = (7+i%6)*Math.min(1,t*7)*u;
        for (let k=0;k<5;k++) {c.rotate(2*Math.PI/5);c.fillStyle=i%3?'#ffb7cf':'#ffd9e6';c.beginPath();c.ellipse(0,-size*.67,size*.43,size*.6,0,0,Math.PI*2);c.fill()}
        c.fillStyle='#ffc15a';c.beginPath();c.arc(0,0,size*.29,0,Math.PI*2);c.fill();
        c.restore();
      }
    }
  }

  hit(clientX:number,clientY:number):Hit {
    const b = this.canvas.getBoundingClientRect();
    const px = (clientX-b.left)*this.canvas.width/b.width, py = (clientY-b.top)*this.canvas.height/b.height;
    const x = (px-this.ox)/this.scale, y = (py-this.oy)/this.scale;
    const floor = unproject(x,y,this.cam), onFloor = y>wall.floor;
    const item = [...this.boxes].reverse().find(([,r])=>Math.abs(x-r.x)<r.w/2&&y>r.y-r.h&&y<r.y)?.[0];
    const box = item&&this.boxes.get(item), grip = box&&{x:box.x-x,y:box.y-y};
    const s = this.drawn.at(-1);
    if (!s) return {x:0,y:0,item,grip,floor,onFloor};
    const info = poses[s.pose], k = s.scale*info.scale, side = s.flip?-1:1;
    const u = (px-s.x)/k*side+info.foot[0], v = (py-s.y)/k+info.foot[1];
    const local = {x:(px-s.x)/s.scale,y:(py-s.y)/s.scale};
    const solid = this.figure.covers(px,py);
    // Lying down, the plate also holds the sofa: only the girl herself answers to a touch.
    const own = !onSofa(s.pose)||info.hands.some(p=>Math.hypot(u-p[0],v-p[1])<HEAD/info.scale*1.4)||Math.hypot(u-info.eye[0],v-info.eye[1])<HEAD/info.scale*3.2;
    const palm = ['dwave','swave','wave'].includes(s.pose);
    return {...local,item,grip,floor,onFloor,...(solid&&own?{part:partAt(info,u,v,palm)}:{})};
  }
  /** The floor under furniture held by `grip` with the pointer here. */
  under(clientX:number,clientY:number,grip = {x:0,y:0}):Floor {
    const b = this.canvas.getBoundingClientRect(), k = this.canvas.width/b.width;
    return unproject(((clientX-b.left)*k-this.ox)/this.scale+grip.x,((clientY-b.top)*k-this.oy)/this.scale+grip.y,this.cam);
  }
  /** Shows furniture where it is being carried; nothing puts it back to where the room has it. */
  carry(item?:Item,spot?:Floor) {this.carried = item&&spot?{item,spot}:undefined}
  /** The view after a drag by this many CSS pixels: what was under the pointer stays under it, within the room. */
  pan(view:View,dx:number,dy:number):{offset:number;rise:number} {
    const {left,right,up,down,depth} = this.range, k = this.canvas.width/this.canvas.getBoundingClientRect().width/this.scale;
    return {offset:bound(bound(view.offset,left,right)-dx*k/depth,left,right),rise:bound(bound(view.rise??0,up,down)-dy*k,up,down)};
  }
  /** Lets her eyes follow a pointer near her. */
  watch(clientX:number,clientY:number) {
    const s = this.drawn.at(-1);
    if (!s) return;
    const b = this.canvas.getBoundingClientRect(), info = poses[s.pose], eye = this.onScreen(...info.eye);
    const dx = ((clientX-b.left)*this.canvas.width/b.width-eye.x)/eye.unit, dy = ((clientY-b.top)*this.canvas.height/b.height-eye.y)/eye.unit;
    if (Math.hypot(dx,dy)<9) this.hover={x:bound(dx/3.6,-1,1),y:bound(dy/3.6,-1,1),until:performance.now()+900};
  }
  dispose() {this.figure.dispose()}
}
const deskPose = (pose:PoseName)=>['write','read','draw','chin','dwave'].includes(pose);
