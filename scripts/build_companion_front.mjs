// 正面モデル（resources/companion-front）を Web とモバイルの配布物へまとめる。
//   node scripts/build_companion_front.mjs           書き出し
//   node scripts/build_companion_front.mjs --check   配布物が正本と一致するかだけを見る
// ページの CSP と Android の WebView では fetch できないため、モデルも home.js に埋め込む。
// 配信側の許可一覧（web_catalog.rs / CompanionFront.kt）を増やさずに済むよう、ファイル名は変えない。
// voice.js と旧モデル v0.6.1 の rig.js / plates.js には触らない。
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const source = join(root,'resources/companion-front');
const targets = ['apps/web/public/front','apps/mobile/app/src/main/assets/front'];
const read = name => readFileSync(join(source,name),'utf8').replace(/\r\n/g,'\n');

export function touchSeeds() {
  const data = JSON.parse(read('lines.json'));
  const out = {};
  for (const scene of data.scenes) {
    if (!scene.key.startsWith('touch.')) continue;
    out[scene.key] = (scene.seeds ?? []).map(item => typeof item === 'string'
      ? {text:item, face:scene.face, motion:scene.motion}
      : {text:item.text, face:item.face ?? scene.face, motion:item.motion ?? scene.motion});
  }
  return JSON.stringify(out);
}

export function lipsScript() {
  const text = read('lips.js');
  const names = [...text.matchAll(/^export (?:const|class|(?:async )?function|let) (\w+)/gm)].map(match => match[1]);
  const body = text.replace(/^export /gm, '');
  if (/^\s*import /m.test(body)) throw Error('lips.js に未対応の import があります');
  return `const AoiLips=(()=>{\n${body}\nreturn {${names.join(',')}};\n})();\n`;
}

export function bundle() {
  // 依存順。モジュールごとに関数スコープへ入れる。
  let engine = 'const __m={};\n';
  for (const name of ['physics','gl','eyeart','rig','mouth','effects','acting','director','hime']) {
    const text = read(name === 'hime' ? 'hime.js' : 'hime-l/' + name + '.js');
    const names = [...text.matchAll(/^export (?:const|class|(?:async )?function|let) (\w+)/gm)].map(match=>match[1]);
    const body = text.replace(/^import \{([^}]+)\} from "\.\/(\w+)\.js";$/gm,(_,items,from)=>`const {${items}}=__m.${from};`)
      .replace(/^export /gm,'');
    if (/^\s*import /m.test(body)) throw Error(name + '.js に未対応の import があります');
    engine += `__m.${name}=(()=>{\n${body}\nreturn {${names.join(',')}};\n})();\n`;
  }
  const webp = name => `"data:image/webp;base64,${readFileSync(join(source,'hime-l/'+name+'.webp')).toString('base64')}"`;
  const model = JSON.stringify(JSON.parse(read('hime-l/model.json')));
  const smile = JSON.stringify(JSON.parse(read('hime-l/smile.json')));
  const home = '// scripts/build_companion_front.mjs の生成物。直接編集しない。\n' +
    `window.companionSeeds=${touchSeeds()};\n` +
    `window.himeModel={model:${model},smile:${smile},atlas:${webp('atlas')},smileArt:${webp('smile')},sparkle:${webp('sparkle')}};\n` +
    `const AoiHime=(()=>{\n${engine}return __m.hime;\n})();\n${lipsScript()}${read('home.js')}`;
  // home.js は 30 分キャッシュされる。更新直後に古い版と新しい index.html が混ざらないようにする。
  const version = createHash('sha256').update(home).digest('hex').slice(0,12);
  const index = read('index.html').replace('src="home.js"',`src="home.js?v=${version}"`);
  if (!index.includes(version)) throw Error('index.html に home.js の読み込みがありません');
  return new Map([['index.html',index],['home.js',home],['reaction.js',read('reaction.js')]]);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const check = process.argv.includes('--check'), stale = [];
  for (const target of targets) for (const [name,text] of bundle()) {
    const path = join(root,target,name);
    if (!check) writeFileSync(path,text);
    else if (readFileSync(path,'utf8') !== text) stale.push(target + '/' + name);
  }
  if (stale.length) {
    console.error('正面の配布物が正本と違います。node scripts/build_companion_front.mjs を実行してください。\n' + stale.join('\n'));
    process.exit(1);
  }
  console.log(check ? '正面の配布物は正本と一致しています。' : '正面の配布物を書き出しました。');
}
