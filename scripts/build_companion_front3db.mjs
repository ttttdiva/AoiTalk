// キャラクターモードの 3D ページ（112 の2体目モデル、琴葉葵、リグなし）をまとめる。
//   node scripts/build_companion_front3db.mjs                      ページだけを書き出す
//   node scripts/build_companion_front3db.mjs --check              配布物が正本・取り込み記録と一致するかだけを見る
//   node scripts/build_companion_front3db.mjs --import D:/Dev/112-model-b   モデルを取り込み直す
// ページの正本は resources/companion-front3db。engine.js（three と描画コード）と
// model.js（体）は取り込み物で、直接編集しない。112 側は変更しない。
// 枠は sandbox の iframe / WebView で fetch できないため、モデルも script として読む。
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const target = join(root,'apps/web/public/front3db'), record = join(root,'resources/companion-front3db/source.json');
const read = path => readFileSync(join(root,'resources',path),'utf8').replace(/\r\n/g,'\n');
const sha = data => createHash('sha256').update(data).digest('hex');

/** models/b の web/main.js を three ごと一つの script に、体をもう一つの script にする。 */
async function importModel(source) {
  const model = join(source,'models','b'), web = join(model,'web');
  const git = (...args) => execFileSync('git',['-C',source,...args],{encoding:'utf8',windowsHide:true}).trim();
  if (git('status','--porcelain','--','models/b')) throw Error('112 側 models/b に未コミットの変更があります');
  let esbuildPath;
  try { esbuildPath = createRequire(join(model,'package.json')).resolve('esbuild'); }
  catch { throw Error('112 側 models/b に esbuild がありません。models/b で npm install してから取り込んでください'); }
  const esbuild = await import(pathToFileURL(esbuildPath).href);
  const modules = join(model,'node_modules');
  const built = await esbuild.build({
    entryPoints:[join(web,'main.js')], bundle:true, minify:true, format:'esm', target:'es2022',
    write:false, legalComments:'inline',
    plugins:[{name:'vendor', setup(b) {
      b.onResolve({filter:/^three$/}, () => ({path:join(modules,'three/build/three.module.js')}));
      b.onResolve({filter:/^three\/addons\//}, a => ({path:join(modules,'three/examples/jsm',a.path.slice('three/addons/'.length))}));
      // 部屋の中（WebView 含む）では 4096 の影と DPR 2 が重く、タイルメモリ不足で
      // 描かれない端末がある。112 の取り込みと同じ軽量化を入れる。
      b.onLoad({filter:/main\.js$/}, a => {
        let contents = readFileSync(a.path,'utf8');
        for (const [from,to] of [['antialias: true','antialias: false'],['stencil: true','stencil: false'],
            ['preserveDrawingBuffer: true','preserveDrawingBuffer: false'],['const SM = 4096;','const SM = 1024;'],
            ['Math.min(devicePixelRatio, 2)','Math.min(devicePixelRatio, 1.5)']]) {
          if (!contents.includes(from)) throw Error('モデルの描画設定が変わりました: ' + from);
          contents = contents.replace(from,to);
        }
        return {contents, loader:'js'};
      });
    }}],
  });
  const license = readFileSync(join(modules,'three/LICENSE'),'utf8').replace(/\r\n/g,'\n').trim();
  const files = {
    'engine.js':`/* scripts/build_companion_front3db.mjs の取り込み物。直接編集しない。\n${license}\n*/\n${built.outputFiles[0].text}`,
    'model.js':`window.__MODEL_B64="${readFileSync(join(model,'dist/model.glb')).toString('base64')}";\n`,
  };
  mkdirSync(target,{recursive:true});
  for (const [name,text] of Object.entries(files)) writeFileSync(join(target,name),text);
  writeFileSync(record,JSON.stringify({
    source:'112_Opus5.6_NormalMap3D models/b（2体目、リグなし）', branch:git('branch','--show-current'),
    commit:git('rev-parse','HEAD'),
    sha256:Object.fromEntries(Object.entries(files).map(([name,text]) => [name,sha(text)])),
  },null,2) + '\n');
}

function pages() {
  const { sha256 } = JSON.parse(readFileSync(record,'utf8'));
  const home = '// scripts/build_companion_front3db.mjs の生成物。直接編集しない。\n' +
    read('companion-front3db/home.js');
  let index = read('companion-front3db/index.html');
  // 30 分キャッシュされるので、内容のハッシュで版を分ける。
  const versioned = (name,hash) => name === 'engine.js'
    ? `<script type="module" src="${name}?v=${hash.slice(0,12)}"></script>`
    : `<script src="${name}?v=${hash.slice(0,12)}"></script>`;
  for (const [name,hash] of [...Object.entries(sha256),['home.js',sha(home)]]) {
    const plain = name === 'engine.js' ? `<script type="module" src="${name}"></script>` : `<script src="${name}"></script>`;
    if (index.split(plain).length !== 2) throw Error('ページの構成が変わりました: ' + plain);
    index = index.replace(plain,() => versioned(name,hash));
  }
  return { files:{'index.html':index,'home.js':home}, sha256 };
}

const args = process.argv.slice(2);
if (args[0] === '--import') {
  if (!args[1]) throw Error('--import <112 worktree>');
  await importModel(resolve(args[1]));
}
const { files, sha256 } = pages();
if (args[0] === '--check') {
  const stale = Object.entries(files).filter(([name,text]) => readFileSync(join(target,name),'utf8') !== text).map(([name]) => name);
  stale.push(...Object.entries(sha256).filter(([name,hash]) => sha(readFileSync(join(target,name))) !== hash).map(([name]) => name));
  if (stale.length) {
    console.error('3D ページ（2体目）の配布物が正本と違います。node scripts/build_companion_front3db.mjs を実行してください: ' + stale.join(', '));
    process.exit(1);
  }
  console.log('3D ページ（2体目）の配布物は正本と一致しています。');
} else {
  mkdirSync(target,{recursive:true});
  for (const [name,text] of Object.entries(files)) writeFileSync(join(target,name),text);
  console.log('3D ページ（2体目）の配布物を書き出しました。');
}
