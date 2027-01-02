import table from '../../../../../contracts/romaji.json';
import { api } from '../../platform';

const syllables:Record<string,string> = table;
export function fold(value:string) {
  return value.normalize('NFKC').toLowerCase().replace(/[ァ-ヶ]/g,c => String.fromCharCode(c.charCodeAt(0)-96));
}
export function reading(input:string) {
  let rest = fold(input);
  let result = '';
  while (rest) {
    const pair = rest.slice(0,2);
    if (pair === "n'") { result += 'ん'; rest = rest.slice(2); continue; }
    if (/^n(?:$|[^aiueoyn])/.test(rest)) { result += 'ん'; rest = rest.slice(1); continue; }
    if (pair.length === 2 && pair[0] === pair[1] && /^[bcdfghjklmpqrstvwxyz]/.test(pair)) {
      result += 'っ'; rest = rest.slice(1); continue;
    }
    const token = [3,2,1].map(n => rest.slice(0,n)).find(part => Object.hasOwn(syllables,part));
    result += token ? syllables[token] : rest[0];
    rest = rest.slice(token?.length ?? 1);
  }
  return result;
}

// A directory owns a search session. Cursor and query survive the typing
// timeout, but a late dictionary response must never steal manual focus.
export function createTypeahead<T extends {name:string}>(items:()=>T[], current:()=>T|undefined, move:(index:number)=>void,
  active:()=>boolean) {
  const cache = new WeakMap<T,string>();
  let text = '';
  let terms: string[] = [];
  let last = -Infinity;
  let pending: AbortController | undefined;
  let timer: number | undefined;
  function cancel() {
    clearTimeout(timer);
    pending?.abort();
    pending = undefined;
  }
  function reset() {
    cancel();
    last = -Infinity;
    terms = [];
    text = '';
  }
  function find(next:boolean) {
    const rows = items();
    const index = rows.indexOf(current()!);
    const start = index < 0 ? 0 : index + Number(next);
    for (let step = 0; step < rows.length; step++) {
      const position = (start + step) % rows.length;
      const item = rows[position]!;
      const label = cache.get(item) ?? fold(item.name);
      cache.set(item,label);
      if (terms.some(term => label.includes(term))) {
        move(position);
        return true;
      }
    }
    return false;
  }
  function append(key:string) {
    cancel();
    const now = performance.now();
    text = now - last <= 1000 ? (text + key).slice(-256) : key;
    last = now;
    const q = text;
    const kana = reading(q);
    terms = [...new Set([fold(q),kana])].filter(Boolean);
    find(false);
    if (!/[ぁ-ゖ]/.test(kana)) return;
    const initial = current();
    const controller = new AbortController();
    pending = controller;
    timer = window.setTimeout(() => {
      void api<{terms:string[]}>('/api/migemo?' + new URLSearchParams({q,limit:'240'}),
        {signal:controller.signal,cache:'no-store'}).then(data => {
        if (pending !== controller || !Array.isArray(data.terms)) return;
        terms = [...new Set([...terms,...data.terms.slice(0,240).map(fold).filter(Boolean)])];
        if (current() === initial && performance.now() - last <= 1000 && active()) find(false);
      }).catch(() => { /* Local kana and direct matches remain available offline. */ });
    }, 65);
  }
  return {append, reset, next() { if (!terms.length) return false; cancel(); return find(true); }};
}
