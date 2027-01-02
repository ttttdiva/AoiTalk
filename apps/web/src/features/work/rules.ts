type Who = {id:string; handle:string; lead?:boolean; stopped?:boolean; state?:string};
type Targets = {to?:readonly string[]; reply_to?:string|null; makers?:readonly string[]};

export function speaker(handle:string,by?:string) {
  if (handle==='担当' && by!=='owner') return '担当を選んでいます';
  return handle==='本人' || (!handle && by==='owner') ? '自分' : handle;
}

export function mentions(text:string, handles:Iterable<string>): [string[],string[]] {
  const known = [...new Set(handles)].filter(Boolean).sort((a,b)=>b.length-a.length);
  const found = new Set<string>(), unknown = new Set<string>();
  const plain = text.replace(/^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1[`~]*[ \t]*$|(?![\s\S]))/gms,' ')
    .replace(/(`+)(?!`).*?(?<!`)\1(?!`)/gs,' ').replace(/^[ \t]*>.*$/gm,' ');
  for (const at of plain.matchAll(/(?<![A-Za-z0-9_@./:+-])[@＠]/g)) {
    const rest = plain.slice(at.index+1);
    const handle = known.find(h => rest.slice(0,h.length).toLowerCase() === h.toLowerCase() &&
      !/[A-Za-z0-9_]/.test(rest.charAt(h.length)));
    if (handle) found.add(handle);
    else {
      const name = /^[A-Za-z0-9_-]{2,64}/.exec(rest);
      if (name) unknown.add(name[0]);
    }
  }
  return [[...found],[...unknown]];
}

export function readers(sender:string,text:string,members:readonly Who[],targets:Targets={}) {
  const people = new Map(members.map(m=>[m.id,m]));
  const [named,unknown] = mentions(text,[...members.map(m=>m.handle),'全員']);
  const chosen = new Set(named.flatMap(h=>members.filter(m=>m.handle===h).map(m=>m.id)));
  const owner = sender === 'owner';
  if (owner && named.includes('全員')) for (const key of people.keys()) chosen.add(key);
  for (const key of [...targets.to??[],targets.reply_to]) if (key && people.has(key)) chosen.add(key);
  if (!chosen.size && owner) {
    for (const key of targets.makers??[]) if (people.has(key)) chosen.add(key);
    if (!chosen.size) for (const m of members) if (m.lead) chosen.add(m.id);
  }
  const now = [...chosen].filter(key=>key!==sender && (owner || (!people.get(key)?.stopped && people.get(key)?.state!=='stopped')));
  return {now,later:members.map(m=>m.id).filter(key=>key!==sender && !now.includes(key)),unknown};
}