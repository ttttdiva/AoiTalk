// キャラクターモードの 3D ページ（112 NormalMap3D、鳴花ヒメ）をまとめる。
//   node scripts/build_companion_front3d112.mjs                      ページだけを書き出す
//   node scripts/build_companion_front3d112.mjs --check              配布物が正本・取り込み記録と一致するかだけを見る
//   node scripts/build_companion_front3d112.mjs --import D:/Dev/112_Opus5.6_NormalMap3D   モデルを取り込み直す
// ページの正本は resources/companion-front3d112。engine.js（three と 112 の描画コード）と
// model.js（体）は取り込み物で、直接編集しない。112 自体は変更しない。
// 枠は sandbox の iframe / WebView で fetch できないため、モデルも script として読む。
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const target = join(root,'apps/web/public/front3d112'), record = join(root,'resources/companion-front3d112/source.json');
const read = path => readFileSync(join(root,'resources',path),'utf8').replace(/\r\n/g,'\n');
const sha = data => createHash('sha256').update(data).digest('hex');

/** 112 の web/main.js を three ごと一つの script に、体をもう一つの script にする。 */
async function importModel(source) {
  const web = join(source,'web');
  const git = (...args) => execFileSync('git',['-C',source,...args],{encoding:'utf8',windowsHide:true}).trim();
  if (git('status','--porcelain','--','web')) throw Error('112 の web に未コミットの変更があります');
  let esbuildPath;
  try { esbuildPath = createRequire(join(source,'package.json')).resolve('esbuild'); }
  catch { throw Error('112 側に esbuild がありません。112 で npm install してから取り込んでください'); }
  const esbuild = await import(pathToFileURL(esbuildPath).href);
  const built = await esbuild.build({
    entryPoints:[join(web,'main.js')], bundle:true, minify:true, format:'esm', target:'es2022',
    write:false, legalComments:'inline',
    plugins:[{name:'vendor', setup(b) {
      b.onResolve({filter:/^three$/}, () => ({path:join(web,'vendor/three.module.js')}));
      b.onResolve({filter:/^three\/addons\//}, a => ({path:join(web,'vendor/addons',a.path.slice('three/addons/'.length))}));
      // \u90e8\u5c4b\u306e\u4e2d\uff08WebView \u542b\u3080\uff09\u3067\u306f 4096 \u306e\u5f71\u3068 DPR 2.5 \u304c\u91cd\u304f\u3001\u30bf\u30a4\u30eb\u30e1\u30e2\u30ea\u4e0d\u8db3\u3067\u63cf\u304b\u308c\u306a\u3044\u7aef\u672b\u304c\u3042\u308b\u3002
      b.onLoad({filter:/main\.js$/}, a => {
        let contents = readFileSync(a.path,'utf8');
        for (const [from,to] of [['? 2048 : 4096','? 1024 : 1024'],['), 2.5)','), 1.5)'],['antialias: true','antialias: false'],['stencil: true','stencil: false'],[", powerPreference: 'high-performance'",'']]) {
          if (!contents.includes(from)) throw Error('112 \u306e\u63cf\u753b\u8a2d\u5b9a\u304c\u5909\u308f\u308a\u307e\u3057\u305f: ' + from);
          contents = contents.replace(from,to);
        }
        return {contents, loader:'js'};
      });
    }}],
  });
  const license = readFileSync(join(web,'vendor/LICENSE'),'utf8').replace(/\r\n/g,'\n').trim();
  const files = {
    'engine.js':`/* scripts/build_companion_front3d112.mjs の取り込み物。直接編集しない。\n${license}\n*/\n${built.outputFiles[0].text}`,
    'model.js':`window.__MODEL__="${readFileSync(join(web,'model.glb')).toString('base64')}";\n`,
  };
  mkdirSync(target,{recursive:true});
  for (const [name,text] of Object.entries(files)) writeFileSync(join(target,name),text);
  writeFileSync(record,JSON.stringify({
    source:'112_Opus5.6_NormalMap3D（ノーマルマップ方式）', branch:git('branch','--show-current'),
    commit:git('rev-parse','HEAD'),
    sha256:Object.fromEntries(Object.entries(files).map(([name,text]) => [name,sha(text)])),
  },null,2) + '\n');
}

function pages() {
  const { sha256 } = JSON.parse(readFileSync(record,'utf8'));
  const home = '// scripts/build_companion_front3d112.mjs の生成物。直接編集しない。\n' +
    read('companion-front3d112/home.js');
  let index = read('companion-front3d112/index.html');
  // 30 分キャッシュされるので、内容のハッシュで版を分ける。
  const versioned = (name,hash) => name === 'engine.js'
    ? `<script type="module" src="${name}?v=${hash.slice(0,12)}"></script>`
    : `<script src="${name}?v=${hash.slice(0,12)}"></script>`;
  for (const [name,hash] of [...Object.entries(sha256),['home.js',sha(home)]]) {
    const plain = name === 'engine.js' ? `<script type="module" src="${name}"></script>` : `<script src="${name}"></script>`;
    if (index.split(plain).length !== 2) throw Error('112 ページの構成が変わりました: ' + plain);
    index = index.replace(plain,() => versioned(name,hash));
  }
  return { files:{'index.html':index,'home.js':home}, sha256 };
}

const args = process.argv.slice(2);
if (args[0] === '--import') {
  if (!args[1]) throw Error('--import <112_Opus5.6_NormalMap3D>');
  await importModel(resolve(args[1]));
}
const { files, sha256 } = pages();
if (args[0] === '--check') {
  const stale = Object.entries(files).filter(([name,text]) => readFileSync(join(target,name),'utf8') !== text).map(([name]) => name);
  stale.push(...Object.entries(sha256).filter(([name,hash]) => sha(readFileSync(join(target,name))) !== hash).map(([name]) => name));
  if (stale.length) {
    console.error('112 の 3D ページの配布物が正本と違います。node scripts/build_companion_front3d112.mjs を実行してください: ' + stale.join(', '));
    process.exit(1);
  }
  console.log('112 の 3D ページの配布物は正本と一致しています。');
} else {
  mkdirSync(target,{recursive:true});
  for (const [name,text] of Object.entries(files)) writeFileSync(join(target,name),text);
  console.log('112 の 3D ページの配布物を書き出しました。');
}
