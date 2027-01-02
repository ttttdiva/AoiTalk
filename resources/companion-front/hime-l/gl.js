// WebGL2 の最小レンダラ。1 アトラス + レイヤーごとの変形メッシュを描く。

const VS = `#version 300 es
layout(location=0) in vec2 aPos;
layout(location=1) in vec2 aUV;
layout(location=2) in vec2 aLocal;
uniform vec4 uView;   // xy: scale, zw: offset (clip 空間)
uniform vec4 uRoot;   // xy: 平行移動, z: 拡縮, w: 回転
uniform vec2 uPivot;
out vec2 vUV; out vec2 vLocal;
void main(){
  vec2 d = (aPos - uPivot) * uRoot.z;
  float c = cos(uRoot.w), s = sin(uRoot.w);
  vec2 p = vec2(c*d.x - s*d.y, s*d.x + c*d.y) + uPivot + uRoot.xy;
  gl_Position = vec4(p * uView.xy + uView.zw, 0., 1.);
  vUV = aUV; vLocal = aLocal;
}`;

const FS = `#version 300 es
precision highp float;
in vec2 vUV; in vec2 vLocal;
uniform sampler2D uTex;
uniform sampler2D uShape;    // 白目の形を読むアトラス
uniform float uAlpha;
uniform int uMode;          // 0: 通常  1: まぶたで切り抜き  2: 1 + 白目の形でも切り抜き  3: 横方向フェード
uniform vec2 uLidX;         // まぶた曲線の x 範囲
uniform float uUp[25];
uniform float uLo[25];
uniform vec4 uMask;         // 白目: local → uv
uniform vec4 uMaskBox;
uniform vec2 uFade;
uniform vec4 uTint;
out vec4 o;
float curve(float x, bool up){
  float t = clamp((x - uLidX.x) / (uLidX.y - uLidX.x), 0., 1.) * 24.;
  int i = int(min(floor(t), 23.));
  float f = t - float(i);
  return up ? mix(uUp[i], uUp[i+1], f) : mix(uLo[i], uLo[i+1], f);
}
void main(){
  vec4 c = texture(uTex, vUV, -.35);
  float a = uAlpha;
  if (uMode == 1 || uMode == 2) {
    float u = curve(vLocal.x, true), l = curve(vLocal.x, false);
    float w = max(fwidth(vLocal.y), .6);
    a *= smoothstep(-w, w, vLocal.y - u) * smoothstep(-w, w, l - vLocal.y);
    if (uMode == 2) {
      vec2 q = clamp(vLocal, uMaskBox.xy, uMaskBox.zw);
      a *= texture(uShape, q * uMask.xy + uMask.zw).a * step(distance(q, vLocal), .5);
    }
  } else if (uMode == 3) {
    float f = clamp((vLocal.x - uFade.x) / (uFade.y - uFade.x), 0., 1.);
    a *= f * f * (3. - 2. * f);
  }
  c.rgb = mix(c.rgb, uTint.rgb * c.a, uTint.a);
  o = c * a;
}`;

function shader(gl, type, src) {
  const s = gl.createShader(type);
  gl.shaderSource(s, src);
  gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
  return s;
}

export class Renderer {
  constructor(canvas) {
    const gl = canvas.getContext("webgl2", { alpha: true, premultipliedAlpha: true, antialias: true, preserveDrawingBuffer: false });
    if (!gl) throw new Error("WebGL2 が使えません");
    this.gl = gl;
    this.canvas = canvas;
    const p = gl.createProgram();
    gl.attachShader(p, shader(gl, gl.VERTEX_SHADER, VS));
    gl.attachShader(p, shader(gl, gl.FRAGMENT_SHADER, FS));
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
    this.prog = p;
    this.u = {};
    for (const n of ["uView", "uRoot", "uPivot", "uTex", "uShape", "uAlpha", "uMode", "uLidX", "uUp", "uLo", "uMask", "uMaskBox", "uFade", "uTint"])
      this.u[n] = gl.getUniformLocation(p, n);
    gl.useProgram(p);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.uniform1i(this.u.uTex, 0);
    gl.uniform1i(this.u.uShape, 1);
  }

  /** 白目の形 (切り抜き用) を読むテクスチャ */
  shape(t) {
    const gl = this.gl;
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.activeTexture(gl.TEXTURE0);
  }

  texture(source, mip = true) {
    const gl = this.gl, t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    this.upload(t, source, mip);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, mip ? gl.LINEAR_MIPMAP_LINEAR : gl.LINEAR);
    const ext = gl.getExtension("EXT_texture_filter_anisotropic");
    if (ext && mip) gl.texParameterf(gl.TEXTURE_2D, ext.TEXTURE_MAX_ANISOTROPY_EXT, 4);
    return t;
  }

  upload(t, source, mip) {
    const gl = this.gl;
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
    if (mip) gl.generateMipmap(gl.TEXTURE_2D);
  }

  mesh(m) {
    const gl = this.gl;
    m.vao = gl.createVertexArray();
    gl.bindVertexArray(m.vao);
    const buf = (data, loc, usage) => {
      const b = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, b);
      gl.bufferData(gl.ARRAY_BUFFER, data, usage);
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
      return b;
    };
    m.bPos = buf(m.pos, 0, gl.DYNAMIC_DRAW);
    buf(m.uv, 1, gl.STATIC_DRAW);
    m.bLocal = buf(m.local, 2, gl.DYNAMIC_DRAW);
    const e = gl.createBuffer();
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, e);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, m.idx, gl.STATIC_DRAW);
    gl.bindVertexArray(null);
  }

  begin(view, root, pivot) {
    const gl = this.gl;
    gl.viewport(0, 0, this.canvas.width, this.canvas.height);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.useProgram(this.prog);
    gl.uniform4fv(this.u.uView, view);
    gl.uniform2fv(this.u.uPivot, pivot);
    this.root = root;
  }

  draw(m, o) {
    const alpha = o.alpha ?? 1;
    if (alpha <= 0.002) return;
    const gl = this.gl, u = this.u;
    gl.bindVertexArray(m.vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, m.bPos);
    gl.bufferSubData(gl.ARRAY_BUFFER, 0, m.pos);
    if (o.localDirty) {
      gl.bindBuffer(gl.ARRAY_BUFFER, m.bLocal);
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, m.local);
    }
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, o.tex);
    gl.uniform1f(u.uAlpha, alpha);
    gl.uniform1i(u.uMode, o.mode ?? 0);
    if (o.world) gl.uniform4f(u.uRoot, 0, 0, 1, 0);
    else gl.uniform4fv(u.uRoot, this.root);
    if (o.lid) {
      gl.uniform2f(u.uLidX, o.lid.x0, o.lid.x1);
      gl.uniform1fv(u.uUp, o.lid.up);
      gl.uniform1fv(u.uLo, o.lid.lo);
    }
    if (o.mask) {
      gl.uniform4fv(u.uMask, o.mask.map);
      gl.uniform4fv(u.uMaskBox, o.mask.box);
    }
    if (o.fade) gl.uniform2f(u.uFade, o.fade[0], o.fade[1]);
    const t = o.tint;
    gl.uniform4f(u.uTint, t ? t[0] : 0, t ? t[1] : 0, t ? t[2] : 0, t ? t[3] : 0);
    gl.drawElements(gl.TRIANGLES, m.idx.length, gl.UNSIGNED_SHORT, 0);
  }
}
