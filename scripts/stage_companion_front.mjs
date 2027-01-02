// Local preview only (the shipped page itself comes from scripts/build_companion_front.mjs;
// this adds the pinned v0.6.1 files and merges the voice pack). Run from this checkout before starting either client.
// Generate the matching Japanese voice pack once with scripts/render_companion_voice.py.
// An optional second argument locates that pack when staging from a worktree.
// node scripts/stage_companion_front.mjs D:/Dev/107_AoiRig2D/artifacts/v0.6.1
// Web (PowerShell):
//   $env:VITE_COMPANION_FRONT='1'
//   $env:AOITALK_API_ORIGIN='http://127.0.0.1:3000'
//   pnpm --dir apps/web run dev --host 127.0.0.1 --port 41869 --strictPort
//   http://127.0.0.1:41869/at/chat#/chat//companion
// Android (PowerShell):
//   apps/mobile/gradlew.bat -p apps/mobile -PcompanionFront=true :app:assembleDebug
// Open 正面 from the companion room. Select a Hime conversation with an enabled
// Vellium binding to receive live input. Preview levels never modify the binding.
import { createHash } from 'node:crypto';
import { readFileSync, mkdirSync, writeFileSync, realpathSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { bundle } from './build_companion_front.mjs';

const root = realpathSync(fileURLToPath(new URL('../', import.meta.url)));
const source = process.argv[2];
if (!source) throw Error('node scripts/stage_companion_front.mjs <107 artifacts/v0.6.1>');
const files = new Map();
for (const [name, sha] of Object.entries({
  'plates.js':'b6dfb25542cdcf5babde85a69c0060c2a8532099406ceb88b350b16f3a42ee14',
  'voice.js':'94d44289071188d4b190984ac67e762b5567458cf0d5e455f0cb3c3dd77f633d',
  'rig.js':'c1d8c770e4a1f88ffc2d0e545d7feee079f1b72a073f42f938c4495804cd0b5d',
})) {
  const data = readFileSync(join(source,name));
  if (createHash('sha256').update(data).digest('hex') !== sha) throw Error('v0.6.1 と不一致 ' + name);
  files.set(name,data);
}
// The fixed 107 bundle owns both gesture and repeat lines. Match by caption so
// an update cannot silently play a neighbouring clip or a different reply.
const spoken = new Set([...files.get('rig.js').toString('utf8')
  .matchAll(/`([^`\n]{1,35}[。！？])`/gu)].map(match=>match[1]));
// Caption lines from home.js are recorded as well; voice matches subtitle.
const home = readFileSync(join(root,'resources/companion-front/home.js'),'utf8');
for (const match of home.match(/const LINES = \{[\s\S]*?\n\};/)[0]
    .matchAll(/'([^'\n]{1,35}[。！？])'/gu)) spoken.add(match[1]);
for (const match of home.match(/const REFUSAL = \[([^\]]*)\];/)[1]
    .matchAll(/'([^'\n]{1,35}[。！？])'/gu)) spoken.add(match[1]);
const talk = readFileSync(join(root,'apps/web/src/features/companion/lines.ts'),'utf8');
for (const match of talk.matchAll(/'([^'\n]{1,40}[。！？])'/gu)) spoken.add(match[1]);
const packPath = process.argv[3] || join(root,'artifacts/companion-front/v0.6.1-ja-full.json');
const pack = JSON.parse(readFileSync(packPath,'utf8'));
if (spoken.size !== 83 || Object.keys(pack).length !== spoken.size) throw Error('正面の音声数が一致しません ' + spoken.size + '/' + Object.keys(pack).length);
for (const line of spoken) {
  const wav = Buffer.from(pack[line] ?? '', 'base64');
  if (wav.length <= 44 || wav.length > 2_000_000 || wav.toString('ascii',0,4) !== 'RIFF' ||
      wav.toString('ascii',8,12) !== 'WAVE' || wav.readUInt32LE(4)+8 !== wav.length) {
    throw Error('未収録または不正な音声 ' + line);
  }
}
files.set('voice.js',Buffer.concat([files.get('voice.js'),
  Buffer.from('\nwindow.frontVoice = '+JSON.stringify(pack)+';\n')]));
for (const [name,text] of bundle()) files.set(name,text);
let dir = root;
for (const part of ['temp','companion-front','front']) {
  dir = join(dir,part);
  mkdirSync(dir,{recursive:true});
  if (realpathSync(dir) !== dir) throw Error(dir);
}
for (const [name,data] of files) writeFileSync(join(dir,name),data);
