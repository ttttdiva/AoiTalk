import { api, ApiError, json } from '../../platform';
import { describe, idPart, saveNode } from './api';
import { allowed, destinationError, draftFrom, explicitBlank, normalizeLines, patchFor, renderable, titleError, typedBlock,
  type Branch, type Doc } from './model';
import type { Tree } from './resources';

export type Direction = 'indent' | 'outdent' | 'up' | 'down';
export interface TextDraft { node: Doc; text: string; caret: number; content: boolean }
export function editable(node: Doc, page: Branch) {
  return !!page.parent && node.node_type === 'node' && !typedBlock(node) &&
    allowed(node, 'title', [...page.ancestors, page.parent]);
}

export function outlineError(error: unknown): string {
  return error instanceof ApiError && error.status === 409
    ? '別の編集があるか、段落の構成が変わりました。入力内容を保持しています。'
    : describe(error);
}

function missing(): never {
  throw new ApiError(409, '段落を再読み込みしてください。');
}

function checked(value: Doc | undefined, parent: string | null, id: string, previous?: Doc) {
  if (!value || value.id !== id || value.parent_id !== parent || !renderable(value) || !value.updated_at ||
    (previous && value.docs_library_id !== previous.docs_library_id)) {
    throw new ApiError(502,'保存結果を確認できません。');
  }
  // Some older write endpoints omit the actor-specific capability projection.
  const result = previous ? {...previous, ...value} : value;
  const access = 'access' in value ? value.access : null;
  if (access === 'read' || access === 'write' || access === 'owner') return {...result, permission:access} as Doc;
  return result;
}

function validate(text: string, original: string) {
  if (!text) return;
  const issue = titleError(text,original);
  if (issue) throw new ApiError(422, issue);
}

function current(tree: Tree, node: Doc) {
  const parent = node.parent_id;
  if (!parent) return missing();
  const state = tree.status(parent);
  const page = state?.page;
  if (!page?.parent || state?.loading) return missing();
  const index = page.nodes.findIndex(row => row.id === node.id);
  if (index < 0 || page.nodes[index]?.updated_at !== node.updated_at) return missing();
  return {page, index, parent, path:[...page.ancestors, page.parent]};
}

function replace(tree: Tree, parent: string, id: string, rows: Doc[]) {
  tree.update(parent, page => {
    const nodes = page.nodes.flatMap(row => row.id === id ? rows : [row]);
    return {...page, nodes};
  });
  for (const row of rows) tree.update(row.id, page => ({...page, parent:row}));
}

export async function commitText(tree:Tree, draft:TextDraft, signal: AbortSignal, pageBody=false) {
  const {node, text, content} = draft;
  const page=pageBody ? tree.status(node.id)?.page : undefined;
  if (pageBody && page?.parent?.updated_at!==node.updated_at) return missing();
  const {path,parent}=page ? {path:page.ancestors,parent:node.parent_id} : current(tree,node);
  if (!allowed(node,'title',path)) throw new ApiError(403,'この段落は編集できません。');
  const data = draftFrom(node);
  if (content) data.content = normalizeLines(text);
  else {
    validate(text, node.title);
    if (!text && !explicitBlank(node) && node.body_json?.block_type && node.body_json.block_type !== 'paragraph')
      throw new ApiError(422,'見出しは空にできません。');
    data.title = text;
  }
  const patch = patchFor(node,data);
  if (!Object.keys(patch).length) return node;
  if (!content && !text) patch.body_json = {...node.body_json,format:'doc_block',block_type:'paragraph',blank:true};
  const value = checked(await saveNode({kind:'edit',node,data:patch},signal),parent,node.id,node);
  signal.throwIfAborted();
  replace(tree,parent??'',node.id,[value]);
  return value;
}

function applyPositions(tree:Tree,parent:string,rows?:Doc[]) {
  if (!rows?.length) return;
  const updates = new Map(rows.map(entry => [entry.id,entry]));
  tree.update(parent,current => ({...current, nodes:current.nodes.map(row => {
    const update = updates.get(row.id);
    return update ? checked(update,parent,row.id,row) : row;
  })}));
}

export async function duplicate(tree:Tree,node:Doc,signal:AbortSignal) {
  const parent = node.parent_id ?? '';
  const page = tree.status(parent)?.page;
  if (!page || (page.parent ? !allowed(page.parent,'child',page.ancestors) : !page.can_create_root)) return missing();
  const id = crypto.randomUUID();
  const result = await api<{created:Doc;reordered?:Doc[]}>('/api/docs/nodes/' + idPart(node.id) + '/duplicate',
    {...json('POST',{expected_updated_at:node.updated_at,new_id:id}),signal});
  signal.throwIfAborted();
  const created = checked(result?.created,node.parent_id,id);
  applyPositions(tree,parent,result.reordered);
  tree.update(parent,current => ({...current,nodes:current.nodes.flatMap(row => row.id === node.id ? [row,created] : [row])}));
}

export async function presentation(tree:Tree,node:Doc,
  patch: {pinned_sidebar:boolean} | {show_checkbox:true;checked:boolean}, signal:AbortSignal) {
  const value = checked((await api<{node:Doc}>('/api/docs/nodes/' + idPart(node.id) + '/presentation',
    {...json('POST',{expected_updated_at:node.updated_at,...patch}),signal})).node,node.parent_id,node.id,node);
  signal.throwIfAborted();
  replace(tree,node.parent_id ?? '',node.id,[value]);
}

export async function checkbox(tree:Tree,node:Doc,signal:AbortSignal) {
  const {page} = current(tree,node);
  if (!editable(node,page) || explicitBlank(node) || node.system_key || node.body_json?.content !== undefined)
    return missing();
  const visible = node.display_props?.show_checkbox === true || node.body_json?.block_type === 'checkbox';
  const checked = (node.display_props?.checked ?? node.body_json?.checked) === true;
  await presentation(tree,node,{show_checkbox:true,checked:visible && !checked},signal);
}

export async function split(tree: Tree, draft: TextDraft, start:number, end:number, signal:AbortSignal, newId?:string, insertBefore?:boolean) {
  const {node,text} = draft;
  const {page,parent} = current(tree,node);
  if (draft.content || !editable(node,page) || !page.parent || !allowed(page.parent,'child',page.ancestors)) return missing();
  const left = text.slice(0,start);
  const right = text.slice(end);
  validate(left,node.title);
  validate(right,node.title);
  const before = insertBefore ?? (!left && !!right);
  const id = newId ?? crypto.randomUUID();
  const result = await api<{node:Doc;created:Doc;reordered?:Doc[]}>('/api/docs/nodes/' + idPart(node.id) + '/split',
    {...json('POST',{expected_updated_at:node.updated_at,left,right,new_id:id,...(before && {before:true})}),signal});
  signal.throwIfAborted();
  const original = checked(result?.node,parent,node.id,node);
  const created = checked(result?.created,parent,id);
  const rows = before ? [created,original] : [original,created];
  if (rows[0]?.title !== left || rows[1]?.title !== right) return missing();
  applyPositions(tree,parent,result.reordered);
  replace(tree,parent,node.id,rows);
  return {node:created,caret:0};
}

export async function join(tree: Tree, draft: TextDraft, forward:boolean, signal:AbortSignal, rightText?:string) {
  const {node,text} = draft;
  const {page,parent,index} = current(tree,node);
  const left = forward ? node : page.nodes[index - 1];
  const right = forward ? page.nodes[index + 1] : node;
  if (!left || !right) return;
  if (draft.content || !editable(left,page) || !editable(right,page) || page.has_children_ids.includes(right.id))
    throw new ApiError(422, '子ページのある段落や保護された段落は結合できません。');
  const a = forward ? text : left.title;
  const b = forward ? rightText ?? right.title : text;
  validate(a + b,left.title);
  const result = await api<{node:Doc;archived_id:string}>('/api/docs/nodes/' + idPart(right.id) + '/join',
    {...json('POST',{expected_updated_at:right.updated_at,title:b,previous_id:left.id,
      previous_updated_at:left.updated_at,...(forward && {previous_title:a})}),signal});
  signal.throwIfAborted();
  const value = checked(result?.node,parent,left.id,left);
  if (result.archived_id !== right.id || value.title !== a+b) return missing();
  tree.invalidate([right.id]);
  tree.update(parent,page => ({...page,nodes:page.nodes.filter(item => item.id !== right.id),
    has_children_ids:page.has_children_ids.filter(id => id !== right.id)}));
  replace(tree,parent,left.id,[value]);
  return {node:value,caret:a.length};
}

const MAX_INDENT_LOADS = 50;

function tryPosition(rows: Doc[], index: number): number | undefined {
  const left = rows[index - 1]?.sort_order;
  const right = rows[index]?.sort_order;
  if ((index && !Number.isFinite(left)) || (index < rows.length && !Number.isFinite(right))) return missing();
  const value = left == null ? (right ?? 1) - 1 : right == null ? left + 1 : left + (right - left) / 2;
  if (!Number.isFinite(value) || (left != null && value <= left) || (right != null && value >= right)) return undefined;
  return value;
}

export function position(rows: Doc[], index: number) {
  const value = tryPosition(rows, index);
  if (value === undefined)
    throw new ApiError(422, '段落の並び順が重なっています。');
  return value;
}

function canShiftSibling(sibling: Doc, parent: Doc, path: Branch['ancestors']) {
  return !!sibling.updated_at && !sibling.system_key &&
    sibling.docs_library_id === parent.docs_library_id &&
    sibling.project_id === parent.project_id &&
    (allowed(sibling, 'move', path) || (sibling.node_type === 'search' && allowed(sibling, 'title', path)));
}

async function reservePosition(tree: Tree, dest: Branch, nodes: Doc[], target: number, signal: AbortSignal) {
  const direct = tryPosition(nodes, target);
  if (direct !== undefined) return { sortOrder: direct, nodes };
  if (!dest.parent || target <= 0 || target >= nodes.length)
    throw new ApiError(422, '段落の並び順が重なっています。');
  const anchor = nodes[target - 1]!.sort_order!;
  const following = nodes.slice(target);
  const run: Doc[] = [];
  let chosen: { sortOrder: number; shifts: { index: number; node: Doc; sortOrder: number }[] } | undefined;
  for (let i = 0; i < following.length; i++) {
    const item = following[i]!;
    if (!Number.isFinite(item.sort_order)) return missing();
    run.push(item);
    const outer = i + 1 < following.length ? following[i + 1]!.sort_order : undefined;
    if (outer !== undefined && !Number.isFinite(outer)) return missing();
    if (outer === undefined && dest.next_cursor)
      throw new ApiError(422, '続きの段落を読み込んでから移動してください。');
    if (outer !== undefined && outer <= anchor) continue;
    const gap = outer !== undefined ? (outer - anchor) / (run.length + 2) : 1;
    const keys = Array.from({ length: run.length + 1 }, (_, k) => anchor + gap * (k + 1));
    const bounds = outer !== undefined ? [anchor, ...keys, outer] : [anchor, ...keys];
    if (bounds.every((b, k) => Number.isFinite(b) && (k === 0 || b > bounds[k - 1]!))) {
      chosen = {
        sortOrder: keys[0]!,
        shifts: run.map((sibling, k) => ({ index: target + k, node: sibling, sortOrder: keys[k + 1]! })),
      };
      break;
    }
  }
  if (!chosen)
    throw new ApiError(422, '段落の並び順が重なっています。');
  const destPath = [...dest.ancestors, dest.parent];
  for (const shift of chosen.shifts) {
    if (!canShiftSibling(shift.node, dest.parent, destPath)) return missing();
  }
  const parentId = dest.parent.id;
  const arranged = nodes.slice();
  // Shift from the farthest sibling inward so a partial failure never inverts order.
  for (let i = chosen.shifts.length - 1; i >= 0; i--) {
    const shift = chosen.shifts[i]!;
    const updated = checked(
      await saveNode({ kind: 'edit', node: shift.node, data: { sort_order: shift.sortOrder } }, signal),
      parentId, shift.node.id, shift.node,
    );
    signal.throwIfAborted();
    arranged[shift.index] = updated;
    replace(tree, parentId, updated.id, [updated]);
  }
  return { sortOrder: chosen.sortOrder, nodes: arranged };
}

export async function move(tree:Tree,node:Doc,direction:Direction,signal:AbortSignal) {
  const {page,parent,path,index} = current(tree,node);
  if (!allowed(node,'move',path)) return missing();
  let dest = page;
  let target: number;
  if (direction === 'indent') {
    const previous = page.nodes[index-1];
    if (!previous || !allowed(previous,'child',path)) return;
    await tree.load(previous.id);
    signal.throwIfAborted();
    dest = tree.status(previous.id)?.page ?? missing();
    const issue = destinationError(node,dest);
    if (issue) throw new ApiError(422,issue);
    for (let loads = 0; dest.next_cursor && loads < MAX_INDENT_LOADS; loads++) {
      const cursor = dest.next_cursor;
      await tree.load(previous.id,'more');
      signal.throwIfAborted();
      const next = tree.status(previous.id);
      if (!next?.page) return missing();
      dest = next.page;
      if (next.error || dest.next_cursor === cursor) break;
    }
    target = dest.nodes.filter(row => row.id !== node.id).length;
  } else if (direction === 'outdent') {
    const grand = page.parent?.parent_id;
    if (!grand) return;
    await tree.load(grand);
    signal.throwIfAborted();
    dest = tree.status(grand)?.page ?? missing();
    target = dest.nodes.findIndex(row => row.id === parent)+1;
    if (!target) return missing();
  } else {
    if ((direction === 'up' && index === 0) || (direction === 'down' && index === page.nodes.length-1)) return;
    target = index + (direction === 'up' ? -1 : 1);
  }
  if (!dest.parent) return missing();
  const parentId = dest.parent.id;
  if (parentId !== parent) {
    const issue = destinationError(node,dest);
    if (issue) throw new ApiError(422,issue);
  }
  const nodes = dest.nodes.filter(row => row.id !== node.id);
  if (dest.next_cursor && target === nodes.length)
    throw new ApiError(422,'続きの段落を読み込んでから移動してください。');
  const { sortOrder: sort_order, nodes: arranged } = await reservePosition(tree,dest,nodes,target,signal);
  const value = checked(await saveNode(parentId === parent ? {kind:'edit',node,data:{sort_order}} :
    {kind:'move',node,data:{new_parent_id:parentId,sort_order,leave_reference:false}},signal),parentId,node.id,node);
  signal.throwIfAborted();
  const hasChildren = page.has_children_ids.includes(node.id);
  tree.invalidate([node.id]);
  if (parentId !== parent) {
    tree.update(parent,old => ({...old,nodes:old.nodes.filter(row => row.id !== node.id),
      has_children_ids:old.has_children_ids.filter(id => id !== node.id)}));
  }
  tree.update(parentId,old => {
    const ids = new Set(old.has_children_ids);
    if (hasChildren) ids.add(node.id);
    if (direction === 'outdent' && page.nodes.length === 1 && !page.next_cursor) ids.delete(parent);
    return {...old,nodes:[...arranged.slice(0,target),value,...arranged.slice(target)],has_children_ids:[...ids]};
  });
  if (direction === 'indent') tree.update(parent,old => ({...old,has_children_ids:[...new Set([...old.has_children_ids,parentId])]}));
  return value;
}

export interface TitleChange { before:Doc; title:string }

export async function replaceTitles(tree:Tree,changes:TitleChange[],signal:AbortSignal) {
  if (!changes.length || changes.length > 200) throw new ApiError(422,'一度に変更できる段落は200件までです。');
  const first = changes[0]!.before;
  const rows = changes.map(({before,title}) => {
    if (before.docs_library_id !== first.docs_library_id || before.project_id !== first.project_id)
      throw new ApiError(422,'同じライブラリ・プロジェクト内に絞ってください。');
    validate(title,before.title);
    if (!title && String(before.body_json?.block_type ?? '').startsWith('heading'))
      throw new ApiError(422,'見出しを空にする置換はできません。');
    return {id:before.id,expected_updated_at:before.updated_at,title};
  });
  const result = await api<{nodes:Doc[]}>('/api/docs/outline/replace',{...json('POST',{rows}),signal});
  signal.throwIfAborted();
  if (!Array.isArray(result?.nodes) || result.nodes.length !== rows.length) return missing();
  const nodes = new Map(result.nodes.map(node => [node.id,node]));
  const inverse = changes.map(({before,title}) => {
    const row = checked(nodes.get(before.id),before.parent_id,before.id,before);
    if (row.title !== title) return missing();
    return {before:row,title:before.title};
  });
  const fresh = new Map(inverse.map(change => [change.before.id,change.before]));
  for (const page of tree.loaded()) {
    if (!page.nodes.some(node => fresh.has(node.id)) && !fresh.has(page.parent?.id ?? '')) continue;
    tree.update(page.parent?.id ?? '',current => ({
      ...current,
      parent:current.parent ? fresh.get(current.parent.id) ?? current.parent : null,
      nodes:current.nodes.map(node => fresh.get(node.id) ?? node),
    }));
  }
  return inverse;
}

export async function formatRow(tree:Tree,node:Doc,metadata:Record<string,unknown>,signal:AbortSignal) {
  const {page,parent}=current(tree,node);
  if(!editable(node,page) || explicitBlank(node) || node.system_key)return missing();
  const body_json={...node.body_json,...metadata};
  const next=checked(await saveNode({kind:'edit',node,data:{body_json}},signal),parent,node.id,node);
  signal.throwIfAborted();
  replace(tree,parent,node.id,[next]);
}
