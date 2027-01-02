// Platform bindings only. Model validation, motion, deformation and all shaders belong to 87.
import { RigRuntime, filterPlaybackSettings } from "./index.js";

globalThis.atob = value => {
    const bytes = new Uint8Array(rigDecode(value).buffer);
    let result = "";
    for (let i = 0; i < bytes.length; i += 8192)
        result += String.fromCharCode(...bytes.subarray(i, i + 8192));
    return result;
};

const gl = {
    VERTEX_SHADER: 0x8b31, FRAGMENT_SHADER: 0x8b30, LINK_STATUS: 0x8b82, COMPILE_STATUS: 0x8b81,
    STENCIL_BITS: 0x0d57, MAX_TEXTURE_IMAGE_UNITS: 0x8872, MAX_VERTEX_ATTRIBS: 0x8869,
    MAX_TEXTURE_SIZE: 0x0d33, STENCIL_TEST: 0x0b90, STENCIL_BUFFER_BIT: 0x0400,
    COLOR_BUFFER_BIT: 0x4000, TEXTURE_2D: 0x0de1, TEXTURE0: 0x84c0,
    TEXTURE_MIN_FILTER: 0x2801, TEXTURE_MAG_FILTER: 0x2800, TEXTURE_WRAP_S: 0x2802,
    TEXTURE_WRAP_T: 0x2803, LINEAR: 0x2601, LINEAR_MIPMAP_LINEAR: 0x2703, CLAMP_TO_EDGE: 0x812f,
    UNPACK_PREMULTIPLY_ALPHA_WEBGL: 0x9241, RGBA: 0x1908, UNSIGNED_BYTE: 0x1401,
    UNSIGNED_INT: 0x1405, FLOAT: 0x1406, ARRAY_BUFFER: 0x8892, ELEMENT_ARRAY_BUFFER: 0x8893,
    DYNAMIC_DRAW: 0x88e8, STATIC_DRAW: 0x88e4, BLEND: 0x0be2, ONE: 1,
    ONE_MINUS_SRC_ALPHA: 0x0303, ALWAYS: 0x0207, EQUAL: 0x0202, KEEP: 0x1e00, REPLACE: 0x1e01,
    LINES: 1, TRIANGLES: 4,
    // Android decodes these images into premultiplied RGBA bitmaps.
    pixelStorei(p, v) {
        if (p !== this.UNPACK_PREMULTIPLY_ALPHA_WEBGL || !v) throw Error("Unexpected pixel store");
    },
    getParameter: p => p === 0x9241 ? true : rigGL("getParameter", p),
    texImage2D: (t, lod, internal, format, kind, id) => rigGL("upload", t, lod, id),
    uniform4fv: (loc, v) => rigGL("uniform4fv", loc, ...v),
    bufferData: (t, v, u) => rigGL("bufferData", t, new Int8Array(v.buffer, v.byteOffset, v.byteLength), u),
    bufferSubData: (t, o, v) => rigGL("bufferSubData", t, o, new Int8Array(v.buffer, v.byteOffset, v.byteLength))
};

for (const name of [
    "createShader", "compileShader", "shaderSource", "getShaderParameter", "getShaderInfoLog",
    "createProgram", "linkProgram", "attachShader", "detachShader", "getProgramParameter",
    "getProgramInfoLog", "getUniformLocation", "getAttribLocation", "deleteProgram", "deleteShader",
    "createBuffer", "createVertexArray", "createTexture", "bindBuffer", "bindVertexArray",
    "bindTexture", "deleteBuffer", "deleteTexture", "deleteVertexArray", "activeTexture",
    "enableVertexAttribArray", "vertexAttribPointer", "generateMipmap", "texParameteri",
    "viewport", "clearColor", "clearStencil", "clear", "colorMask", "stencilMask", "stencilFunc",
    "stencilOp", "enable", "disable", "blendFunc", "useProgram", "uniform1f", "uniform1i",
    "drawElements"
]) gl[name] = (...args) => rigGL(name, ...args);

const canvas = { width: 1, height: 1 };
const { manifest, model, settings, playback } = JSON.parse(rigInput());
model.images = model.atlases.map((_, i) => i + 1);
const runtime = RigRuntime.fromData(canvas, model, {
    gl, manifest, settings, profile: { ...manifest.profile, id: "conversation-v1" }, pixelRatio: 1,
    playbackSettings: playback ?? undefined
});
const caps = runtime.capabilities;
globalThis.rigCaps = JSON.stringify(caps);
let previous = null;
globalThis.rigStep = () => {
    const f = JSON.parse(rigFrame());
    if (previous === null || previous.view !== f.view) {
        if (caps.views.includes(f.view)) runtime.setView(f.view);
        else if (caps.views.includes("full")) runtime.setView("full");
    }
    if (f.settings && previous?.settings !== f.settings && caps.playbackSettings.length)
        runtime.setPlaybackSettings(filterPlaybackSettings(JSON.parse(f.settings), caps));
    if (previous?.state !== f.state) runtime.setConversation(f.state);
    runtime.setExpression(caps.expressions.includes(f.expression) ? f.expression : null);
    if (f.audio) {
        const vowel = caps.mouthVowels.includes(f.audio.vowel) ? f.audio.vowel : null;
        runtime.setMouth({ open: f.audio.open, form: f.audio.form, speaking: true, vowel });
    } else if (previous?.audio) runtime.setMouth({ open: 0, form: 0, speaking: false });
    runtime.resize(f.width, f.height, 1);
    runtime.resume();
    runtime.step(f.paused ? 0 : f.dt);
    if (f.paused) runtime.pause();
    previous = f;
};
globalThis.rigDispose = () => runtime.dispose();
