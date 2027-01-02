import { plate, faces, eyes, poses, HEAD, type PoseInfo, type PoseName } from './poses';
import { lidCurves, type FaceMix, type Lids } from './expression';
import { Walker, type Gait } from './walker';

/** Everything that bends one plate. Lengths are in head units, the distance between the eyes. */
export interface Motion {
  roll:number; nod:number; lean:number; turnX:number; turnY:number;
  lift:number; sway:number; wind:number; lag:number;
  face:FaceMix;
}
export interface Sprite {
  pose:PoseName; x:number; y:number; scale:number; flip:boolean; alpha:number;
  motion:Motion; light:readonly [number,number,number];
  /** How she walks. The walk is a jointed figure, not a plate. */
  gait:Gait;
}

/** How much of the face the eye strips cover, in heads. */
const EYES = ['2.189189','.972973'];

const vertex = `#version 300 es
in vec2 corner; out vec2 p;
uniform vec2 size, foot, view; uniform vec3 place; uniform float flip;
void main(){
  // A margin lets hair and sleeves swing past the edge of their plate.
  p = (corner*1.12-.06)*size;
  vec2 at = place.xy+(p-foot)*vec2(flip,1.)*place.z;
  gl_Position = vec4(at/view*vec2(2.,-2.)+vec2(-1.,1.),0.,1.);
}`;
const fragment = `#version 300 es
precision highp float;
in vec2 p; out vec4 color;
uniform sampler2D plate, cells, eyeball;
uniform vec2 size, eye, turn, head, mouth;
uniform vec4 face;
uniform vec2 cell;
uniform vec3 light;
uniform float unit, tilt, roll, lift, sway, wind, lag, alpha, hasFace;
uniform vec2 shut;
uniform float talking, cheek, eyeUnit, eyeTilt, irisSize;
// Per eye: the ends across, the middle of the iris; how far it is moved now, its width, the cheek below.
uniform vec4 eyeAt[2], eyeGo[2];
uniform float up0[18], lo0[18], up1[18], lo1[18];
mat2 spin(float a){float s=sin(a),c=cos(a);return mat2(c,s,-s,c);}
vec4 read(sampler2D t, vec2 uv){
  vec2 e=step(vec2(0.),uv)*step(uv,vec2(1.));
  return texture(t,uv)*e.x*e.y;
}
vec4 part(float index, vec2 uv, vec4 base){
  if(index<0.)return base;
  vec2 at=vec2(mod(index,3.),floor(index/3.));
  return texture(cells,(at+clamp(uv,.008,.992))/3.);
}
float lid(float a[18], int k, float t){
  int i=int(min(floor(t),7.))+k*9;
  return mix(a[i],a[i+1],t-floor(min(t,7.)));
}
// Four strips above one another: the white, the iris, its shape, and the opening between the lids.
vec3 strip(float n, vec2 at){
  vec2 uv=at/vec2(${EYES[0]},${EYES[1]})+.5;
  return texture(eyeball,vec2(clamp(uv.x,.004,.996),(n+clamp(uv.y,.01,.99))*.25)).rgb;
}
// The drawn eyes themselves: lids and lashes bend, the iris slides beneath them.
vec4 gaze(vec2 s, out float blush){
  vec2 e=spin(-eyeTilt)*(s-eye)/eyeUnit;
  blush=0.;
  for(int n=0;n<2;n++){
    float size=eyeGo[n].z;
    vec2 c=(e-vec2(eyeAt[n].z+eyeGo[n].w,eyeAt[n].w+.31))/vec2(.3*size/.36,.14);
    blush=max(blush,exp(-dot(c,c)*1.4));
  }
  if(abs(e.x)>${EYES[0]}/2.||abs(e.y)>${EYES[1]}/2.)return read(plate,s/size);
  int k=e.x<0.?0:1;
  vec4 at=eyeAt[k], go=eyeGo[k];
  float t=clamp((e.x-at.x)/(at.y-at.x),0.,1.)*8.;
  float fade=1.-smoothstep(0.,.15,max(at.x-e.x,e.x-at.y));
  float u0=lid(up0,k,t), l0=lid(lo0,k,t);
  float u=u0+(lid(up1,k,t)-u0)*fade, l=l0+(lid(lo1,k,t)-l0)*fade;
  // The lash keeps its thickness; the skin above and below gives.
  float lash=.085, top=u0-.25, end=l0+.15, y=e.y;
  if(y>top&&y<u-lash)y=mix(top,u0-lash,(y-top)/(u-lash-top));
  else if(y>=u-lash&&y<u)y-=u-u0;
  else if(y>=u&&y<l)y=u0+(y-u)*(l0-u0)/(l-u);
  else if(y>=l&&y<end)y=mix(l0,end,(y-l)/(end-l));
  vec4 skin=read(plate,(eye+spin(eyeTilt)*vec2(e.x,y)*eyeUnit)/size);
  float open=strip(3.,vec2(e.x,y)).r;
  if(open<.004)return skin;
  vec2 i=(e-at.zw-go.xy)/irisSize+at.zw;
  vec3 ball=mix(strip(0.,e),strip(1.,i),strip(2.,i).r);
  ball*=1.-.22*clamp((u-u0)*7.,0.,1.)*(1.-smoothstep(0.,.09,e.y-u));
  return vec4(mix(skin.rgb,ball*skin.a,open),skin.a);
}
void main(){
  vec2 q = spin(-tilt)*((p-eye)/unit);
  float r = length(q*vec2(.42,.46));
  float dome = sqrt(max(0.,1.-r*r));
  float inHead = (1.-smoothstep(.95,2.1,q.y))*(1.-smoothstep(2.7,3.5,abs(q.x)));
  float body = 1.-smoothstep(2.4,6.2,q.y);
  vec2 neck = q-vec2(0.,1.7);
  vec2 move = inHead*((spin(roll)*neck-neck)+head+turn*vec2(.15,.12)*dome);
  // The far side of the skull slides the other way: a small turn, not a slide.
  move.x -= inHead*turn.x*.05*(1.-dome);
  // Loose hair answers late.
  move.x += lag*inHead*smoothstep(1.,2.5,length(q))*.5;
  move.y -= lift*body;
  move.x += lift*.25*sign(q.x)*smoothstep(.4,1.4,abs(q.x))*smoothstep(1.6,3.,q.y)*body;
  // Locks and sleeves hang from the shoulders and gain play towards the ends.
  float loose = sway*smoothstep(1.35,3.2,abs(q.x))*smoothstep(1.4,8.,q.y);
  move.x += loose*(wind+lag);
  vec2 s = p-spin(tilt)*move*unit;
  vec4 base;
  if(hasFace>.5){
    float blush;
    base=gaze(s,blush);
    vec2 uv=(s-face.xy)/face.zw;
    if(uv.x>0.&&uv.x<1.&&uv.y>0.&&uv.y<1.){
      vec2 edge=smoothstep(vec2(0.),vec2(.14),uv)*smoothstep(vec2(0.),vec2(.14),1.-uv);
      vec2 m=spin(-tilt)*(s-mouth)/unit;
      float lips=1.-smoothstep(.72,1.1,length(m*vec2(1.7,2.9)));
      vec4 eyes=mix(mix(base,part(0.,uv,base),shut.x),part(1.,uv,base),shut.y);
      vec4 talk=mix(part(cell.x,uv,base),part(cell.y,uv,base),talking);
      base=mix(base,mix(eyes,talk,lips),edge.x*edge.y);
    }
    // Skin only: hair in front of the cheeks stays as it is.
    base.rgb*=mix(vec3(1.),vec3(1.,.74,.76),cheek*blush*smoothstep(.76,.88,base.g)*step(base.b,base.g+.02));
  }else base=read(plate,s/size);
  color=vec4(base.rgb*light,base.a)*alpha;
}`;

interface Loaded { plate:WebGLTexture; faces?:WebGLTexture; eyes?:WebGLTexture; used:number }

/** Paints the character's plates into one transparent canvas laid over the room. */
export class Figure {
  readonly canvas = document.createElement('canvas');
  private readonly gl:WebGL2RenderingContext;
  private program!:WebGLProgram;
  private walker!:Walker;
  private readonly at = new Map<string,WebGLUniformLocation|null>();
  private readonly loaded = new Map<PoseName,Loaded>();
  private readonly loading = new Map<PoseName,Promise<void>>();
  private closed = false;
  failed = false;

  constructor() {
    const gl = this.canvas.getContext('webgl2',{alpha:true,premultipliedAlpha:true,antialias:false,preserveDrawingBuffer:true});
    if (!gl) throw new Error('WebGL 2 を利用できません。');
    this.gl = gl;
    this.setup();
    this.canvas.addEventListener('webglcontextlost',event=>{event.preventDefault();this.failed=true});
    this.canvas.addEventListener('webglcontextrestored',()=>{
      this.loaded.clear();this.at.clear();this.setup();this.failed=false;
    });
  }
  private setup() {
    const gl = this.gl, program = gl.createProgram();
    for (const [type,source] of [[gl.VERTEX_SHADER,vertex],[gl.FRAGMENT_SHADER,fragment]] as const) {
      const shader = gl.createShader(type)!;
      gl.shaderSource(shader,source);gl.compileShader(shader);
      if (!gl.getShaderParameter(shader,gl.COMPILE_STATUS) && !gl.isContextLost()) throw new Error(gl.getShaderInfoLog(shader) ?? '');
      gl.attachShader(program,shader);
    }
    gl.linkProgram(program);gl.useProgram(program);
    this.program = program;
    gl.bindBuffer(gl.ARRAY_BUFFER,gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([0,0,1,0,0,1,1,1]),gl.STATIC_DRAW);
    const corner = gl.getAttribLocation(program,'corner');
    gl.enableVertexAttribArray(corner);
    gl.vertexAttribPointer(corner,2,gl.FLOAT,false,0,0);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
    gl.uniform1i(this.uniform('cells'),1);gl.uniform1i(this.uniform('eyeball'),2);
    this.walker = new Walker(gl);
    gl.useProgram(program);
  }
  private uniform(name:string) {
    if (!this.at.has(name)) this.at.set(name,this.gl.getUniformLocation(this.program,name));
    return this.at.get(name)!;
  }
  private async texture(url:string) {
    const image = new Image();
    image.src = url;
    await image.decode();
    const gl = this.gl, texture = gl.createTexture();
    if (this.closed) return texture;
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D,texture);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL,true);
    gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,image);
    gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR_MIPMAP_LINEAR);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
    return texture;
  }
  /** Starts loading a pose and tells whether it can be shown now. */
  ready(name:PoseName) {
    const held = this.loaded.get(name);
    if (held) {held.used=performance.now();return true}
    if (!this.loading.has(name) && !this.closed && !this.failed) {
      const job = (async()=>{
        const cells = faces(name), balls = eyes(name);
        const [body,face,ball] = await Promise.all([this.texture(plate(name)),cells?this.texture(cells):undefined,balls?this.texture(balls):undefined]);
        this.loaded.set(name,{plate:body,...(face&&ball?{faces:face,eyes:ball}:{}),used:performance.now()});
        this.trim();
      })().catch(()=>{ /* A missing plate keeps the present pose; the next request tries again. */ })
        .finally(()=>this.loading.delete(name));
      this.loading.set(name,job);
    }
    return false;
  }
  /** Keeps the recent poses only: one plate with its mip levels is about 8 MB. */
  private trim() {
    const old = [...this.loaded].sort((a,b)=>b[1].used-a[1].used).slice(10);
    for (const [name,item] of old) {
      this.gl.deleteTexture(item.plate);
      if (item.faces) this.gl.deleteTexture(item.faces);
      if (item.eyes) this.gl.deleteTexture(item.eyes);
      this.loaded.delete(name);
    }
  }
  render(width:number,height:number,sprites:readonly Sprite[]) {
    const {gl,canvas} = this;
    if (canvas.width!==width||canvas.height!==height) {canvas.width=width;canvas.height=height}
    gl.viewport(0,0,width,height);
    gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT);
    for (const sprite of sprites) {
      const held = this.loaded.get(sprite.pose), info = poses[sprite.pose], m = sprite.motion;
      if (!held || sprite.alpha<=0) continue;
      held.used = performance.now();
      if (sprite.pose==='walk') {
        this.walker.draw(held.plate,[width,height],[sprite.x,sprite.y,sprite.scale*info.scale],sprite.flip,sprite.light,sprite.alpha,sprite.gait);
        gl.useProgram(this.program);
        continue;
      }
      const set = (name:string,...v:number[])=>{
        const l = this.uniform(name);
        if (v.length===1) gl.uniform1f(l,v[0]!);
        else if (v.length===2) gl.uniform2f(l,v[0]!,v[1]!);
        else if (v.length===3) gl.uniform3f(l,v[0]!,v[1]!,v[2]!);
        else gl.uniform4f(l,v[0]!,v[1]!,v[2]!,v[3]!);
      };
      const side = sprite.flip?-1:1;
      set('size',...info.size);set('foot',...info.foot);set('view',width,height);
      set('place',sprite.x,sprite.y,sprite.scale*info.scale);set('flip',side);
      set('eye',...info.eye);set('unit',HEAD/info.scale);set('tilt',info.tilt);
      set('roll',m.roll*side);set('head',m.lean*side,m.nod);set('turn',m.turnX*side,m.turnY);
      set('lift',m.lift);set('sway',info.sway);set('wind',m.wind*side);set('lag',m.lag*side);
      set('light',...sprite.light);set('alpha',sprite.alpha);
      set('hasFace',held.faces?1:0);
      if (info.face) {
        const {lids,shut,laugh,cheek,mouth,mouthBlend} = m.face;
        set('face',...info.face);set('mouth',...info.mouth!);
        set('cell',...mouth);set('talking',mouthBlend);set('shut',shut,laugh);set('cheek',cheek);
        this.look(info.eyes!,lids);
      }
      gl.activeTexture(gl.TEXTURE2);gl.bindTexture(gl.TEXTURE_2D,held.eyes??held.plate);
      gl.activeTexture(gl.TEXTURE1);gl.bindTexture(gl.TEXTURE_2D,held.faces??held.plate);
      gl.activeTexture(gl.TEXTURE0);gl.bindTexture(gl.TEXTURE_2D,held.plate);
      gl.drawArrays(gl.TRIANGLE_STRIP,0,4);
    }
    return canvas;
  }
  private look({unit,tilt,of}:NonNullable<PoseInfo['eyes']>,lids:Lids) {
    const {gl} = this, now = of.map((eye,i)=>lidCurves(eye,lids,i?-1:1));
    // Seen from the side an eye is narrower, and so is the way its iris goes.
    const go = of.flatMap(({size},i)=>[lids.lookX*.072*size/.36,lids.lookY*.047,size,(i?.06:-.06)*size/.36]);
    gl.uniform1f(this.uniform('eyeUnit'),unit);gl.uniform1f(this.uniform('eyeTilt'),tilt);gl.uniform1f(this.uniform('irisSize'),lids.iris);
    gl.uniform4fv(this.uniform('eyeAt'),of.flatMap(eye=>[...eye.x,...eye.iris]));gl.uniform4fv(this.uniform('eyeGo'),go);
    gl.uniform1fv(this.uniform('up0'),of.flatMap(eye=>eye.up));gl.uniform1fv(this.uniform('lo0'),of.flatMap(eye=>eye.lo));
    gl.uniform1fv(this.uniform('up1'),now.flatMap(eye=>eye.up));gl.uniform1fv(this.uniform('lo1'),now.flatMap(eye=>eye.lo));
  }
  /** Whether the last picture has something at this pixel. */
  covers(x:number,y:number) {
    const gl = this.gl, pixel = new Uint8Array(4);
    gl.readPixels(Math.round(x),Math.round(this.canvas.height-y),1,1,gl.RGBA,gl.UNSIGNED_BYTE,pixel);
    return pixel[3]!>90;
  }
  dispose() {
    this.closed = true;
    this.gl.getExtension('WEBGL_lose_context')?.loseContext();
  }
}
