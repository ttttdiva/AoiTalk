/// <reference lib="webworker" />
import { read, type Speech } from './words';

/** The C API of tinyasr (include/tinyasr.h) with the allocation helpers of its browser build. */
interface TinyAsr {
  memory: WebAssembly.Memory;
  tinyasr_alloc(size: number): number;
  tinyasr_dealloc(pointer: number, size: number): void;
  tinyasr_clock(): number;
  tinyasr_load(model: number, modelSize: number, vad: number, vadSize: number, error: number, errorSize: number): number;
  tinyasr_session_new(models: number, language: number, clock: number, beam: number, lowCpu: number,
    error: number, errorSize: number): number;
  tinyasr_session_push(session: number, pcm: number, length: number): number;
  tinyasr_session_finish(session: number): number;
  tinyasr_session_free(session: number): void;
}

export type Request =
  | { type: 'init'; wasm: ArrayBuffer; vad: ArrayBuffer; model: ArrayBuffer }
  | { type: 'start' } | { type: 'cancel' } | { type: 'finish' }
  | { type: 'pcm'; samples: Float32Array };
export type Reply = { type: 'ready' } | { type: 'error' } | { type: 'partial' | 'final'; text: string };

const scope = self as unknown as DedicatedWorkerGlobalScope;
const reply = (message: Reply) => scope.postMessage(message);
// Greedy: the wider search of the default is noticeably slower on one thread.
const BEAM = 1;
let lib: TinyAsr;
let models = 0;
let session = 0;

const memory = () => new Uint8Array(lib.memory.buffer);

function text(pointer: number) {
  const bytes = memory();
  return new TextDecoder().decode(bytes.slice(pointer, bytes.indexOf(0, pointer)));
}

function withBytes<T>(bytes: Uint8Array, use: (pointer: number) => T): T {
  const pointer = lib.tinyasr_alloc(bytes.length);
  memory().set(bytes, pointer);
  try { return use(pointer); } finally { lib.tinyasr_dealloc(pointer, bytes.length); }
}

function create(make: (error: number, size: number) => number) {
  return withBytes(new Uint8Array(512), error => {
    const pointer = make(error, 512);
    if (!pointer) throw new Error(text(error));
    return pointer;
  });
}

async function unpack(bytes: ArrayBuffer) {
  return new Uint8Array(await new Response(new Blob([bytes]).stream()
    .pipeThrough(new DecompressionStream('gzip'))).arrayBuffer());
}

async function init(data: Extract<Request, { type: 'init' }>) {
  const { instance } = await WebAssembly.instantiate(data.wasm, { env: { now: () => performance.now() / 1000 } });
  lib = instance.exports as unknown as TinyAsr;
  const [model, vad] = await Promise.all([unpack(data.model), unpack(data.vad)]);
  models = withBytes(model, m => withBytes(vad, v =>
    create((error, size) => lib.tinyasr_load(m, model.length, v, vad.length, error, size))));
}

function close() {
  if (session) lib.tinyasr_session_free(session);
  session = 0;
}

function start() {
  close();
  session = withBytes(new TextEncoder().encode('ja\0'), language => create((error, size) =>
    lib.tinyasr_session_new(models, language, lib.tinyasr_clock(), BEAM, 0, error, size)));
}

function finish() {
  if (!session) return;
  const said = read(JSON.parse(text(lib.tinyasr_session_finish(session))) as Speech[]);
  close();
  reply({ type: 'final', text: said?.ended ? said.text : '' });
}

function push(samples: Float32Array) {
  // Audio still on its way when a pause ended the sentence belongs to nobody.
  if (!session) return;
  const said = withBytes(new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength), pcm =>
    read(JSON.parse(text(lib.tinyasr_session_push(session, pcm, samples.length))) as Speech[]));
  if (!said) return;
  if (said.ended) close();
  reply({ type: said.ended ? 'final' : 'partial', text: said.text });
}

scope.onmessage = async ({ data }: MessageEvent<Request>) => {
  try {
    if (data.type === 'init') {
      await init(data);
      reply({ type: 'ready' });
    } else if (data.type === 'start') start();
    else if (data.type === 'pcm') push(data.samples);
    else if (data.type === 'finish') finish();
    else close();
  } catch {
    close();
    reply({ type: 'error' });
  }
};
