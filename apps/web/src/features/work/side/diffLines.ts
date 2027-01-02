import type { Schema } from '../api';

export type FileChange = Schema['DiffFile'];
export type Line = Schema['DiffLine'];
type Part = {text:string; changed:boolean};

const words = new Intl.Segmenter('ja',{granularity:'word'});

// Match unchanged words inside a replacement, including punctuation and spaces.
// Bound the table for generated lines: the line colours still show the change.
function replacement(before:string, after:string):Part[][] {
  if (before.length + after.length > 4096) return [];
  const a = Array.from(words.segment(before),s=>s.segment);
  const b = Array.from(words.segment(after),s=>s.segment);
  if (a.length * b.length > 65536) return [];
  const lengths = Array.from({length:a.length+1},()=>new Uint16Array(b.length+1));
  for (let i=a.length-1;i>=0;i--) {
    const row=lengths[i]!, next=lengths[i+1]!;
    for (let j=b.length-1;j>=0;j--)
      row[j]=a[i]===b[j] ? next[j+1]!+1 : Math.max(next[j]!,row[j+1]!);
  }
  const keepA=new Set<number>(), keepB=new Set<number>();
  for (let i=0,j=0;i<a.length && j<b.length;) {
    if (a[i]===b[j]) {keepA.add(i++);keepB.add(j++);}
    else if (lengths[i+1]![j]!>=lengths[i]![j+1]!) i++;
    else j++;
  }
  function parts(tokens:string[],keep:Set<number>) {
    const result:Part[]=[];
    for (const [i,text] of tokens.entries()) {
      const changed=!keep.has(i), last=result.at(-1);
      if (last?.changed===changed) last.text+=text;
      else result.push({text,changed});
    }
    return result;
  }
  return keepA.size ? [parts(a,keepA),parts(b,keepB)] : [];
}

export function highlight(lines:Line[]) {
  const marks=new Map<Line,Part[]>();
  let removed:Line[]=[];
  let index=0;
  for (const line of lines) {
    if (line.kind==='same' || (line.kind==='del' && index)) {removed=[];index=0;}
    if (line.kind==='del') removed.push(line);
    if (line.kind!=='add') continue;
    const old=removed[index++];
    if (!old) continue;
    const [a,b]=replacement(old.text,line.text);
    if (a && b) {marks.set(old,a);marks.set(line,b);}
  }
  return marks;
}

export function lineRef(id:string,path:string,lines:Line[],start:number,stop:number):Schema['DiffRef'] {
  const chosen=lines.slice(Math.min(start,stop),Math.max(start,stop)+1);
  const old=chosen.some(l=>l.kind==='del'), added=chosen.some(l=>l.kind==='add');
  const side=old && !added ? 'old' : 'new';
  const numbered=chosen.filter(l=>l[side]!=null);
  const line=numbered[0]![side]!, end=numbered.at(-1)![side]!;
  const suffix=':'+line+(end===line?'':'–'+end)+(side==='old'?'（前の版）':'');
  const prefix={del:'-',add:'+',same:' '};
  const quote=chosen.map(l=>(old && added ? prefix[l.kind] : '')+l.text).join('\n');
  return {kind:'diff',made_id:id,path,side,line,...(end!==line && {end}),
    label:(path.split('/').pop()!+suffix).slice(-300),
    quote:quote.length<=8000 ? quote : quote.slice(0,7998).replace(/[\uD800-\uDBFF]$/,'')+'\n…'};
}
