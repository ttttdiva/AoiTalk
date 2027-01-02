import { ApiError, api, json } from '../../platform';
import type { ChangeSet } from '@codemirror/state';
import { allowed, isProjectList, label, newNode, renderable, titleError, typedBlock, type Branch, type Doc } from './model';
import { commitText, join, replaceTitles, split } from './outlineActions';
import type { Tree } from './resources';

export interface Row {
  id:string;
  parent:string;
  depth:number;
  text:string;
  content:boolean;
  writable:boolean;
  children:boolean;
  canSplit:boolean;
  node?:Doc;
  pageBody?:boolean;
}

export function projectRows(page:Branch,tree:Tree,expanded:Set<string>,hiddenIds:ReadonlySet<string>=new Set()) {
  const rows:Row[]=[];
  const more:string[]=[];
  const seen=new Set<string>();
  function visit(branch:Branch,depth:number) {
    const parent=branch.parent;
    if (!parent || seen.has(parent.id)) return;
    seen.add(parent.id);
    const path=[...branch.ancestors,parent];
    const canAdd=allowed(parent,'child',branch.ancestors);
    const hasChildren=new Set(branch.has_children_ids);
    for (const node of branch.nodes) {
      // Supertagアプリの表に一本化したレコード行は本文に出さない。
      if (hiddenIds.has(node.id)) continue;
      const children=hasChildren.has(node.id);
      const writable=node.node_type==='node' && allowed(node,'title',path) && !isProjectList(node,parent);
      const content=!!typedBlock(node);
      const text=content ? String(node.body_json?.content ?? '') : label(node,parent);
      rows.push({node,id:node.id,parent:parent.id,depth,text,content,writable,children,
        canSplit:writable && !content && canAdd && !node.system_key});
      if (children && expanded.has(node.id)) {
        const nested=tree.status(node.id)?.page;
        if (nested) visit(nested,depth+1);
        if (!nested || nested.next_cursor) more.push(node.id);
      }
    }
  }
  const owner=page.parent;
  if (owner && typedBlock(owner)) {
    rows.push({node:owner,id:owner.id,parent:owner.parent_id??'',depth:0,content:true,
      text:String(owner.body_json?.content??''),writable:allowed(owner,'title',page.ancestors),
      children:false,canSplit:false,pageBody:true});
  }
  visit(page,0);
  if (!rows.length && page.parent && allowed(page.parent,'child',page.ancestors) && !page.next_cursor)
    rows.push({id:'',parent:page.parent.id,depth:0,text:'',content:false,writable:true,children:false,canSplit:true});
  return {rows,more};
}

export const textOf=(rows:readonly Row[])=>rows.map(row=>row.text).join('\n');

export function positions(rows:readonly Row[]) {
  let from=0;
  const starts=rows.map(row=>{ const n=from; from+=row.text.length+1; return n; });
  function at(pos:number) {
    let lo=0, hi=starts.length;
    while (lo+1<hi) {
      const mid=(lo+hi)>>>1;
      if (starts[mid]!<=pos) lo=mid; else hi=mid;
    }
    return lo;
  }
  return {starts,at};
}

export function revise(rows:readonly Row[], changes:ChangeSet):Row[] {
  const result=rows.slice();
  const {at,starts}=positions(rows);
  const edits:{from:number;to:number;insert:string}[]=[];
  changes.iterChanges((from,to,_a,_b,text)=>edits.push({from,to,insert:text.toString()}),true);
  for (const {from,to,insert} of edits.reverse()) {
    const i=at(from),j=at(to),a=result[i],b=result[j];
    if (!a || !b || !a.writable || !b.writable) throw new Error('この行は読み取り専用です。');
    const prefix=a.text.slice(0,from-starts[i]!);
    const suffix=b.text.slice(to-starts[j]!);
    if (a.content && i===j) {
      result[i]={...a,text:prefix+insert+suffix};
      continue;
    }
    const selected=result.slice(i,j+1);
    const parts=(prefix+insert+suffix).split('\n');
    if (selected.some(row=>!row.writable || row.content) ||
        (parts.length!==selected.length && selected.some((row,n)=>row.parent!==a.parent ||
          !row.canSplit || (n>0 && row.children))))
      throw new Error('子ページや保護された行を含む範囲です。');
    const before=i===j && !prefix && !!suffix && parts.length>1 && parts[0]==='';
    const next=parts.map((text,k):Row=>{
      const old=before ? k===parts.length-1 ? a : undefined : selected[k];
      if (old) return {...old,text,id:old.id||crypto.randomUUID()};
      return {id:crypto.randomUUID(),text,parent:a.parent,depth:a.depth,children:false,
        writable:true,canSplit:true,content:false};
    });
    result.splice(i,selected.length,...next);
  }
  return result;
}

export function sameRows(a:readonly Row[],b:readonly Row[]) {
  return a.length===b.length && a.every((row,i)=>row.id===b[i]?.id && row.text===b[i]?.text);
}

function conflict():never { throw new ApiError(409,'段落の版を確認してください。'); }

export async function persist(tree:Tree, before:Row[], after:Row[],signal:AbortSignal) {
  const originals=new Map(before.map(r=>[r.id,r]));
  const byId=new Map(after.map(r=>[r.id,r]));
  const get=(r:Row)=>(r.pageBody ? tree.status(r.id)?.page?.parent :
    tree.status(r.parent)?.page?.nodes.find(n=>n.id===r.id)) ?? conflict();
  for (const row of before) {
    if (row.node && byId.get(row.id)?.text!==row.text && get(row).updated_at!==row.node.updated_at) conflict();
  }
  for (const row of after) {
    const old=originals.get(row.id);
    if (!row.content && row.text && old?.text!==row.text) {
      const error=titleError(row.text,old?.text);
      if (error) throw new ApiError(422,error);
    }
  }
  const saved=before.filter(r=>r.id);
  if (!saved.length && after[0]?.id) {
    const first=after[0], parent=tree.status(first.parent)?.page?.parent ?? conflict();
    const data=newNode(first.id,parent,{title:first.text,kind:first.text?'paragraph':'blank',description:'',content:''});
    const result=await api<{node:Doc}>('/api/docs/nodes',{...json('POST',data),signal});
    signal.throwIfAborted();
    if (result.node?.id!==first.id || !renderable(result.node) || result.node.parent_id!==first.parent) conflict();
    const created=result.node;
    const access='access' in created ? created.access : undefined;
    if (access==='owner' || access==='write' || access==='read') created.permission=access;
    tree.update(first.parent,page=>({...page,nodes:[...page.nodes,created]}));
    saved.push({...first,node:created});
    await Promise.resolve();
  }
  for (let i=saved.length-1;i>=0;i--) {
    const old=saved[i]!;
    if (byId.has(old.id)) continue;
    const prev=saved[i-1];
    if (!prev || prev.parent!==old.parent || old.children || !old.canSplit) conflict();
    const text=byId.get(prev.id)?.text ?? prev.text;
    const left=get(prev);
    const right=get(old);
    if (text===left.title+right.title)
      await join(tree,{node:left,text:left.title,caret:left.title.length,content:false},true,signal);
    else if (text.startsWith(left.title))
      await join(tree,{node:right,text:text.slice(left.title.length),caret:0,content:false},false,signal);
    else await join(tree,{node:left,text,caret:text.length,content:false},true,signal,'');
    saved.splice(i,1);
  }
  for (const [i,row] of after.entries()) {
    if (saved[i]?.id===row.id || !row.id) continue;
    const left=saved[i-1],right=saved[i];
    const insertBefore=!!right && right.parent===row.parent && (!left || left.parent!==row.parent ||
      after[i+1]?.id===right.id && !row.text);
    const anchor=insertBefore ? right : left;
    if (!anchor || row.parent!==anchor.parent) conflict();
    const original=byId.get(anchor.id)?.text ?? anchor.text;
    // A pre-insert only accepts a blank left side. Its text is committed
    // below using the version returned by the split, even after rapid paste.
    const text=insertBefore ? original : original+row.text;
    const pos=insertBefore ? 0 : original.length;
    await split(tree,{node:get(anchor),text,content:false,caret:pos},pos,pos,signal,row.id,insertBefore);
    saved.splice(i,0,row);
  }
  const changed=after.flatMap(row=>{
    if (!row.id || originals.get(row.id)?.text===row.text) return [];
    const node=get(row);
    return (row.content ? node.body_json?.content : node.title)===row.text ? [] : [{node,text:row.text,content:row.content,caret:0}];
  });
  const plain=changed.filter(item=>!item.content);
  if (plain.length>1) await replaceTitles(tree,plain.map(r=>({before:r.node,title:r.text})),signal);
  for (const item of changed) if (item.content || plain.length===1)
    await commitText(tree,item,signal,byId.get(item.node.id)?.pageBody);
}
