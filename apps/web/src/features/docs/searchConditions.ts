import { ApiError } from '../../platform';
import { saveNode } from './api';
import type { Doc } from './model';

export type SearchClause=Record<string,unknown>;
export type Query=Record<string,unknown> & {and?:SearchClause[]};
export type Filters={text:string;tag:string;field:string;op:string;value:string};
export const operators:Record<string,string>={
  contains:'含む','=':'一致','!=':'一致しない',is_set:'入力あり',not_set:'空欄',
  '>':'より大きい','<':'より小さい','>=':'以上','<=':'以下',
};
export const takesValue=(op:string)=>!['is_set','not_set'].includes(op);
export const validQuery=(value:Query|null|undefined)=>value==null || (
  typeof value==='object' && !Array.isArray(value) && (value.and===undefined ||
  (Array.isArray(value.and) && value.and.every(term=>term && typeof term==='object' && !Array.isArray(term))))
);

function editableClause(clause:SearchClause) {
  const keys=Object.keys(clause);
  if(keys.length===1 && (typeof clause.text==='string' || typeof clause.tag==='string'))return true;
  if(typeof clause.field_id!=='string' || typeof clause.op!=='string' || !Object.hasOwn(operators,clause.op))return false;
  if(!takesValue(clause.op))return keys.length===2;
  return keys.length===3 && ['string','number','boolean'].includes(typeof clause.value);
}

export function readFilters(query:Query|null|undefined):Filters {
  const terms=(validQuery(query) && query?.and)||[];
  const text=terms.find(item=>typeof item.text==='string')?.text;
  const tag=terms.find(item=>typeof item.tag==='string')?.tag;
  const field=terms.find(item=>typeof item.field_id==='string');
  return {text:String(text??''),tag:String(tag??''),field:String(field?.field_id??''),
    op:String(field?.op??'contains'),value:String(field?.value??'')};
}

export const sameFilters=(a:Filters,b:Filters)=>a.text===b.text && a.tag===b.tag &&
  a.field===b.field && (!a.field || (a.op===b.op && (!takesValue(a.op) || a.value===b.value)));

// Patch only the clause represented by each edited control. Do not rebuild
// clauses from the UI: existing metadata and subsequent clauses belong to Docs.
export function updateQuery(query:Query|null|undefined,filters:Filters):Query {
  if(!validQuery(query))throw new ApiError(400,'この検索条件の形式は編集できません。');
  const source=readFilters(query);
  const terms=[...query?.and??[]];
  function update(key:'text'|'tag'|'field_id',next:SearchClause) {
    const index=terms.findIndex(item=>typeof item[key]==='string');
    if(index>=0 && !Object.keys(next).length && !editableClause(terms[index]!))
      throw new ApiError(400,'追加設定のある条件は削除できません。');
    const old={...terms[index]};
    delete old[key];
    if(key==='field_id'){delete old.op;delete old.value;}
    const item={...old,...next};
    if(index<0)terms.push(item);
    else if(Object.keys(item).length)terms[index]=item;
    else terms.splice(index,1);
  }
  if(filters.text!==source.text)update('text',filters.text?{text:filters.text}:{});
  if(filters.tag!==source.tag)update('tag',filters.tag?{tag:filters.tag}:{});
  if(filters.field!==source.field || (filters.field && (filters.op!==source.op ||
    (takesValue(filters.op) && filters.value!==source.value)))) {
    if(filters.field && !Object.hasOwn(operators,filters.op))throw new ApiError(400,'比較方法を選択してください。');
    update('field_id',filters.field?{field_id:filters.field,op:filters.op,
      ...(takesValue(filters.op) && {value:filters.value})}:{});
  }
  return {...query,and:terms};
}

function canonical(value:unknown) {
  return JSON.stringify(value,(_key,part)=>part && typeof part==='object' && !Array.isArray(part)
    ? Object.fromEntries(Object.keys(part).sort().map(key=>[key,part[key]])) : part);
}

export async function storeQuery(node:Doc,filters:Filters,signal:AbortSignal):Promise<Doc> {
  const query_json=updateQuery(node.query_json,filters);
  const saved=await saveNode({kind:'edit',node,data:{query_json}},signal);
  if(!saved || saved.id!==node.id || saved.docs_library_id!==node.docs_library_id || saved.node_type!=='search' ||
    saved.project_id!==node.project_id || !saved.updated_at || canonical(saved.query_json)!==canonical(query_json))
    throw new ApiError(502,'検索条件を保存できませんでした。入力内容はこの画面に保持しています。');
  return {...node,query_json,updated_at:saved.updated_at};
}

export function compareField(raw:string,query:Filters) {
  const actual=raw.normalize('NFKC').toLowerCase();
  const target=query.value.normalize('NFKC').toLowerCase();
  const numeric=!!actual.trim() && !!target.trim() && Number.isFinite(+actual) && Number.isFinite(+target);
  const a=numeric?Number(actual):actual;
  const b=numeric?Number(target):target;
  switch(query.op) {
    case 'not_set':return !actual;
    case 'is_set':return !!actual;
    case '=':return a===b;
    case '!=':return a!==b;
    case 'contains':return actual.includes(target);
    case '<':return !!actual && a<b;
    case '>':return !!actual && a>b;
    case '<=':return !!actual && a<=b;
    case '>=':return !!actual && a>=b;
    default:return false;
  }
}
