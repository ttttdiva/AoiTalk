// Build-time projection of the shared TypeScript wave renderer for Android GLES 2.
// Node's transformer handles the typed constructor fields. Nothing is downloaded
// and only the three checked-in modules below are loaded.
import { readFile, mkdir, writeFile } from 'node:fs/promises';
import { stripTypeScriptTypes } from 'node:module';
import { dirname, resolve } from 'node:path';

const destination = process.argv[2];
if (!destination || process.argv.length !== 3) throw new Error('Usage: node export-chat-wave.mjs OUTPUT.json');
const root = new URL('../../../resources/chat-background/', import.meta.url);
const dataUrl = code => 'data:text/javascript;base64,' + Buffer.from(code).toString('base64');
async function compile(name) {
  return stripTypeScriptTypes(await readFile(new URL(name, root), 'utf8'), { mode: 'transform' });
}

const glyphUrl = dataUrl(await compile('glyph-atlas.ts'));
const withAtlas = code => code.replace(/from\s+["']\.\/glyph-atlas["']/, 'from ' + JSON.stringify(glyphUrl));
const waveUrl = dataUrl(withAtlas(await compile('wave-core.ts')));
const renderer = withAtlas(await compile('renderer.ts'))
  .replace(/from\s+["']\.\/wave-core["']/, 'from ' + JSON.stringify(waveUrl));
const source = await import(dataUrl(renderer +
  '\nexport { MOTION_FREQUENCIES, FLOW_DRIFT_SLOTS, FLOW_DRIFT_CELLS_PER_SECOND, FLOW_LATTICE_PERIOD };'));
const waves = await import(waveUrl);
const { CHAT_WAVE_GLYPH_ATLAS: atlas } = await import(glyphUrl);
if (source.MOTION_FREQUENCIES.length !== 8 || waves.MAX_RIPPLES !== 8 ||
    !source.CHAT_WAVE_FRAGMENT_SHADER.includes('u_rippleContours')) {
  throw new Error('The Android wave uniform layout has changed.');
}

// Use the original seeded contours. A tap takes one stable seed from this
// deterministic bank, so no TS runtime or contour generator is needed in the app.
const samples = 128;
const contours = Buffer.alloc(samples * waves.RIPPLE_CONTOUR_SAMPLES);
for (let i = 0; i < samples; ++i) {
  const row = waves.generateRippleContour((i + 0.5) / samples);
  if (row.length !== waves.RIPPLE_CONTOUR_SAMPLES) throw new Error('Unexpected ripple texture size.');
  contours.set(row, i * row.length);
}
const model = {
  version: 1,
  vertex: source.CHAT_WAVE_VERTEX_SHADER,
  fragment: source.CHAT_WAVE_FRAGMENT_SHADER,
  width: atlas.width,
  height: atlas.height,
  atlas: Buffer.from(atlas.data).toString('base64'),
  frequencies: source.MOTION_FREQUENCIES,
  driftSlots: source.FLOW_DRIFT_SLOTS,
  driftRates: source.FLOW_DRIFT_CELLS_PER_SECOND,
  period: source.FLOW_LATTICE_PERIOD,
  timeScale: waves.CHAT_WAVE_BACKGROUND_TIME_SCALE,
  seed: waves.DEFAULT_WAVE_SEED,
  count: waves.MAX_RIPPLES,
  lifetime: waves.RIPPLE_LIFETIME_SECONDS,
  contourWidth: waves.RIPPLE_CONTOUR_SAMPLES,
  contours: contours.toString('base64'),
};
const target = resolve(destination);
await mkdir(dirname(target), { recursive: true });
await writeFile(target, JSON.stringify(model) + '\n');
