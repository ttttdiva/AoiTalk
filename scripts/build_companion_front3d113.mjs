// キャラクターモードの 3D ページ（113 ターンテーブル動画方式、character-01）をまとめる。
//   node scripts/build_companion_front3d113.mjs                      ページだけを書き出す
//   node scripts/build_companion_front3d113.mjs --check              配布物が正本・取り込み記録と一致するかだけを見る
//   node scripts/build_companion_front3d113.mjs --room D:/Dev/113_Opus5.6_TurntableVideo3D [D:/Dev/117_Opus5.6_3DStudio]   部屋と描画コードだけを作り直す
//   node scripts/build_companion_front3d113.mjs --import D:/Dev/113_Opus5.6_TurntableVideo3D   モデルを取り込み直す
// ページの正本は resources/companion-front3d113。engine.js（three と 113 の描画コード）と
// model.js / model2.js（体）は取り込み物で、直接編集しない。113 自体は変更しない。
// 枠は sandbox の iframe / WebView で fetch できないため、モデルも script として読む。
// 体は大きいので gzip してから base64 にし、1ファイルの上限に収まるよう2つに分ける。
// 画質・形は落とさない（gzip は可逆）。
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { basename, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { gzipSync, inflateSync } from 'node:zlib';

const root = fileURLToPath(new URL('../', import.meta.url));
const target = join(root,'apps/web/public/front3d113'), record = join(root,'resources/companion-front3d113/source.json');
const read = path => readFileSync(join(root,'resources',path),'utf8').replace(/\r\n/g,'\n');
const sha = data => createHash('sha256').update(data).digest('hex');

/** 部屋のデータ（117 の rooms/hime/pack）を、base64 の表にする。 */
function roomData(studio) {
  const dir = join(studio,'rooms/hime/pack'), b64 = name => readFileSync(join(dir,name)).toString('base64');
  const times = make => Object.fromEntries(['day','evening','night'].map(t => [t,make(t)]));
  return {
    json:JSON.parse(readFileSync(join(dir,'room.json'),'utf8')), bin:b64('room.bin.gz'), atlas:b64('atlas.webp'),
    tiles:readdirSync(dir).filter(n => /^tiles\d+\.webp$/.test(n)).sort().map(b64),
    lm:times(t => b64(`lm_${t}.webp`)), env:times(t => b64(`env_${t}.webp`)),
  };
}

/** 113 の main.js へ差し込む所。元の行が変わっていたら止まる。 */
const MAIN = [
  // 113 側の gzip 展開、目・口・まぶたの登録をそのまま使う。
  ["const b64 = document.getElementById('glb')?.textContent?.trim();",
   "const b64 = (window.__MODEL__ || '') + (window.__MODEL2__ || '');"],
  ['window.characterViewer = api.characterViewer;', 'window.hime = window.characterViewer = api.characterViewer;'],
  [`import { ui } from './ui.js';`, `import { ui } from './ui.js';
import { Live, tint } from 'room3d';
import { surfaceControls } from 'room-surface';
let live = null, surface = null;`],
  ['new THREE.PerspectiveCamera(FOV_FULL, 1, 0.5, 20)','new THREE.PerspectiveCamera(FOV_FULL, 1, 0.12, 80)'],
  ['toonPass(renderer, scene, camera, 4096)', `toonPass(renderer, scene, camera, 2048, {
    material: tint,
    lightCenter(c) { if (puppet) { c.x = puppet.root.x; c.z = puppet.root.z; } },
    updateShadow: () => !live?.rest(),
    shadowPhase: on => live?.shade(on),
  })`],
  // 113 の単独パネルとは独立して、埋め込みでも同じ入力と比較用の骨を用意する。
  [`const interactive = standalone && ['motionCanvas', 'chest', 'wardrobe', 'style', 'shoes', 'shape', 'tuning']
    .every(id => document.getElementById(id))`, `const interactive = !ARG.has('qa')`],
  ['blocked: () => handles?.on || !run.on', 'blocked: () => !surface?.enabled || handles?.on || live?.petting || !run.on'],
  ['if (standalone) panel = ui(stage, api.characterViewer, studyRoot);', `if (standalone) panel = ui(stage, api.characterViewer, null);
  if (interactive) stage.surface = surface = surfaceControls(stage, grab, studyRoot);`],
  ['stop(); panel?.dispose();', 'stop(); surface?.dispose(); panel?.dispose();'],
  ['if (panel?.studying)', 'if (surface?.studying) { surface.resume(); return; } if (panel?.studying)'],
  ['function stop() { panel?.pause();', 'function stop() { surface?.pause(); panel?.pause();'],
  ["qual.level = mode === 'auto' ? 'high' : mode;","qual.level = mode === 'auto' ? (live?.phone ? 'medium' : 'high') : mode;"],
  [`const VIEWS = { full: '全身',`,`const VIEWS = { room: '部屋', knee: '膝上', full: '全身',`],
  ["  if (kind === 'bust') return", "  if (kind === 'knee') return { top: B.top - 65, bottom: 2060, w: B.w + 40, up: 0.35 };\n  if (kind === 'bust') return"],
  ['grabbing: () => !!handles?.on,', 'grabbing: () => !!handles?.on || !!live?.petting,'],
  ['advance(real); render(); handles?.draw();','advance(real); render(); live?.afterRender?.(); handles?.draw();'],
  ['  controls.autoRotate = false;\n  if (fade > 0)','  live?.place(kind, to);\n  controls.autoRotate = false;\n  if (fade > 0)'],
  ['const t = Math.tan((camera.fov * Math.PI) / 360), use','const t = Math.tan((24 * Math.PI) / 360), use'],
  ['camera.aspect = w / h; camera.fov = 24;','camera.aspect = w / h; camera.fov = live?.fov ?? 24;'],
  ['a.theta * (1 - k)','a.theta + Math.atan2(Math.sin(b.theta - a.theta), Math.cos(b.theta - a.theta)) * k'],
  ['  api.begin();\n  start();','  api.begin();\n  if (!ARG.has(\'noroom\')) window.room3d = live = new Live(stage);\n  start();'],
];
// 入力設定は両キャンバスで共有。背景の色を選択用の部位コードと解釈しない。
const GRAB = [
  ['const paired=sharedKeys.held&&', 'const paired=(sharedKeys.held || window.qa.inner.stage.surface?.linked)&&'],
  ['if(active.reach&&e.altKey)', 'if(active.reach&&(e.altKey || window.qa.inner.stage.surface?.depthDrag))'],
  ['R.setRenderTarget(target);R.clear();', 'if(!study) window.room3d?.shade(true); R.setRenderTarget(target);R.clear();'],
  ['R.setRenderTarget(null);picking.value=false;', 'if(!study) window.room3d?.shade(false); R.setRenderTarget(null);picking.value=false;'],
];
// 113 の短押しは維持し、頭部操作と移動後に元の位置に戻ったドラッグは二重発火させない。
const API = [
  ['if (d && Math.hypot', 'if (d && !e.defaultPrevented && Math.hypot'],
  [`listen(window, 'pointermove', (e) => { if (pointer)`, `listen(window, 'pointermove', (e) => {
      if (d && Math.hypot(e.clientX-d.x, e.clientY-d.y) >= 8) d = null;
      if (pointer)`],
];
const VIEW = [
  [`const raw=atob($(id).textContent)`, `const raw=atob(__CHEST_TRACK__)`],
];
const MOTION = [
  ['P.q[P.idx.root].setFromAxisAngle(_a.set(0, 1, 0), p.yaw);','P.q[P.idx.root].setFromAxisAngle(_a.set(0, 1, 0), p.yaw + (this.heading ?? 0));'],
  ['    this.grab(p);\n    this.write(p); P.fk();','    this.seat?.(p);\n    this.grab(p);\n    this.write(p); P.fk();'],
  ['    this.limbs(p);\n    if (this.fade)','    this.limbs(p); this.lap?.();\n    if (this.fade)'],
];
const PHYSICS = [
  ['if (j.next.y < j.floor) {','if (g.kind === \'wing\' && this.ledge?.(j.next, j.deep ??= j.tip.z - Math.min(...js.map((o) => o[r].tip.z)))) touch = true;\n          if (j.next.y < j.floor) {'],
];
const patch = (text,list,name) => list.reduce((t,[from,to]) => {
  if (t.split(from).length !== 2) throw Error(`113 の ${name} が変わりました: ${from.slice(0,60)}`);
  return t.replace(from,() => to);
},text.replace(/\r\n/g,'\n'));

/** viewer（113 の描画コード）と部屋を、three ごと一つの script にする。modules: three と esbuild のある node_modules */
async function engine(viewer,modules,studio) {
  let esbuildPath;
  try { esbuildPath = createRequire(join(modules,'../package.json')).resolve('esbuild'); }
  catch { throw Error('113 側に esbuild がありません。113 で npm install してから取り込んでください'); }
  const esbuild = await import(pathToFileURL(esbuildPath).href);
  const soft = join(viewer,'../scripts/soft36');
  const track = readFileSync(join(soft,'chest.f16.zlib'));
  const raw = inflateSync(track);
  if (raw.length !== 850*21*15*7*4*2 || sha(raw) !== '60c1e9a79d005f49ac86a79ee1d18973c5837b3210318673043a31177f39c935')
    throw Error('113 の動作トラックが変わりました');
  const built = await esbuild.build({
    define:{__CHEST_TRACK__:JSON.stringify(track.toString('base64'))},
    alias:{'room-surface':join(root,'resources/companion-front3d113/surface.js'),
      'soft36':soft},
    entryPoints:[join(viewer,'src/main.js')], bundle:true, minify:true, format:'iife', target:'es2022',
    write:false, legalComments:'inline', nodePaths:[modules],
    plugins:[{name:'room', setup(b) {
      b.onResolve({filter:/^room3d$/}, () => ({path:join(root,'resources/companion-room3d/live.js')}));
      b.onResolve({filter:/^room-data$/}, () => ({path:'room-data',namespace:'room'}));
      b.onLoad({filter:/.*/,namespace:'room'}, () => ({contents:JSON.stringify(roomData(studio)),loader:'json'}));
      b.onLoad({filter:/src[\\/](main|motion|physics|api)\.js$/}, a => {
        const name = basename(a.path);
        return {contents:patch(readFileSync(a.path,'utf8'),{'main.js':MAIN,'motion.js':MOTION,'physics.js':PHYSICS,'api.js':API}[name],name), loader:'js'};
      });
      b.onLoad({filter:/soft36[\\/](grab|view)\.js$/}, a => {
        const name = basename(a.path);
        return {contents:patch(readFileSync(a.path,'utf8'),name === 'grab.js' ? GRAB : VIEW,name), loader:'js'};
      });
    }}],
  });
  return `/* scripts/build_companion_front3d113.mjs の取り込み物。直接編集しない。 */\n${built.outputFiles[0].text}`;
}
const gitIn = source => (...args) => execFileSync('git',['-C',source,...args],{encoding:'utf8',windowsHide:true}).trim();
const roomRecord = studio => ({ source:'117_Opus5.6_3DStudio/rooms/hime（部屋）', commit:gitIn(studio)('rev-parse','HEAD') });

/** 113 の描画コードと体を取り込む。 */
async function importModel(source,studio) {
  const git = gitIn(source);
  if (git('--no-optional-locks','status','--porcelain','--','viewer','scripts/soft36','artifacts/character-01/character-01.glb'))
    throw Error('113 の viewer / soft36 / character-01.glb に未コミットの変更があります');
  const glb = readFileSync(join(source,'artifacts/character-01/character-01.glb'));
  const packed = gzipSync(glb,{level:9}).toString('base64');
  const half = Math.ceil(packed.length / 2);
  const files = {
    'engine.js':await engine(join(source,'viewer'),join(source,'node_modules'),studio),
    'model.js':`window.__MODEL__="${packed.slice(0,half)}";\n`,
    'model2.js':`window.__MODEL2__="${packed.slice(half)}";\n`,
  };
  for (const [name,text] of Object.entries(files)) {
    if (Buffer.byteLength(text) > 32*1024*1024) throw Error(name + ' が Android の読み込み上限を超えました');
  }
  mkdirSync(target,{recursive:true});
  for (const [name,text] of Object.entries(files)) writeFileSync(join(target,name),text);
  writeFileSync(record,JSON.stringify({
    source:'113_Opus5.6_TurntableVideo3D（ターンテーブル動画方式）', branch:git('branch','--show-current'),
    commit:git('rev-parse','HEAD'), glbSha256:sha(glb), room:roomRecord(studio),
    sha256:Object.fromEntries(Object.entries(files).map(([name,text]) => [name,sha(text)])),
  },null,2) + '\n');
}

/** 体はそのままに、記録してある版の描画コードと今の部屋で engine.js だけを作り直す。 */
async function importRoom(source,studio) {
  mkdirSync(join(root,'temp'),{recursive:true});
  const old = JSON.parse(readFileSync(record,'utf8')), dir = mkdtempSync(join(root,'temp/front3d113-'));
  try {
    execFileSync('git',['-C',source,'archive','--format=tar','-o',join(dir,'viewer.tar'),old.commit,'viewer','scripts/soft36'],{windowsHide:true});
    execFileSync('tar',['-xf','viewer.tar'],{cwd:dir,windowsHide:true});
    const text = await engine(join(dir,'viewer'),join(source,'node_modules'),studio);
    writeFileSync(join(target,'engine.js'),text);
    writeFileSync(record,JSON.stringify({...old,room:roomRecord(studio),sha256:{...old.sha256,'engine.js':sha(text)}},null,2) + '\n');
  } finally { rmSync(dir,{recursive:true,force:true}); }
}

function pages() {
  const { sha256 } = JSON.parse(readFileSync(record,'utf8'));
  const home = '// scripts/build_companion_front3d113.mjs の生成物。直接編集しない。\n' +
    read('companion-front3d113/home.js');
  let index = read('companion-front3d113/index.html');
  // 30 分キャッシュされるので、内容のハッシュで版を分ける。
  for (const [name,hash] of [...Object.entries(sha256),['home.js',sha(home)]]) {
    const plain = `<script src="${name}"></script>`;
    if (index.split(plain).length !== 2) throw Error('113 ページの構成が変わりました: ' + plain);
    index = index.replace(plain,() => `<script src="${name}?v=${hash.slice(0,12)}"></script>`);
  }
  return { files:{'index.html':index,'home.js':home}, sha256 };
}

const args = process.argv.slice(2);
if (args[0] === '--import') {
  if (!args[1]) throw Error('--import <113_Opus5.6_TurntableVideo3D> [117_Opus5.6_3DStudio]');
  await importModel(resolve(args[1]),resolve(args[2] ?? join(args[1],'../117_Opus5.6_3DStudio')));
}
if (args[0] === '--room') {
  if (!args[1]) throw Error('--room <113_Opus5.6_TurntableVideo3D> [117_Opus5.6_3DStudio]');
  await importRoom(resolve(args[1]),resolve(args[2] ?? join(args[1],'../117_Opus5.6_3DStudio')));
}
const { files, sha256 } = pages();
if (args[0] === '--check') {
  const stale = Object.entries(files).filter(([name,text]) => readFileSync(join(target,name),'utf8') !== text).map(([name]) => name);
  stale.push(...Object.entries(sha256).filter(([name,hash]) => sha(readFileSync(join(target,name))) !== hash).map(([name]) => name));
  if (stale.length) {
    console.error('113 の 3D ページの配布物が正本と違います。node scripts/build_companion_front3d113.mjs を実行してください: ' + stale.join(', '));
    process.exit(1);
  }
  console.log('113 の 3D ページの配布物は正本と一致しています。');
} else {
  mkdirSync(target,{recursive:true});
  for (const [name,text] of Object.entries(files)) writeFileSync(join(target,name),text);
  console.log('113 の 3D ページの配布物を書き出しました。');
}
