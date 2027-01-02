// キャラクターモードの 3D ページ（108 AoiMotion の hime-l、鳴花ヒメ・衣装L）をまとめる。
//   node scripts/build_companion_front3d.mjs                      ページだけを書き出す
//   node scripts/build_companion_front3d.mjs --check              配布物が正本・取り込み記録と一致するかだけを見る
//   node scripts/build_companion_front3d.mjs --import D:/Dev/108_AoiMotion [v001]   モデルを取り込み直す
// ページの正本は resources/companion-front（共用の home.js / index.html）と resources/companion-front3d。
// engine.js（three と 108 の動作コード）と model.js（体・絵）は取り込み物で、直接編集しない。
// 枠は sandbox の iframe / WebView で fetch できないため、モデルも script として読む。
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { lipsScript, touchSeeds } from './build_companion_front.mjs';

const root = fileURLToPath(new URL('../', import.meta.url));
const target = join(root,'apps/web/public/front3d'), record = join(root,'resources/companion-front3d/source.json');
const read = path => readFileSync(join(root,'resources',path),'utf8').replace(/\r\n/g,'\n');
const sha = data => createHash('sha256').update(data).digest('hex');
function swap(text, from, to) {
  if (text.split(from).length !== 2) throw Error('正面ページの構成が変わりました: ' + from);
  return text.replace(from,() => to);
}

/** three と 108 の動作コードを一つの script に、体と絵をもう一つの script にする。 */
async function importModel(source, version) {
  const app = join(source,'apps/web'), dir = join(app,'hime-l'), art = join(source,'artifacts/hime-l');
  const git = (...args) => execFileSync('git',['-C',source,...args],{encoding:'utf8',windowsHide:true}).trim();
  if (git('status','--porcelain','--','apps/web/hime-l')) throw Error('108 の apps/web/hime-l に未コミットの変更があります');
  const { build } = await import(pathToFileURL(createRequire(join(app,'package.json')).resolve('vite')).href);
  const from = name => JSON.stringify(join(dir,name).replaceAll('\\','/'));
  const entry = `export { ACTIVITIES, Hime } from ${from('hime.js')};
export { Effects } from ${from('effects.js')};
export { MOTIONS } from ${from('acting.js')};
export { PX } from ${from('body.js')};
export { FACE_Y } from ${from('materials.js')};
export { WebGLRenderer, Scene, PerspectiveCamera, Raycaster, Vector2, Vector3, Mesh, PlaneGeometry, MeshBasicMaterial, CanvasTexture } from 'three';`;
  async function bundle(input, format, external, plugins = []) {
    const [{output}] = await build({configFile:false, logLevel:'error', root:app, plugins,
      build:{write:false, target:'es2022', lib:{entry:input, formats:[format], name:format === 'iife' ? 'AoiHime3D' : 'Hime'}, rollupOptions:{external}}});
    return output[0].code;
  }
  // 台帳の版と同じ動作コードであることを、その版の hime.mjs と照合してから取り込む。
  // 元ファイルの場所を示す行は、実行した場所で変わるので除く。
  const plain = code => code.replace(/^\/\/#?(?:region)? ?\S+\.js$/gm,'');
  if (plain(await bundle(join(dir,'hime.js'),'es',[/^three$/])) !== plain(readFileSync(join(art,version,'hime.mjs'),'utf8')))
    throw Error(version + ' の hime.mjs と 108 の現在のコードが違います');
  const virtual = join(dir,'__aoitalk_entry.js');
  const engine = await bundle(virtual,'iife',[],[{name:'aoitalk-entry', enforce:'pre',
    resolveId:id => resolve(id) === resolve(virtual) ? virtual : undefined,
    load:id => resolve(id) === resolve(virtual) ? entry : undefined}]);
  // 体と絵は、版の index.html に入っているものをそのまま使う。声は入れない（正面の収録音声を使う）。
  const page = readFileSync(join(art,version,'index.html'),'utf8');
  const start = page.indexOf('window.__HIME__=') + 'window.__HIME__='.length;
  const { glb, atlas, smile, sparkle, sleeve, room, rig, art: shapes } = JSON.parse(page.slice(start,page.indexOf('</script>',start)));
  const model = `window.himeModel=${JSON.stringify({glb:glb.slice(glb.indexOf(',')+1),atlas,smile,sparkle,sleeve,room,rig,art:shapes})};\n`;
  const license = readFileSync(join(art,version,'LICENSES.txt'),'utf8').replace(/\r\n/g,'\n').trim();
  const files = {
    'engine.js':`/* scripts/build_companion_front3d.mjs の取り込み物。直接編集しない。\n${license}\n*/\n${plain(engine)}`,
    'model.js':model,
  };
  mkdirSync(target,{recursive:true});
  for (const [name,text] of Object.entries(files)) writeFileSync(join(target,name),text);
  writeFileSync(record,JSON.stringify({
    source:'108_AoiMotion hime-l（B版: Opus 5.6単独版、衣装L）', version, commit:git('rev-parse','HEAD'),
    three:JSON.parse(readFileSync(join(app,'node_modules/three/package.json'),'utf8')).version,
    sha256:Object.fromEntries(Object.entries(files).map(([name,text]) => [name,sha(text)])),
  },null,2) + '\n');
}

/** 正面と共用の home.js と画面に、3D の層を差し込む。 */
function pages() {
  const { sha256 } = JSON.parse(readFileSync(record,'utf8'));
  // 読み込みを軽くする層が差し替えている 108 の処理。名前が変わったら気付けるようにする。
  const engine = readFileSync(join(target,'engine.js'),'utf8');
  for (const name of ['materials(){','setDepth(','settle(']) if (!engine.includes(name)) throw Error('108 の動作コードが変わりました: ' + name);
  const home = '// scripts/build_companion_front3d.mjs の生成物。直接編集しない。\n' +
    `window.companionSeeds=${touchSeeds()};\n` +
    `const AoiHime=(()=>{\n${read('companion-front3d/hime.js')}})();\n` +
    lipsScript() +
    swap(read('companion-front/home.js'),"'正面の読み込みに","'3Dモデルの読み込みに");
  let index = swap(read('companion-front/index.html'),'鳴花ヒメ・正面','鳴花ヒメ・3D');
  index = swap(index,'aria-label="鳴花ヒメに触れる"','aria-label="鳴花ヒメに触れる。背景をドラッグすると回る"');
  index = swap(index,'aria-pressed="false">顔</button></div>','aria-pressed="false">顔</button><button data-view="room" aria-pressed="false">部屋</button></div>\n<select id="life" aria-label="過ごし方"></select>');
  index = swap(index,'justify-content:center;gap:8px;padding:8px }','justify-content:center;flex-wrap:wrap;gap:6px;padding:8px 4px }');
  index = swap(index,'button { font:inherit;','footer { font-size:14px }\nfooter button { padding-inline:8px }\nselect { width:100px;text-overflow:ellipsis }\nbutton,select { font:inherit;');
  index = swap(index,'  button { background:','  button,select { background:');
  index = swap(index,'button:focus-visible {',':is(button,select):focus-visible {');
  // 幅の狭い端末でも 1 段に収め、字幕と重ねない。
  index = swap(index,'</style>','@media (max-width:359px) { footer button,select { font-size:13px;padding-inline:4px;min-width:36px } select { width:84px } }\n</style>');
  // 30 分キャッシュされるので、内容のハッシュで版を分ける。声と感情の読み替えは正面と同じファイル。
  const versioned = (name,hash) => `<script src="${name}?v=${hash.slice(0,12)}"></script>`;
  index = swap(index,'<script src="reaction.js"></script><script src="home.js"></script><script src="voice.js"></script>',
    '<script src="../front/reaction.js"></script>' + versioned('engine.js',sha256['engine.js']) + versioned('model.js',sha256['model.js']) +
    versioned('home.js',sha(home)) + '<script src="../front/voice.js"></script>');
  return { files:{'index.html':index,'home.js':home}, sha256 };
}

const args = process.argv.slice(2);
if (args[0] === '--import') {
  if (!args[1]) throw Error('--import <108_AoiMotion> [版]');
  await importModel(resolve(args[1]),args[2] ?? 'v001');
}
const { files, sha256 } = pages();
if (args[0] === '--check') {
  const stale = Object.entries(files).filter(([name,text]) => readFileSync(join(target,name),'utf8') !== text).map(([name]) => name);
  stale.push(...Object.entries(sha256).filter(([name,hash]) => sha(readFileSync(join(target,name))) !== hash).map(([name]) => name));
  if (stale.length) {
    console.error('3D ページの配布物が正本と違います。node scripts/build_companion_front3d.mjs を実行してください: ' + stale.join(', '));
    process.exit(1);
  }
  console.log('3D ページの配布物は正本と一致しています。');
} else {
  for (const [name,text] of Object.entries(files)) writeFileSync(join(target,name),text);
  console.log('3D ページの配布物を書き出しました。');
}
