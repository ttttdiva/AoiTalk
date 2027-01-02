// 鳴花ヒメの部屋(3D)。117_Opus5.6_3DStudio/rooms/hime で組んで光を焼いたデータを、three.js で描く。
// 光は焼き込み済みなので、描画は「色 × 明るさ + 映り込み」だけ。昼・夕方・夜の 3 つを混ぜて時間帯を作る。
import * as THREE from 'three';

const TIMES = ['day', 'evening', 'night'], BALLS = 9;
const bytes = (b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
const picture = (b64) => createImageBitmap(new Blob([bytes(b64)], { type: 'image/webp' }), { premultiplyAlpha: 'none', colorSpaceConversion: 'none' });

const COMMON = /* glsl */`
uniform vec3 uW, uEye, uExpo; uniform float uRange;
uniform sampler2D uEnv0, uEnv1, uEnv2;
vec3 lin(vec3 c){ return c*(c*(c*0.305306+0.682171)+0.012523); }
vec3 dec(vec3 c){ return c*c*uRange; }
vec3 env(vec3 d, float lod){
  vec2 u=vec2(atan(d.x,-d.z)*0.15915494+0.5, 0.5-asin(clamp(d.y,-1.0,1.0))*0.31830989);
  vec3 r=vec3(0.0);
  if(uW.x>0.001) r+=uW.x*dec(textureLod(uEnv0,u,lod).rgb);
  if(uW.y>0.001) r+=uW.y*dec(textureLod(uEnv1,u,lod).rgb);
  if(uW.z>0.001) r+=uW.z*dec(textureLod(uEnv2,u,lod).rgb);
  return r;
}
vec3 show(vec3 c){                                              // 明るい所をなだらかに丸めて、画面の色へ
  c*=dot(uW,uExpo); c=pow(1.0-exp(-c*1.25),vec3(0.4545));
  float l=dot(c,vec3(0.3,0.59,0.11)); return clamp(mix(vec3(l),c,1.08),0.0,1.0);
}`;

const VERT = /* glsl */`
attribute float aMat; attribute vec2 aUv; attribute vec4 aCol;
#ifdef LM
attribute vec2 aLm; varying vec2 vLm;
#else
attribute vec3 aL0, aL1, aL2; varying vec3 vL;
#endif
attribute vec3 aNrm; attribute float aTwo;
uniform vec3 uLo, uHi, uW; uniform vec4 uMatA[MATS]; uniform vec4 uMatB[MATS];
varying vec3 vP, vN, vC; varying vec3 vUv; varying vec4 vA; varying float vGlow, vTwo;
void main(){
  int m=int(aMat+0.5); vA=uMatA[m]; vec4 b=uMatB[m]; vGlow=dot(uW,b.xyz)*vA.w;
  bool art=vA.x<0.0; vUv=vec3(art?vec2(aUv.x*(32767.0/16384.0),1.0-aUv.y*(32767.0/16384.0)):aUv*vec2(32767.0/1024.0,-32767.0/1024.0),vA.x);
  vC=aCol.rgb; vTwo=aTwo;
#ifdef LM
  vLm=aLm;
#else
  vL=(aL0*aL0*uW.x+aL1*aL1*uW.y+aL2*aL2*uW.z)*6.0;
#endif
  vec4 w=modelMatrix*vec4(mix(uLo,uHi,position),1.0); vP=w.xyz; vN=mat3(modelMatrix)*aNrm;
  gl_Position=projectionMatrix*viewMatrix*w;
}`;

const FRAG = /* glsl */`
precision highp sampler2DArray;
${COMMON}
uniform sampler2DArray uTiles; uniform sampler2D uAtlas;
#ifdef LM
uniform sampler2D uLm0, uLm1, uLm2; varying vec2 vLm;
#else
varying vec3 vL;
#endif
uniform vec4 uBall[${BALLS}]; uniform float uShade; uniform vec3 uHaze;
varying vec3 vP, vN, vC; varying vec3 vUv; varying vec4 vA; varying float vGlow, vTwo;
void main(){
  vec3 V=normalize(uEye-vP), N=normalize(vN);
  if(vTwo>0.5&&!gl_FrontFacing) N=-N;
  vec3 tex=vUv.z<-0.5?texture2D(uAtlas,vUv.xy).rgb:texture(uTiles,vec3(vUv.xy,floor(vUv.z+0.5))).rgb;
  vec3 a=lin(tex)*lin(vC), L;
#ifdef LM
  L=vec3(0.0);
  if(uW.x>0.001) L+=uW.x*dec(texture2D(uLm0,vLm).rgb);
  if(uW.y>0.001) L+=uW.y*dec(texture2D(uLm1,vLm).rgb);
  if(uW.z>0.001) L+=uW.z*dec(texture2D(uLm2,vLm).rgb);
#else
  L=vL;
#endif
  L+=uW.x*vec3(0.075,0.078,0.092)+uW.y*vec3(0.045,0.034,0.040)+uW.z*vec3(0.018,0.018,0.034);
  // 人物が落とすやわらかい影: 体を玉の並びとみなした遮り
  if(uShade>0.0){
    float o=1.0;
    for(int i=0;i<${BALLS};i++){ vec3 d=uBall[i].xyz-vP; float q=dot(d,d), r=uBall[i].w; o*=1.0-clamp(max(dot(N,d)/sqrt(q)*0.8+0.2,0.0)*r*r/max(q,r*r),0.0,0.86); }
    L*=mix(1.0,mix(0.30,1.0,o),uShade);
  }
  float rough=vA.y, metal=step(1.0,vA.z), spec=vA.z-metal, nv=clamp(dot(N,V),0.0,1.0);
  float occ=clamp(dot(L,vec3(0.4))/(0.10*dot(uW,vec3(3.0,2.0,1.0))),0.12,1.0);
  vec3 R=env(reflect(-V,N),rough*6.5);
  float f=0.04+(max(1.0-rough,0.05)-0.04)*pow(1.0-nv,5.0);
  float tl=dot(tex,vec3(0.33));
  vec3 c=metal>0.5?a*(R*1.15+L*0.35):a*L+R*f*spec*1.7*occ*smoothstep(0.25,0.95,tl);
  c+=a*vGlow;
  float dist=length(uEye-vP); c=mix(c,uHaze,clamp((dist-9.0)*0.016,0.0,0.62)*step(vP.z,-3.2)+clamp((dist-9.0)*0.016,0.0,0.62)*step(vP.x,-4.6)*step(-3.2,vP.z));
  gl_FragColor=vec4(show(c),1.0);
}`;

const GLASS = /* glsl */`
${COMMON}
varying vec3 vP, vN, vC;
void main(){ vec3 V=normalize(uEye-vP), N=normalize(vN); if(!gl_FrontFacing) N=-N; float f=0.03+0.6*pow(1.0-abs(dot(N,V)),4.0); gl_FragColor=vec4(show(env(reflect(-V,N),1.0)*0.8+0.02),clamp(f,0.03,0.6)); }`;

const SKY = /* glsl */`
${COMMON}
varying vec3 vD; uniform float uTime, uOut, uCloud; uniform vec3 uStudio;
float h(vec2 p){ return fract(sin(dot(p,vec2(127.1,311.7)))*43758.5453); }
float n2(vec2 p){ vec2 i=floor(p),f=fract(p); f=f*f*(3.0-2.0*f); return mix(mix(h(i),h(i+vec2(1,0)),f.x),mix(h(i+vec2(0,1)),h(i+vec2(1,1)),f.x),f.y); }
float fb(vec2 p){ float s=0.0,a=0.5; for(int i=0;i<5;i++){ s+=a*n2(p); p=p*2.03+7.1; a*=0.5; } return s; }
void main(){
  vec3 d=normalize(vD); float y=clamp(d.y,-0.1,1.0), k=pow(clamp(y,0.0,1.0),0.55);
  vec3 c=uW.x*mix(vec3(0.86,0.92,0.97),vec3(0.36,0.62,0.93),k)+uW.y*mix(mix(vec3(1.0,0.74,0.52),vec3(0.93,0.55,0.60),smoothstep(0.0,0.3,k)),vec3(0.42,0.40,0.66),smoothstep(0.25,0.95,k))+uW.z*mix(vec3(0.20,0.22,0.42),vec3(0.045,0.06,0.17),k);
  vec2 q=d.xz/max(d.y+0.18,0.06); float cl=smoothstep(0.52-0.30*uCloud,0.86-0.20*uCloud,fb(q*0.75+vec2(uTime*0.006,0.0)))*smoothstep(0.0,0.14,d.y);
  vec3 cc=uW.x*mix(vec3(1.0),vec3(0.80,0.84,0.89),uCloud)+uW.y*vec3(1.0,0.72,0.66)+uW.z*vec3(0.22,0.24,0.40); c=mix(c,cc,cl*0.85); c=mix(c,cc*0.86,uCloud*0.45);
  vec2 g=vec2(atan(d.x,d.z)*70.0,d.y*90.0); float st=step(0.988,h(floor(g)))*smoothstep(0.45,0.05,length(fract(g)-0.5))*(0.6+0.4*sin(uTime*2.0+h(floor(g))*40.0)); c+=uW.z*st*(1.0-cl)*(1.0-uCloud)*0.9;
  vec3 mo=normalize(vec3(-0.17,0.36,-1.0)); float md=distance(d,mo); c+=uW.z*(1.0-uCloud*0.9)*(smoothstep(0.058,0.053,md)*vec3(0.98,0.93,0.78)+0.22*exp(-md*7.0)*vec3(0.7,0.72,1.0));
  float v=smoothstep(-0.9,0.9,d.y); vec3 s=uStudio*mix(0.80,1.10,v);
  gl_FragColor=vec4(mix(c,s,uOut),1.0);
}`;

const smooth = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
/** 時刻(0..24)から、昼・夕方・夜の混ぜ具合 */
export function timeWeights(light, hour) {
  if (light === 'day') return [1, 0, 0]; if (light === 'evening') return [0, 1, 0]; if (light === 'night') return [0, 0, 1];
  const n = 1 - smooth(5.4, 6.6, hour) + smooth(18.4, 19.4, hour), e = smooth(15.4, 16.8, hour) * (1 - smooth(18.4, 19.4, hour)), dawn = 0.55 * smooth(5.2, 6.0, hour) * (1 - smooth(6.2, 7.6, hour));
  const w = [Math.max(0, 1 - n - e), e + dawn, n], s = w[0] + w[1] + w[2]; return w.map((v) => v / s);
}

export class Room {
  /** data: {json, bin, tiles:[], atlas, lm:{}, env:{}}(中身は base64)。low: 軽い表示(画像を半分に、舞う粒を少なく)。小物は焼いた影が床に残るので省かない */
  constructor(data, { low = false } = {}) {
    this.data = data; this.low = low; this.group = new THREE.Group(); this.group.name = 'room'; this.dyn = []; this.sets = {}; this.want = { light: 'auto', weather: 'auto' }; this.w = null; this.t = 0; this.enabled = true;
    this.u = {
      uW: { value: new THREE.Vector3(1, 0, 0) }, uEye: { value: new THREE.Vector3() }, uExpo: { value: new THREE.Vector3(1.95, 2.05, 1.58) }, uRange: { value: 6 },
      uTiles: { value: null }, uAtlas: { value: null }, uLm0: { value: null }, uLm1: { value: null }, uLm2: { value: null }, uEnv0: { value: null }, uEnv1: { value: null }, uEnv2: { value: null },
      uLo: { value: new THREE.Vector3() }, uHi: { value: new THREE.Vector3() }, uBall: { value: Array.from({ length: BALLS }, () => new THREE.Vector4(0, -50, 0, 0.01)) }, uShade: { value: 1 },
      uTime: { value: 0 }, uOut: { value: 0 }, uCloud: { value: 0 }, uStudio: { value: new THREE.Color() }, uHaze: { value: new THREE.Vector3() }, uMatA: { value: [] }, uMatB: { value: [] },
    };
  }

  async load(maxAniso = 4) {
    const D = this.data, J = (this.json = typeof D.json === 'string' ? JSON.parse(new TextDecoder().decode(bytes(D.json))) : D.json), U = this.u;
    const raw = new Uint8Array(await new Response(new Blob([bytes(D.bin)]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer());
    const n = J.verts, S = J.stride, col = (k) => raw.subarray(k * n, (k + 1) * n);
    const weave = (T, first, items) => { const size = T.BYTES_PER_ELEMENT, out = new T(n * items), b = new Uint8Array(out.buffer); for (let i = 0; i < items * size; i++) { const c = col(first + i); for (let v = 0, o = i; v < n; v++, o += items * size) b[o] = c[v]; } return out; };
    const at = (arr, k, norm) => new THREE.BufferAttribute(arr, k, norm);
    const pos = at(weave(Uint16Array, 0, 3), 3, true), mat = at(weave(Uint16Array, 6, 1), 1, false), nrm = at(weave(Int8Array, 8, 3), 3, true), two = at(weave(Int8Array, 11, 1), 1, false), uv = at(weave(Int16Array, 12, 2), 2, true), c4 = at(weave(Uint8Array, 16, 4), 4, true);
    const lm = at(weave(Uint16Array, 20, 2), 2, true), L = [0, 1, 2].map((i) => at(weave(Uint8Array, 20 + i * 3, 3), 3, true));
    const ix = new Uint32Array(J.indices), ib = raw.subarray(n * S), m = J.indices; let acc = 0;
    for (let i = 0; i < m; i++) { acc += (ib[i] | (ib[i + m] << 8) | (ib[i + 2 * m] << 16) | (ib[i + 3 * m] << 24)); ix[i] = acc; }
    const index = at(ix, 1, false);
    U.uLo.value.fromArray(J.lo); U.uHi.value.fromArray(J.hi); U.uRange.value = J.range;
    U.uMatA.value = J.mats.map((q) => new THREE.Vector4(q.layer, q.rough, (q.metal ? 1 : 0) + Math.min(q.spec, 0.999), q.glow)); U.uMatB.value = J.mats.map((q) => { const g = J.glow[q.name], k = { lantern: 0.30, glow: 0.42 }[q.name] ?? 1; return new THREE.Vector4((g?.day ?? 0) * k, (g?.evening ?? 0) * k, (g?.night ?? 0) * k, 0); });
    // ---- 画像
    const tex = (img, o = {}) => { const t = new THREE.Texture(img); Object.assign(t, { flipY: false, colorSpace: THREE.NoColorSpace, generateMipmaps: true, minFilter: THREE.LinearMipmapLinearFilter, magFilter: THREE.LinearFilter, anisotropy: 1, ...o }); t.needsUpdate = true; return t; };
    const half = async (b, k = 0.5) => { const p = await picture(b); return this.low ? createImageBitmap(p, { resizeWidth: p.width * k, resizeHeight: p.height * k, resizeQuality: 'high' }) : p; };
    const jobs = [half(D.atlas).then((p) => (U.uAtlas.value = tex(p, { anisotropy: maxAniso })))];
    TIMES.forEach((t, i) => { jobs.push(half(D.lm[t]).then((p) => (U['uLm' + i].value = tex(p)))); jobs.push(picture(D.env[t]).then((p) => (U['uEnv' + i].value = tex(p, { wrapS: THREE.RepeatWrapping })))); });
    const T = this.low ? 256 : 512, layers = J.layers, arr = new Uint8Array(T * T * 4 * layers), cv = new OffscreenCanvas(T, T), g = cv.getContext('2d', { willReadFrequently: true });
    jobs.push(Promise.all(D.tiles.map(picture)).then((ps) => { let k = 0; for (const p of ps) for (let y = 0; y < p.height; y += 512, k++) { g.drawImage(p, 0, y, 512, 512, 0, 0, T, T); arr.set(g.getImageData(0, 0, T, T).data, k * T * T * 4); }
      const t = new THREE.DataArrayTexture(arr, T, T, layers); Object.assign(t, { wrapS: THREE.RepeatWrapping, wrapT: THREE.RepeatWrapping, generateMipmaps: true, minFilter: THREE.LinearMipmapLinearFilter, magFilter: THREE.LinearFilter, anisotropy: maxAniso, colorSpace: THREE.NoColorSpace }); t.needsUpdate = true; U.uTiles.value = t; }));
    await Promise.all(jobs);
    // ---- 材質とメッシュ
    const def = { MATS: J.mats.length }, mk = (o) => new THREE.ShaderMaterial({ uniforms: U, vertexShader: VERT, fragmentShader: FRAG, defines: def, side: THREE.FrontSide, ...o });
    // 薄い物は両面、壁や天井は表だけ(裏から見ると透ける)。両面かどうかは頂点が持つので、まとめて両面で描き、片面の物は裏を捨てる
    const cut = FRAG.replace('void main(){', 'void main(){ if(vTwo<0.5&&!gl_FrontFacing) discard;');
    this.mats = { lm: mk({ defines: { ...def, LM: 1 }, fragmentShader: cut, side: THREE.DoubleSide }), vl: mk({ fragmentShader: cut, side: THREE.DoubleSide }), glass: mk({ fragmentShader: GLASS, side: THREE.DoubleSide, transparent: true, depthWrite: false }) };
    for (const d of J.draws) {
      const geo = new THREE.BufferGeometry(); geo.setIndex(index); geo.setDrawRange(d.start, d.count);
      const A = { position: pos, aMat: mat, aNrm: nrm, aTwo: two, aUv: uv, aCol: c4 }; if (d.set === 'lm') A.aLm = lm; else { A.aL0 = L[0]; A.aL1 = L[1]; A.aL2 = L[2]; } for (const k in A) geo.setAttribute(k, A[k]);
      const o = new THREE.Mesh(geo, this.mats[d.set]); o.frustumCulled = false; o.renderOrder = d.set === 'glass' ? 20 : -5; o.matrixAutoUpdate = false; (this.sets[d.group] ??= []).push(o); o.userData = d;
      if (d.dyn >= 0) { const v = J.dyn[d.dyn]; this.dyn.push({ o, v, p: new THREE.Vector3(...v.pivot), a: new THREE.Vector3(...v.axis).normalize(), ph: v.pivot[0] * 3.1 + v.pivot[2] * 1.7 }); }
      this.group.add(o);
    }
    this.sky = new THREE.Mesh(new THREE.SphereGeometry(60, 32, 20), new THREE.ShaderMaterial({ uniforms: U, side: THREE.BackSide, depthWrite: false, vertexShader: 'varying vec3 vD; void main(){ vD=position; gl_Position=projectionMatrix*viewMatrix*vec4(position+cameraPosition,1.0); }', fragmentShader: SKY })); this.sky.frustumCulled = false; this.sky.renderOrder = -20; this.group.add(this.sky);
    this._air(); this.data = null; return this;
  }

  /** 庭に舞う花びら、雨、雪。部屋の中には光の粒 */
  _air() {
    const N = this.low ? 260 : 620, g = new THREE.InstancedBufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(new Float32Array([-1, -1, 0, 1, -1, 0, 1, 1, 0, -1, 1, 0]), 3)); g.setIndex([0, 1, 2, 0, 2, 3]);
    const s = new Float32Array(N * 4); for (let i = 0; i < s.length; i++) s[i] = Math.random(); g.setAttribute('aS', new THREE.InstancedBufferAttribute(s, 4)); g.instanceCount = N;
    this.air = new THREE.Mesh(g, new THREE.ShaderMaterial({ uniforms: Object.assign({ uKind: { value: 0 } }, this.u), transparent: true, depthWrite: false, side: THREE.DoubleSide, vertexShader: /* glsl */`
attribute vec4 aS; uniform float uTime, uKind; varying vec2 vQ; varying float vF, vK;
void main(){ vQ=position.xy; vec3 p; float t=uTime, sz=0.02; vK=aS.w<0.10?3.0:uKind; vF=1.0;
  bool side=aS.z<0.36; vec3 lo=side?vec3(-7.0,-0.4,-1.6):vec3(-4.0,-0.4,-7.0), hi=side?vec3(-3.35,3.4,2.6):vec3(4.0,3.6,-2.85);
  if(vK>2.5){ lo=vec3(-2.9,0.3,-2.3); hi=vec3(1.2,2.4,2.0); p=mix(lo,hi,fract(vec3(aS.x+sin(t*0.05+aS.y*6.0)*0.03,aS.y+t*0.006,aS.z*3.7+cos(t*0.04+aS.x*9.0)*0.03))); sz=0.0035+0.003*aS.x; vF=0.5+0.5*sin(t*0.7+aS.x*40.0); }
  else { float v=vK<0.5?0.10+0.07*aS.w:vK<1.5?2.6+aS.w:0.24+0.12*aS.w; p=mix(lo,hi,vec3(aS.x,fract(aS.y-t*v/(hi.y-lo.y)*1.0),fract(aS.z*7.3))); if(vK<0.5){ p.x+=0.28*sin(t*0.6+aS.w*30.0); p.z+=0.2*cos(t*0.5+aS.x*20.0); sz=0.016+0.012*aS.x; } else if(vK>1.5){ p.x+=0.12*sin(t*0.8+aS.w*30.0); sz=0.009+0.010*aS.x; } if(vK<0.5&&aS.w>0.30) sz=0.0; }
  vec4 m=viewMatrix*vec4(p,1.0); vec2 q=position.xy;
  if(vK<0.5){ float a=t*(1.0+aS.w)+aS.x*30.0; q=vec2(q.x*cos(a)-q.y*sin(a)*0.6,q.x*sin(a)+q.y*cos(a)*0.6)*vec2(1.0,0.35+0.65*abs(sin(t*1.3+aS.y*20.0))); }
  if(vK>0.5&&vK<1.5) m.xy+=q*vec2(0.0022,0.085); else m.xy+=q*sz;
  gl_Position=projectionMatrix*m; }`, fragmentShader: /* glsl */`
uniform vec3 uW; varying vec2 vQ; varying float vF, vK;
void main(){ float r=length(vQ), a; vec3 c; float b=dot(uW,vec3(1.0,0.82,0.5));
  if(vK<0.5){ if(r>1.0||(vQ.y>0.62&&abs(vQ.x)<0.18*(vQ.y-0.55)*3.0)) discard; c=mix(vec3(0.98,0.80,0.86),vec3(0.95,0.62,0.72),vQ.y*0.5+0.5)*b; a=0.95; }
  else if(vK<1.5){ c=vec3(0.86,0.91,0.98)*b; a=0.34*(1.0-abs(vQ.x)); }
  else if(vK<2.5){ c=vec3(1.0)*b; a=smoothstep(1.0,0.35,r)*0.92; }
  else { c=vec3(1.0,0.93,0.80); a=smoothstep(1.0,0.0,r)*0.42*vF*(uW.x+0.8*uW.y+0.25*uW.z); }
  gl_FragColor=vec4(c,a); }` }));
    this.air.frustumCulled = false; this.air.renderOrder = 15; this.group.add(this.air);
  }

  /** light: auto/day/evening/night, weather: auto/clear/rain/snow */
  set(want) { Object.assign(this.want, want); }

  /** 人物の体の玉(影のもと)。[[x,y,z,半径], ...] */
  bodies(list) { const B = this.u.uBall.value; for (let i = 0; i < BALLS; i++) if (list[i]) B[i].copy(list[i]); else B[i].set(0, -50, 0, 0.01); }

  update(dt, camera) {
    if (!this.sky) return;
    const U = this.u, d = new Date(), hour = d.getHours() + d.getMinutes() / 60, to = timeWeights(this.want.light, hour); this.t += dt; U.uTime.value = this.t;
    if (!this.w) this.w = to.slice(); else for (let i = 0; i < 3; i++) this.w[i] += (to[i] - this.w[i]) * Math.min(1, dt * 1.1);
    const s = this.w[0] + this.w[1] + this.w[2], [a, b, c] = this.w.map((v) => v / s); U.uW.value.set(a < 0.002 ? 0 : a, b < 0.002 ? 0 : b, c < 0.002 ? 0 : c); this.tone = [a, b, c];
    const auto = d.getDate() % 5 === 0 ? (d.getMonth() === 0 ? 'snow' : 'rain') : 'clear', wx = this.want.weather === 'auto' ? auto : this.want.weather;
    U.uCloud.value += ((wx === 'clear' ? 0.08 : 0.95) - U.uCloud.value) * Math.min(1, dt * 1.2); this.air.material.uniforms.uKind.value = wx === 'rain' ? 1 : wx === 'snow' ? 2 : 0;
    const p = camera.position; U.uEye.value.copy(p);
    const hz = [[0.62, 0.74, 0.86], [0.70, 0.40, 0.34], [0.020, 0.026, 0.070]]; U.uHaze.value.set(...[0, 1, 2].map((k) => hz[0][k] * a + hz[1][k] * b + hz[2][k] * c));
    U.uStudio.value.setRGB(0.93 * a + 0.86 * b + 0.13 * c, 0.90 * a + 0.66 * b + 0.13 * c, 0.88 * a + 0.60 * b + 0.24 * c);
    // 壁の外へ回ったら、その壁に付いた物をまとめて隠す。床の下からは部屋を全部隠して人物だけを見せる
    const under = p.y < 0.02, h = { wall_s: p.z > 1.85, wall_n: p.z < -2.66, wall_w: p.x < -3.06, wall_e: p.x > 3.06, ceil: p.y > 2.5, far: p.y > 3.2 || p.x > 3.6 || p.x < -5 || p.z > 6 || p.z < -3.2 }, out = p.y > 3.2 || p.x > 3.6 || p.z > 6 || p.z < -3.2;
    U.uOut.value += ((out ? 1 : 0) - U.uOut.value) * Math.min(1, dt * 6);
    for (const k in this.sets) { const v = !(under || h[k]); for (const o of this.sets[k]) o.visible = v; }
    this.sky.visible = this.air.visible = !under; this.group.visible = this.enabled;
    const M = new THREE.Matrix4(), q = new THREE.Quaternion(), t1 = new THREE.Matrix4();
    for (const y of this.dyn) {
      let an = 0; const v = y.v, R = Math.PI / 180;
      if (v.kind === 'sway') { const f = v.amount > 10 ? 4.6 : 1.1; an = v.amount * R * (v.amount > 10 ? Math.sin(this.t * f) : 0.6 * Math.sin(this.t * f + y.ph) + 0.4 * Math.sin(this.t * 0.63 + y.ph * 2)); }
      else if (v.kind === 'spin') an = v.amount * this.t * Math.PI * 2;
      else { const sec = d.getSeconds() + d.getMilliseconds() / 1000, min = d.getMinutes() + sec / 60; an = -Math.PI * 2 * (v.kind === 'hand_s' ? sec / 60 : v.kind === 'hand_m' ? min / 60 : (hour % 12) / 12); }
      const ax = v.kind === 'sway' ? (y.sw ??= new THREE.Vector3(v.amount > 10 ? 1 : 0.35, 0, v.amount > 10 ? 0 : 1).normalize()) : y.a;
      M.makeTranslation(y.p).multiply(t1.makeRotationFromQuaternion(q.setFromAxisAngle(ax, an))).multiply(t1.makeTranslation(-y.p.x, -y.p.y, -y.p.z)); y.o.matrix.copy(M); y.o.matrixWorldNeedsUpdate = true;
    }
  }

  dispose() { this.group.traverse((o) => { o.geometry?.dispose(); o.material?.dispose(); }); for (const k in this.u) this.u[k].value?.isTexture && this.u[k].value.dispose(); }
}
