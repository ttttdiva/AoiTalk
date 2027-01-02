// Official dictionary: Aratako/Irodori-TTS, pinned v5 release, MIT.
export const SCOPED_TAGS = [
  ["whisper", "ささやき"], ["emphasis", "強調"], ["soft", "柔らかく静かに"],
  ["fast", "速く"], ["slow", "ゆっくり"], ["stress", "強いアクセント"], ["forceful", "力強く"],
];
export const STARTERS = ["pause", "soft inhalation", "breathy sigh", "sharp gasp", "soft breathy giggle", "calm", "cheerful", "gentle", "serious", "playful", "flustered", "breathy"];
export const TIER_LABELS = {1: "非常に頻出", 2: "頻出", 3: "比較的少ない"};
// Search hints, not translations of every official phrase. Output always stays English.
export const SEARCH_HINTS = [
  ["穏やか|落ち着|平静|冷静", "calm"], ["優し|やさし|柔らか", "gentle"],
  ["明る|元気|陽気", "cheerful"], ["嬉し|喜び|歓喜", "happy"],
  ["悲し|寂し|哀し", "sad"], ["怒り|怒っ|苛立", "angry"], ["驚き|びっくり", "surprised"],
  ["照れ|恥ずかし", "shy"], ["困惑|慌て|狼狽", "flustered"], ["真剣|真面目", "serious"],
  ["からか|冗談", "teasing"], ["楽し|いたずら", "playful"], ["不安|心配", "anxious"],
  ["緊張|震え", "trembling"], ["疲れ|疲労", "weary"], ["眠|寝起き", "sleepy"],
  ["息|吸気|吸う", "inhale"], ["吐息|吐く", "exhale"], ["ため息|溜息", "sigh"],
  ["息をのむ|息を呑む", "gasp"], ["笑|くすくす", "giggle"], ["笑い", "chuckle"],
  ["泣|涙", "crying"], ["間|ポーズ|休止", "pause"], ["ささや|囁", "whisper"],
  ["ナレーション|朗読|語り", "narration"], ["静か|小声", "soft"],
];
let dictionaryPromise;
export function loadIrodoriTags() {
  if (!dictionaryPromise) dictionaryPromise = import("./tags.json").then(m => m.default || m);
  return dictionaryPromise;
}
const compare = (a, b) => a[1] - b[1] || a[0].length - b[0].length || a[0].localeCompare(b[0], "en");
export function englishQueries(input) {
  const raw = String(input || "").trim().toLowerCase();
  if (!raw) return [];
  const mapped = SEARCH_HINTS.filter(([aliases]) => aliases.split("|").some(a => raw.includes(a))).map(([, word]) => word);
  return [...new Set(/[\u3000-\u9fff]/u.test(raw) ? mapped : [raw, ...mapped])];
}
export function searchTags(rows, query, {tier = 0, limit = 100, offset = 0} = {}) {
  const queries = englishQueries(query);
  const hasQuery = Boolean(String(query || "").trim());
  const pool = rows.filter(([tag, n]) => (!tier || n === Number(tier)) && (!hasQuery || queries.some(q => tag.includes(q))));
  if (hasQuery) pool.sort((a,b) => Number(!queries.some(q=>a[0].startsWith(q))) - Number(!queries.some(q=>b[0].startsWith(q))) || compare(a,b));
  else pool.sort(compare);
  return {total: pool.length, items:pool.slice(offset,offset+limit)};
}
export function findContext(text, caret) {
  const before = text.slice(0,caret);
  const open = before.lastIndexOf("[");
  if (open > before.lastIndexOf("]")) {
    const inner = before.slice(open+1);
    if (!inner.includes("\n") && !inner.includes("<")) {
      const piece = inner.slice(inner.lastIndexOf(",")+1);
      const query = piece.trimStart();
      return {kind:"free",start:caret-query.length,query:query.toLowerCase()};
    }
  }
  const tag = before.match(/<(\/?)([a-z]*)$/i);
  return tag ? {kind:tag[1]?"close":"open",start:caret-tag[0].length,query:tag[2].toLowerCase()} : null;
}
export function suggestions(rows, ctx, limit=12) {
  if (!ctx) return [];
  if (ctx.kind!=="free") return SCOPED_TAGS.filter(([name])=>name.startsWith(ctx.query)).map(([name,meaning])=>({tag:name,meaning,tier:0}));
  if (!ctx.query) {const tiers=new Map(rows); return STARTERS.map(tag=>({tag,tier:tiers.get(tag)||0}));}
  const queries=englishQueries(ctx.query);
  const prefix=rows.filter(([t])=>queries.some(q=>t.startsWith(q))).sort(compare);
  const inside=prefix.length>=limit?[]:rows.filter(([t])=>!queries.some(q=>t.startsWith(q))&&queries.some(q=>t.includes(" "+q))).sort(compare);
  return prefix.concat(inside).slice(0,limit).map(([tag,tier])=>({tag,tier}));
}
export function acceptTag(text, caret, ctx, tag) {
  let rest=text.slice(caret), inserted, position;
  if(ctx.kind==="free"){
    // Replace the remainder of this description if the caret is inside an existing annotation.
    const delimiter=rest.match(/^([^\[\]\n,]*)([,\]])/);
    if(delimiter){rest=rest.slice(delimiter[1].length);inserted=tag;}
    else inserted=tag+"]";
    position=ctx.start+tag.length;
  }else if(ctx.kind==="close"){
    rest=rest.replace(/^[a-z]*>/i,"");
    inserted="</"+tag+">";position=ctx.start+inserted.length;
  }else{
    rest=rest.replace(/^[a-z]*>/i,"");
    const close="</"+tag+">";
    inserted="<"+tag+">"+(rest.includes(close)?"":close);position=ctx.start+tag.length+2;
  }
  return {text:text.slice(0,ctx.start)+inserted+rest,caret:position};
}
export function wrapTag(text,start,end,tag,free=false){
  const left=free?"[":"<"+tag+">",right=free?"]":"</"+tag+">";
  const inner=text.slice(start,end);
  return {text:text.slice(0,start)+left+inner+right+text.slice(end),caret:start+left.length+inner.length};
}
export function buildIrodoriTagGuide(rows, direction=""){
  const map=new Map(rows);
  const requested=SEARCH_HINTS.filter(([aliases,word])=>aliases.split("|").some(a=>String(direction).includes(a))||String(direction).toLowerCase().includes(word)).map(([,word])=>word);
  const related=requested.flatMap(q=>searchTags(rows,q,{limit:5}).items.map(([tag])=>tag));
  const shortlist=[...new Set([...STARTERS,...related,"brief pause","soft exhale","calm, measured narration".split(", ")[1],"gentle","shy","hesitant","teasing","serious","breathy chuckle","soft sigh"])].filter(x=>map.has(x));
  return "Irodori-TTS v5: expressive delivery needs short lowercase English annotations in [brackets], combine descriptions with commas; use a delivery tag at the start when expressive, event tags only at natural positions. Keep spoken Japanese separate. Scoped tags must be paired: "+SCOPED_TAGS.map(([t])=>"<"+t+">…</"+t+">").join(", ")+". Prefer official frequent phrases: "+shortlist.join("; ")+". Use scope tags within a single sentence/utterance, do not output tags as spoken words. Plain neutral narration may remain untagged.";
}
