import { redo, undo } from '@codemirror/commands';
import { EditorView } from '@codemirror/view';
import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import type { Route } from '../../platform';
import { collectColumns, formatCellValue, resolveTableTarget } from './AppPanel';
import Screen from './index';
import { readFilters, updateQuery } from './searchConditions';
import {
  allowed, destinationError, draftFrom, explicitBlank, fieldInput, label, newNode, patchFor, projectWithoutVisibleChildren,
  renderable, titleError, type Branch, type Doc,
} from './model';

// jsdom has no layout engine. Geometry and native selection are exercised in Edge.
if (!Range.prototype.getClientRects) Object.defineProperty(Range.prototype,'getClientRects',{configurable:true,value:()=>[]});
if (!Range.prototype.getBoundingClientRect) Object.defineProperty(Range.prototype,'getBoundingClientRect',{configurable:true,value:()=>new DOMRect()});

const base: Doc = {
  id: 'guide', docs_library_id: 'one', parent_id: null, project_id: null, title: '設計メモ',
  node_type: 'node', body_json: {}, updated_at: '2026-10-17T08:32:21.123456Z', permission: 'owner',
};
const code: Doc = {
  ...base, id: 'example', title: '実行例', parent_id: base.id,
  body_json: { format: 'doc_block', block_type: 'code', label: '実行例',
    content: '\n\tconsole.log(1);  \n', clip_ingest: { hash: 'source' } },
};
const blank: Doc = {
  ...base, id: 'blank', title: '', parent_id: base.id, is_explicit_blank: true,
  body_json: { format: 'doc_block', block_type: 'paragraph', blank: true },
};
const hub: Doc = { ...base, id: 'projects', system_key: 'project_information_root', title: '案件情報' };
const target: Doc = { ...base, id: 'other', title: '会議資料', permission: 'write' };

function page(parent: Doc | null, nodes: Doc[], extra: Partial<Branch> = {}): Branch {
  return { parent, nodes, has_children_ids: [], ancestors: [], next_cursor: null, ...extra };
}

test('only project rows with no visible children get the hint', () => {
  const project = { ...base, project_id: 'p', system_key: 'project_information:p' };
  expect(projectWithoutVisibleChildren(project, page(hub, [project]))).toBe(true);
  expect(projectWithoutVisibleChildren(project, page(hub, [project], { has_children_ids: [project.id] }))).toBe(false);
  expect(projectWithoutVisibleChildren(project, page(target, [project]))).toBe(false);
  expect(projectWithoutVisibleChildren(base, page(hub, [base]))).toBe(false);
});

test('プロジェクトの一覧で子ページのない行だけに案内を表示する', async () => {
  const empty = { ...base, id: 'empty', parent_id: hub.id, title: '空の正本', project_id: 'p', system_key: 'project_information:p' };
  const full = { ...empty, id: 'full', title: '記録あり', project_id: 'q', system_key: 'project_information:q' };
  const { mock } = mount((url) => url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === hub.id
    ? reply(page(hub, [empty, full], { has_children_ids: [full.id] })) : undefined,
  { section: 'docs', id: hub.id });
  await heading('プロジェクト');
  expect(await screen.findByText('表示できる子ページなし')).toBeVisible();
  expect(screen.queryByRole('link', { name: '空の正本を開く' })).toBeNull();
  expect(writeCalls(mock)).toHaveLength(0);
});

const reply = (value: unknown, status = 200) => Response.json(value, { status });
const button = (name: string) => screen.getByRole('button', { name });
const heading = (name: string) => screen.findByRole('heading', { name });
const submit = (name: string) => fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name }));
const type = (input: HTMLElement, value: string) => {
  fireEvent.input(input, { target: { value } });
  flush();
};

type Handler = (url: URL, init: RequestInit) => Response | Promise<Response> | undefined;

function mount(handler: Handler, route: Route = { section: 'docs', id: base.id }) {
  const guards = new Set<() => boolean>();
  const mock = vi.fn<typeof fetch>((path, opts) => {
    const url = new URL(String(path), window.location.origin);
    const result = handler(url, opts ?? {});
    if (result) return Promise.resolve(result);
    if (url.pathname === '/api/docs/browse') {
      switch (url.searchParams.get('parent_id')) {
        case null: return Promise.resolve(reply(page(null, [hub, base, target], {
          has_children_ids: [base.id], can_create_root: true, supertags: [{ id: 't1', name: '記録' }],
        })));
        case 'guide': return Promise.resolve(reply(page(base, [code, blank])));
        case 'other': return Promise.resolve(reply(page(target, [])));
        case 'projects': return Promise.resolve(reply(page(hub, [])));
      }
    }
    if (url.pathname === '/api/docs/attachments/for-nodes') {
      return Promise.resolve(reply({ attachments: {} }));
    }
    if (/^\/api\/docs\/nodes\/[^/]+\/attachments$/.test(url.pathname)) {
      return Promise.resolve(reply({ attachments: [] }));
    }
    if (/^\/api\/docs\/nodes\/[^/]+$/.test(url.pathname) && !opts?.method) {
      const id = url.pathname.split('/').at(-1);
      const node = [base, target, hub, code, blank].find((item) => item.id === id) ?? { ...base, id };
      return Promise.resolve(reply({ node, supertags: [], supertag_fields: [], edges: [], fields: [], field_values: [] }));
    }
    return Promise.resolve(reply({ detail: 'unexpected request: ' + url.pathname }, 500));
  });
  vi.stubGlobal('fetch', mock);
  function Harness() {
    const [selected, setSelected] = createSignal(route);
    return <Screen online={true} route={selected()}
      navigate={(section, id, sub) => {
        if ([...guards].every((guard) => guard())) setSelected({ section, ...(id && { id }), ...(sub && { sub }) });
      }}
      registerGuard={(fn) => { guards.add(fn); return () => { guards.delete(fn); }; }} />;
  }
  render(() => <Harness />);
  return { mock, guards };
}

// The read-only for-nodes POST is not a write.
const writeCalls = (mock: ReturnType<typeof mount>['mock']) => mock.mock.calls.filter(
  ([path, init]) => init?.method && init.method !== 'GET' && !String(path).includes('/attachments/for-nodes'));

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test('検索ミラーの代入、暗黙の空行、一般のプロジェクト名の置換を行わない', () => {
  expect(label(hub)).toBe('プロジェクト');
  expect(label({ ...base, title: '案件情報' })).toBe('案件情報');
  const query = { ...base, node_type: 'search', title: '案件一覧' };
  expect(label(query, { ...base, system_key: 'home' })).toBe('プロジェクト一覧');
  expect(label(query, target)).toBe('案件一覧');
  expect(explicitBlank(blank)).toBe(true);
  expect(renderable({ ...blank, is_explicit_blank: false })).toBe(false);
  expect(renderable({ ...blank, title: ' ' })).toBe(false);
  expect(renderable({ ...blank, node_type: 'day' })).toBe(false);
  expect(renderable({ ...blank, body_json: { blank: 'true' } })).toBe(false);
  expect(newNode('id', base, { ...draftFrom(null), kind: 'blank' })).toEqual({
    id: 'id', title: '', parent_id: 'guide', project_id: null, node_type: 'node',
    body_json: { format: 'doc_block', block_type: 'paragraph', blank: true },
  });
  expect(patchFor(blank, { ...draftFrom(blank), title: '文章' })).toEqual({
    title: '文章', body_json: { format: 'doc_block', block_type: 'paragraph' },
  });
  expect(titleError('  余白  ')).toBe('');
  expect(titleError('例\n次')).not.toBe('');
  expect(titleError('🌳'.repeat(20_001))).not.toBe('');
  expect(titleError('# 見出し')).not.toBe('');
  expect(titleError('[[未解決]]')).not.toBe('');
  expect(titleError('[[node:guide|設計メモ]]')).toBe('');
});

test('権限が不明な場合と管理対象は書き込まず、循環・異なるプロジェクトへの移動を拒否する', () => {
  const { permission: _ignored, ...missing } = base;
  expect(allowed(missing, 'title')).toBe(false);
  for (const node of [hub, { ...base, permission: 'read' as const }, { ...base, system_key: 'project_inbox:abc' },
    { ...base, display_props: { system_managed: true } }, { ...base, lifecycle: { state: 'unresolved' } }]) {
    expect(allowed(node, 'title')).toBe(false);
    expect(allowed(node, 'archive')).toBe(false);
    expect(allowed(node, 'delete')).toBe(false);
    expect(allowed(node, 'child')).toBe(false);
  }
  expect(allowed(base, 'move', [{ ...base, system_key: 'aoitalk_guide:abc' }])).toBe(false);
  const canonical = { ...base, project_id: 'p', system_key: 'project_information:p',
    lifecycle: { pointer_valid: true, state: 'active', canonical: true } };
  expect(allowed(canonical, 'child')).toBe(true);
  expect(allowed(canonical, 'move')).toBe(false);
  expect(destinationError(base, page(target, [], { ancestors: [base] }))).not.toBe('');
  expect(destinationError(base, page(canonical, []))).not.toBe('');
  expect(destinationError(base, page(target, []))).toBe('');
  expect(fieldInput({ node_id: 'a', field_id: 'b', value_json: { value: false } })).toBe('false');
  expect(fieldInput({ node_id: 'a', field_id: 'b', value_number: 0 })).toBe('0');
});

test('表示範囲だけ取得し、コードの原文・出典を保った差分を更新日時付きで保存する', async () => {
  const saved = '\n\tline 1  \n\nline 2\n';
  let value = code;
  const { artifact } = await captureArtifact(async () => {
    const { mock } = mount((url, init) => {
      if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id) {
        return reply(page(base, [value, blank]));
      }
      if (url.pathname === '/api/docs/nodes/example' && init.method === 'PATCH') {
        value = { ...value, ...JSON.parse(String(init.body)) };
        return reply({ node: value });
      }
    });
    await heading('設計メモ');
    expect(mock).toHaveBeenCalledTimes(4);
    expect(screen.getByRole('link', { name: 'プロジェクト' })).toBeVisible();
    expect(screen.queryByRole('button',{name:'実行例の操作'})).toBeNull();
    fireEvent.contextMenu(document.querySelector('[data-outline-block="example"]')!);flush();
    fireEvent.click(button('内容と形式を編集'));
    const input = await screen.findByLabelText('コード本文');
    expect(input).toHaveValue(String(code.body_json?.content));
    type(input, saved);
    submit('変更を保存');
    expect(await screen.findByText('変更を保存しました。')).toBeInTheDocument();
    await waitFor(() => expect(body(screen.getByLabelText('Docs 本文'))).toBe(saved+'\n'));
    const mutation = mock.mock.calls.find(([, init]) => init?.method === 'PATCH');
    expect(mutation?.[0]).toBe('/api/docs/nodes/example');
    expect(new Headers(mutation?.[1]?.headers).get('X-AoiTalk-Expected-Updated-At')).toBe(code.updated_at);
    expect(JSON.parse(String(mutation?.[1]?.body))).toEqual({ body_json: { ...code.body_json, content: saved } });
    expect(mock.mock.calls.some(([path]) => String(path).includes('/tree'))).toBe(false);
  }, { scenario: 'docs-edit-code' });
  expectNoDiagnostics(artifact);
});

test('競合後は入力を残し、閉じる操作と画面遷移で破棄を確認する', async () => {
  const { guards } = mount((_url, init) => init.method === 'PATCH' ? reply({}, 409) : undefined);
  await heading('設計メモ');
  fireEvent.click(button('編集'));
  const input = await screen.findByLabelText('タイトル');
  type(input, '未保存のタイトル');
  submit('変更を保存');
  expect(await screen.findByRole('alert')).toHaveTextContent('別の編集');
  expect(input).toHaveValue('未保存のタイトル');
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  expect([...guards][0]?.()).toBe(false);
  expect(input).toBeVisible();
  submit('キャンセル');
  flush();
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(guards.size).toBe(0);
  expect(screen.queryByRole('dialog')).toBeNull();
});

test('ツリーの展開と本文は同じページを使い、カーソルを加工せず重複した境界を除外する', async () => {
  const { mock } = mount((url) => {
    if (url.pathname !== '/api/docs/browse' || url.searchParams.get('parent_id') !== base.id) return;
    if (!url.searchParams.has('cursor')) return reply(page(base, [code], { next_cursor: 'a+b/??==' }));
    return reply(page(base, [code, { ...code, id: 'p2', title: '次の行' }]));
  });
  await heading('設計メモ');
  fireEvent.click(button('設計メモを展開'));
  flush();
  expect(mock).toHaveBeenCalledTimes(4);
  fireEvent.click(within(screen.getByRole('article')).getByRole('button', { name: '続きを表示' }));
  await screen.findByText('次の行');
  // 表示行が増えた分の添付一括取得（for-nodes）が1回追加される
  await waitFor(()=>expect(mock).toHaveBeenCalledTimes(6));
  expect(new URL(String(mock.mock.calls[4]?.[0]), location.origin).searchParams.get('cursor')).toBe('a+b/??==');
  expect(screen.queryByRole('link', { name: '実行例を開く' })).toBeNull();
});

test('検索の切替時は前の通信を中止し、遅延した応答を表示しない', async () => {
  const pending = Promise.withResolvers<Response>();
  let aborted: AbortSignal | null | undefined;
  mount((url, init) => {
    if (url.pathname !== '/api/docs/search') return;
    if (url.searchParams.get('q') === 'ひとつ目') {
      aborted = init.signal;
      return pending.promise;
    }
    return reply({ results: [{ id: 'other', title: '会議資料の検索結果' }] });
  });
  await heading('設計メモ');
  const search = screen.getByRole('searchbox');
  type(search, 'ひとつ目');
  fireEvent.click(button('検索'));
  flush();
  type(search, 'ふたつ目');
  fireEvent.click(button('検索'));
  const match = await screen.findByRole('button', { name: '会議資料の検索結果' });
  expect(aborted?.aborted).toBe(true);
  pending.resolve(reply({ results: [{ id: 'stale', title: '古い検索結果' }] }));
  await pending.promise;
  flush();
  expect(screen.queryByText('古い検索結果')).toBeNull();
  fireEvent.click(match);
  await heading('会議資料');
});


test.each([
  { initial: 0, version: '2026-12-01T01:02:03.456789' },
  { initial: null, version: 'absent' },
  { initial: 0, version: null },
])('属性の版 $version を保存時に照合し、競合なら入力を保持する', async ({ initial, version }) => {
  const reads: string[] = [];
  const { mock } = mount((url, init) => {
    if (url.pathname === '/api/docs/nodes/guide' && !init.method) {
      reads.push(url.pathname);
      return reply({
        node: base, supertags: [], supertag_fields: [], edges: [],
        fields: [{ id: 'count', name: '確認人数', field_type: 'number' }],
        field_values: initial == null ? [] : [
          { field_id: 'count', node_id: base.id, value_number: initial, updated_at: version },
        ],
      });
    }
    if (url.pathname === '/api/docs/nodes/guide/fields/count' && init.method === 'PUT') {
      return reply({ detail: '属性が変更されています。' }, 409);
    }
  });
  await heading('設計メモ');
  if (initial == null) {
    fireEvent.click(await screen.findByRole('button', { name: '未設定の属性を表示（1）' })); flush();
  }
  fireEvent.click(await screen.findByRole('button', { name: '確認人数を編集' }));
  const value = await screen.findByRole('spinbutton', { name: '確認人数' });
  expect(value).toHaveValue(initial);
  type(value, '3');
  const opened = reads.length;
  submit('属性を保存');
  expect(await screen.findByRole('alert')).toHaveTextContent('別の編集');
  expect(screen.getByRole('spinbutton', { name: '確認人数' })).toHaveValue(3);
  const writes = mock.mock.calls.filter(([, init]) => init?.method === 'PUT');
  expect(reads).toHaveLength(opened);
  if (version == null) {
    expect(writes).toHaveLength(0);
    return;
  }
  expect(writes).toHaveLength(1);
  const mutation = writes[0]?.[1];
  expect(new Headers(mutation?.headers).get('X-AoiTalk-Expected-Updated-At')).toBe(version);
  expect(JSON.parse(String(mutation?.body))).toEqual({ value: 3 });
});

test('移動前に移動先のアクセスと親子関係を調べ、残す参照と更新日時を渡す', async () => {
  const { mock } = mount((url, init) => {
    if (url.pathname === '/api/docs/search') return reply({ results: [target] });
    if (url.pathname === '/api/docs/nodes/guide/move' && init.method === 'POST') {
      return reply({ node: { ...base, parent_id: target.id } });
    }
  });
  await heading('設計メモ');
  fireEvent.click(button('ページを移動'));
  const dialog = within(await screen.findByRole('dialog'));
  type(dialog.getByRole('searchbox'), '会議資料');
  submit('検索');
  fireEvent.click(await dialog.findByRole('button', { name: '会議資料' }));
  fireEvent.click(await dialog.findByLabelText('元の場所に参照を残す'));
  flush();
  submit('このページの下に移動');
  expect(await screen.findByText('ページを移動しました。')).toBeVisible();
  const move = mock.mock.calls.find(([path]) => String(path).endsWith('/move'));
  expect(JSON.parse(String(move?.[1]?.body))).toEqual({ new_parent_id: 'other', leave_reference: true });
  expect(new Headers(move?.[1]?.headers).get('X-AoiTalk-Expected-Updated-At')).toBe(base.updated_at);
});

test('履歴は要求時だけ取得し、閲覧権限では編集と復元を提示しない', async () => {
  const { mock } = mount((url) => {
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id) {
      return reply(page({ ...base, permission: 'read' }, []));
    }
    if (url.pathname === '/api/docs/nodes/guide/revisions') {
      return reply({ revisions: [{ title: '以前の見出し', created_at: base.updated_at, action: '更新しました', id: 'v1' }] });
    }
  });
  await heading('設計メモ');
  expect(screen.getByText('閲覧のみ')).toBeVisible();
  expect(screen.queryByRole('button', { name: '編集' })).toBeNull();
  expect(screen.queryByRole('button', { name: '段落を追加' })).toBeNull();
  expect(mock.mock.calls.some(([path]) => String(path).includes('revisions'))).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: '履歴' }));
  expect(await screen.findByText('以前の見出し')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'この版をもとに編集' })).toBeNull();
});

test('既読ページを再訪中にアクセス権が失効したら以前の本文は再表示しない', async () => {
  let attempts = 0;
  const later = Promise.withResolvers<Response>();
  const { artifact } = await captureArtifact(async () => {
    mount((url) => {
      if (url.searchParams.get('parent_id') === base.id && ++attempts > 1) return later.promise;
    });
    await heading('設計メモ');
    fireEvent.click(screen.getByRole('link', { name: '会議資料' }));
    await heading('会議資料');
    fireEvent.click(screen.getByRole('link', { name: '設計メモ' }));
    flush();
    expect(screen.queryByText('実行例')).toBeNull();
    later.resolve(reply({}, 404));
    expect(await screen.findByRole('alert')).toHaveTextContent('アクセス権');
    expect(screen.queryByText('実行例')).toBeNull();
  }, { scenario: 'docs-revoked-access' });
  expectNoDiagnostics(artifact);
});

const alpha:Doc = {...base,id:'alpha',parent_id:base.id,title:'資料整理',sort_order:1};
const beta:Doc = {...base,id:'beta',parent_id:base.id,title:'記録',sort_order:2};
function rows(nodes:Doc[], handler:Handler = () => undefined) {
  return mount((url,init) => {
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id)
      return reply(page(base,nodes));
    return handler(url,init);
  });
}
function editorOf(element:HTMLElement) {
  return EditorView.findFromDOM(element)!;
}
async function editLine(node:Doc, root:ParentNode=document) {
  const line=await waitFor(()=>{
    const item=root.querySelector<HTMLElement>('[data-outline-block="'+node.id+'"]');
    expect(item).not.toBeNull();
    return item!;
  });
  const view=editorOf(line);
  const anchor=view.posAtDOM(line,0);
  view.focus();
  view.dispatch({selection:{anchor}});
  flush();
  return view.contentDOM;
}
function select(field:HTMLElement,start:number,end=start) {
  editorOf(field).dispatch({selection:{anchor:start,head:end}});
  flush();
}
function write(field:HTMLElement,text:string) {
  const view=editorOf(field);
  const {from,to}=view.state.doc.lineAt(view.state.selection.main.head);
  view.dispatch({changes:{from,to,insert:text},selection:{anchor:from+text.length},userEvent:'input.type'});
  flush();
}
function body(field:HTMLElement) {return editorOf(field).state.doc.toString();}
function press(target:HTMLElement,key:string,extra:KeyboardEventInit={}) {
  fireEvent.keyDown(target,{key,...extra});
  flush();
}

test('行頭にドットを描画せず、子あり行の折りたたみと階層インデントを維持する', async () => {
  const child:Doc={...beta,id:'child',parent_id:alpha.id,title:'子行',sort_order:1};
  mount((url) => {
    if (url.pathname !== '/api/docs/browse') return;
    if (url.searchParams.get('parent_id') === base.id)
      return reply(page(base,[alpha,beta],{has_children_ids:[alpha.id]}));
    if (url.searchParams.get('parent_id') === alpha.id)
      return reply(page(alpha,[child],{ancestors:[base]}));
  });
  await heading('設計メモ');
  await screen.findByText('資料整理');
  expect(document.querySelectorAll('.doc-bullet')).toHaveLength(0);
  expect(screen.queryByRole('link',{name:'資料整理を開く'})).toBeNull();
  expect(screen.queryByRole('link',{name:'記録を開く'})).toBeNull();
  const alphaRow=document.querySelector<HTMLElement>('[data-outline-block="alpha"]')!;
  const betaRow=document.querySelector<HTMLElement>('[data-outline-block="beta"]')!;
  expect(alphaRow.style.paddingLeft).toBe('4.6em');
  expect(betaRow.style.paddingLeft).toBe('4.6em');
  expect(screen.queryByRole('button',{name:/記録の下を/})).toBeNull();
  const toggle=button('資料整理の下を表示');
  expect(toggle).toHaveClass('doc-toggle');
  expect(toggle).toHaveAttribute('aria-expanded','false');
  fireEvent.click(toggle);
  flush();
  await screen.findByText('子行');
  expect(button('資料整理の下を閉じる')).toHaveAttribute('aria-expanded','true');
  const childRow=document.querySelector<HTMLElement>('[data-outline-block="child"]')!;
  expect(childRow.style.paddingLeft).toBe('6em');
  expect(document.querySelectorAll('.doc-bullet')).toHaveLength(0);
  fireEvent.click(button('資料整理の下を閉じる'));
  flush();
  await waitFor(()=>expect(screen.queryByText('子行')).toBeNull());
  expect(button('資料整理の下を表示')).toHaveAttribute('aria-expanded','false');
});

test('今日のメモ保存イベントで表示中のDayブランチを即時再読み込みする', async () => {
  const {mock}=rows([alpha]);
  await heading('設計メモ');
  await screen.findByText('資料整理');
  const guideCalls=()=>mock.mock.calls.filter(([path]) =>
    new URL(String(path),location.origin).searchParams.get('parent_id') === base.id).length;
  const before=guideCalls();
  window.dispatchEvent(new CustomEvent('aoitalk:daily-capture-saved',{
    detail:{dayNodeId:base.id,nodeId:alpha.id},
  }));
  flush();
  await waitFor(()=>expect(guideCalls()).toBeGreaterThan(before));
  await heading('設計メモ');
  expect(await screen.findByText('資料整理')).toBeVisible();
  expect(document.querySelector('.doc-bullet')).toBeNull();
});

test('説明は本文の行に混ぜず、ダブルクリックした閲覧専用ノードで明示的に開ける', async () => {
  const child: Doc={...alpha,permission:'read',description:'長い補足'.repeat(40)};
  const {mock}=rows([beta,child],url=>{
    if(url.searchParams.get('parent_id')===child.id)return reply(page(child,[],{ancestors:[base]}));
    if(url.pathname==='/api/docs/nodes/alpha')return reply({node:child,supertags:[],supertag_fields:[],edges:[],fields:[],field_values:[]});
  });
  await editLine(beta);
  const row=document.querySelector<HTMLElement>('[data-outline-block="alpha"]')!;
  expect(row).not.toHaveTextContent('長い補足');
  expect(row.querySelector('a')).toBeNull();
  fireEvent.dblClick(row.querySelector('.doc-margin')!);
  fireEvent.dblClick(row,{shiftKey:true});
  flush();
  expect(mock.mock.calls.some(([path])=>String(path).includes('parent_id=alpha'))).toBe(false);
  fireEvent.dblClick(row);
  await heading(child.title);
  expect(await screen.findByText(child.description!)).toBeVisible();
  expect(writeCalls(mock)).toHaveLength(0);
});

test('行ダブルクリックの直前に編集した原稿が保存競合したときは移動しない',async()=>{
  const {mock}=rows([alpha,beta],(_url,init)=>init.method==='PATCH'?reply({detail:'変更されています'},409):undefined);
  const field=await editLine(alpha);
  select(field,0);
  write(field,'追記');
  fireEvent.dblClick(field.querySelector('[data-outline-line="beta"]')!);
  await waitFor(()=>expect(screen.getAllByRole('alert').length).toBeGreaterThan(0));
  expect(body(field)).toContain('追記');
  expect(mock.mock.calls.some(([path])=>String(path).includes('parent_id=beta'))).toBe(false);
});

test('複数行の編集を保存した後も履歴操作と次の入力が同じ段落へ反映される',async()=>{
  const writes:{id:string;title:string;expected_updated_at:string}[][]=[];
  const nodes=[alpha,beta];
  rows(nodes,(url,init)=>{
    if(url.pathname!=='/api/docs/outline/replace')return;
    const batch=JSON.parse(String(init.body)).rows;
    writes.push(batch);
    return reply({nodes:nodes.map((node,i)=>({...node,title:batch[i].title,updated_at:'v'+writes.length}))});
  });
  const field=await editLine(alpha);
  const view=editorOf(field);
  view.dispatch({changes:[{from:1,insert:'追'},{from:alpha.title.length+2,insert:'追'}]});
  press(field,'s',{ctrlKey:true});
  // Undo can return to the saved state before the first response arrives.
  expect(undo(view)).toBe(true);
  expect(body(field)).toBe('資料整理\n記録');
  expect(redo(view)).toBe(true);
  expect(body(field)).toBe('資追料整理\n記追録');
  await waitFor(()=>{
    expect(writes).toHaveLength(1);
    expect(screen.queryByText('保存中…')).toBeNull();
  });
  expect(undo(view)).toBe(true);
  expect(body(field)).toBe('資料整理\n記録');
  expect(redo(view)).toBe(true);
  expect(body(field)).toBe('資追料整理\n記追録');
  expect(undo(view)).toBe(true);
  view.dispatch({changes:{from:alpha.title.length+2,insert:'別'}});
  press(field,'s',{ctrlKey:true});
  await waitFor(()=>expect(writes).toHaveLength(2));
  expect(writes[1]?.map(r=>[r.id,r.title,r.expected_updated_at])).toEqual([
    ['alpha','資料整理','v1'],['beta','記別録','v1']]);
});

test('直接編集で入力と同じ空白、版、同じタブへの復帰を維持する', async () => {
  const {artifact} = await captureArtifact(async () => {
    const {mock,guards} = rows([alpha,beta],(url,init) => {
      if (url.pathname === '/api/docs/nodes/alpha' && init.method === 'PATCH')
        return reply({node:{...alpha,title:'  原稿  ',updated_at:'2026-12-14T01:00:00.009Z'}});
    });
    const input = await editLine(alpha);
    expect(input).toHaveFocus();
    write(input,'  原稿  ');
    press(input,'Enter',{isComposing:true});
    press(input,'Tab',{keyCode:229});
    expect(body(input)).toBe('  原稿  \n記録');
    expect(mock).toHaveBeenCalledTimes(4);
    press(input,'s',{ctrlKey:true});
    await waitFor(() => expect(guards.size).toBe(0));
    expect(input).toHaveFocus();
    expect(body(input)).toBe('  原稿  \n記録');
    const request = mock.mock.calls[4];
    expect(new Headers(request?.[1]?.headers).get('X-AoiTalk-Expected-Updated-At')).toBe(alpha.updated_at);
    expect(JSON.parse(String(request?.[1]?.body))).toEqual({title:'  原稿  '});
    expect(guards.size).toBe(0);
    expect(screen.queryByRole('link',{name:/原稿.*を開く/})).toBeNull();
  },{scenario:'outline-direct-save'});
  expectNoDiagnostics(artifact);
});

test('Enterで選択範囲を除いて二分割し、再配番された兄弟の版で後続行を結合する',async () => {
  const requests:Record<string,unknown>[] = [];
  const {artifact} = await captureArtifact(async () => {
    const newer = '2026-12-14T08:20:20.456789';
    rows([alpha,beta],(url,init) => {
      if (init.method !== 'POST' || url.pathname.endsWith('/attachments/for-nodes')) return;
      const body = JSON.parse(String(init.body));
      requests.push(body);
      if (url.pathname.endsWith('/alpha/split')) {
        return reply({node:{...alpha,title:'資料',updated_at:newer},created:{...beta,id:body.new_id,title:'整理',sort_order:1.5},
          reordered:[{...beta,sort_order:3,updated_at:newer}]});
      }
      if (url.pathname.endsWith('/beta/join')) return reply({node:{...beta,id:body.previous_id,title:'整理記録',updated_at:newer},archived_id:'beta'});
    });
    const input = await editLine(alpha);
    const sibling = document.querySelector('[data-outline-block="beta"]');
    expect(sibling).not.toBeNull();
    write(input,'資料x整理');
    select(input,2,3);
    press(input,'Enter');
    press(input,'Enter',{repeat:true});
    await waitFor(()=>expect(requests).toHaveLength(1));
    expect(input).toHaveFocus();
    expect(body(input)).toBe('資料\n整理\n記録');
    expect(editorOf(input).state.selection.main.head).toBe(3);
    expect(requests[0]).toMatchObject({left:'資料',right:'整理',expected_updated_at:alpha.updated_at});
    expect(document.querySelector('[data-outline-block="beta"]')).toBe(sibling);
    select(input,5);
    press(input,'Delete');
    await waitFor(()=>expect(requests).toHaveLength(2));
    expect(body(input)).toBe('資料\n整理記録');
    expect(editorOf(input).state.selection.main.head).toBe(5);
    expect(requests[1]).toEqual({previous_id:requests[0]?.new_id,previous_title:'整理',
      previous_updated_at:beta.updated_at,title:'記録',expected_updated_at:newer});
  },{scenario:'outline-split-join'});
  expectNoDiagnostics(artifact);
});

test('先頭のEnterで元の行を保持し、空行に続けて入力できる',async () => {
  const {mock} = rows([alpha],(url,init) => {
    if (url.pathname.endsWith('/split')) {
      const body = JSON.parse(String(init.body));
      return reply({node:alpha,created:{...blank,id:body.new_id,sort_order:0}});
    }
  });
  const input = await editLine(alpha);
  select(input,0);
  press(input,'Enter');
  await waitFor(()=>expect(mock.mock.calls).toHaveLength(5));
  expect(body(input)).toBe('\n資料整理');
  expect(input).toHaveFocus();
  expect(JSON.parse(String(mock.mock.calls[4]?.[1]?.body))).toMatchObject({before:true,left:'',right:alpha.title});
  expect(screen.queryByRole('link',{name:'資料整理を開く'})).toBeNull();
});

test('Backspaceの結合は応答競合で両方の原稿を保ち、破棄拒否時は離脱しない',async () => {
  const {mock,guards} = rows([alpha,beta],url => url.pathname.endsWith('/join') ? reply({},409) : undefined);
  const input = await editLine(beta);
  write(input,' 後半原稿');
  select(input,alpha.title.length+1);
  press(input,'Backspace');
  expect(await screen.findByRole('alert')).toHaveTextContent('別の編集');
  expect(body(input)).toBe(alpha.title+' 後半原稿');
  expect(body(input)).toContain(alpha.title);
  expect(JSON.parse(String(mock.mock.calls[4]?.[1]?.body))).toMatchObject({
    title:' 後半原稿',previous_id:alpha.id,previous_updated_at:alpha.updated_at,expected_updated_at:beta.updated_at,
  });
  vi.spyOn(window,'confirm').mockReturnValue(false);
  expect([...guards][0]?.()).toBe(false);
  press(input,'Escape');
  expect(body(input)).toBe(alpha.title+' 後半原稿');
});

test('Enter直後のTabを即時表示し移動中に入力した文字を移動後の版で保存する',async()=>{
  let release!:()=>void;
  let child=blank;
  const versions:string[]=[];
  rows([alpha],(url,init)=>{
    if(url.pathname.endsWith('/split')){
      child={...blank,id:JSON.parse(String(init.body)).new_id};
      return reply({node:alpha,created:child});
    }
    if(url.searchParams.get('parent_id')===alpha.id)return reply(page(alpha,[]));
    if(url.pathname.endsWith('/move'))return new Promise<Response>(resolve=>{
      release=()=>{
        child={...child,parent_id:alpha.id,updated_at:'moved'};
        resolve(reply({node:child}));
      };
    });
    if(init.method==='PATCH'){
      versions.push(new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At')!);
      return reply({node:{...child,title:'Z',updated_at:'edited',body_json:{}}});
    }
  });
  const input=await editLine(alpha);
  select(input,alpha.title.length);
  press(input,'Enter');
  press(input,'Tab');
  const line=()=>input.querySelectorAll<HTMLElement>('.cm-line')[1]!;
  expect(line().style.paddingLeft).toBe('6em');
  await waitFor(()=>expect(release).toBeDefined());
  write(input,'Z');
  expect(body(input)).toBe(alpha.title+'\nZ');
  release();
  await waitFor(()=>expect(versions).toEqual(['moved']));
  expect(line().dataset.outlineParent).toBe(alpha.id);
  expect(body(input)).toBe(alpha.title+'\nZ');
  expect(screen.queryByRole('alert')).toBeNull();
  expect(editorOf(input).state.selection.main.head).toBe(body(input).length);
});

test('Tabの応答前に押したShift+Tabも新しい親から戻す',async()=>{
  const parents:string[]=[];
  let release!:()=>void;
  rows([alpha,beta],(url,init)=>{
    if(url.searchParams.get('parent_id')===alpha.id)return reply(page(alpha,[]));
    if(url.pathname.endsWith('/move')){
      const parent_id=JSON.parse(String(init.body)).new_parent_id;
      parents.push(parent_id);
      if(parent_id===alpha.id)return new Promise<Response>(resolve=>{
        release=()=>resolve(reply({node:{...beta,parent_id,updated_at:'nested'}}));
      });
      return reply({node:beta});
    }
  });
  const input=await editLine(beta);
  press(input,'Tab');
  await waitFor(()=>expect(release).toBeDefined());
  press(input,'Tab',{shiftKey:true});
  release();
  await waitFor(()=>expect(parents).toEqual([alpha.id,base.id]));
  await waitFor(()=>expect(input.querySelector('[data-outline-block="beta"]')?.getAttribute('data-outline-parent')).toBe(base.id));
});

test('インデント、逆インデントと兄弟移動では移動元の版を使い位置とフォーカスを保つ',async () => {
  const calls: {method:string;data:Record<string,unknown>; version:string|null}[]=[];
  let latest = beta;
  rows([alpha,beta],(url,init) => {
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === 'alpha') return reply(page(alpha,[]));
    if (url.pathname.includes('/nodes/beta')) {
      const data = JSON.parse(String(init.body));
      calls.push({method:String(init.method),data,version:new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At')});
      latest = {...latest,sort_order:data.sort_order,parent_id:data.new_parent_id || latest.parent_id,updated_at:'v'+calls.length};
      return reply({node:latest});
    }
  });
  const input = await editLine(beta);
  press(input,'Tab');
  await waitFor(() => expect(screen.getByRole('button',{name:'資料整理の下を閉じる'})).toBeInTheDocument());
  const nested = screen.getByLabelText('Docs 本文');
  expect(nested).toHaveFocus();
  press(nested,'Tab',{shiftKey:true});
  await waitFor(() => expect(screen.queryByRole('button',{name:'資料整理の下を閉じる'})).toBeNull());
  const moved = screen.getByLabelText('Docs 本文');
  press(moved,'ArrowUp',{ctrlKey:true,altKey:true});
  await waitFor(() => expect(calls).toHaveLength(3));
  expect(calls).toEqual([
    {method:'POST',data:{new_parent_id:'alpha',sort_order:0,leave_reference:false},version:beta.updated_at},
    {method:'POST',data:{new_parent_id:base.id,sort_order:2,leave_reference:false},version:'v1'},
    {method:'PATCH',data:{sort_order:0},version:'v2'},
  ]);
});

test('子が2つある行の下でTabすると末尾に入り、仮表示とカーソル位置を保ち、Shift+Tabで元の位置に戻る',async () => {
  const shop:Doc = {...base,id:'shop',parent_id:base.id,title:'買い物',sort_order:1};
  const milk:Doc = {...base,id:'milk',parent_id:shop.id,title:'牛乳',sort_order:1};
  const egg:Doc = {...base,id:'egg',parent_id:shop.id,title:'卵',sort_order:2};
  let bread:Doc = {...base,id:'bread',parent_id:base.id,title:'パン',sort_order:2};
  const butter:Doc = {...base,id:'butter',parent_id:base.id,title:'バター',sort_order:3};
  const moves:Record<string,unknown>[] = [];
  let release!:() => void;
  mount((url,init) => {
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id)
      return reply(page(base,[shop,bread,butter],{has_children_ids:[shop.id]}));
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === shop.id)
      return reply(page(shop,[milk,egg],{ancestors:[base]}));
    if (url.pathname === '/api/docs/nodes/bread/move' && init.method === 'POST') {
      const data = JSON.parse(String(init.body));
      moves.push(data);
      const next = {...bread,parent_id:data.new_parent_id,sort_order:data.sort_order,updated_at:'v'+moves.length};
      if (moves.length === 1) {
        return new Promise<Response>(resolve => {
          release = () => { bread = next; resolve(reply({node:bread})); };
        });
      }
      bread = next;
      return reply({node:bread});
    }
  });
  await heading('設計メモ');
  fireEvent.click(await screen.findByRole('button',{name:'買い物の下を表示'}));
  await screen.findByText('卵');
  const input = await editLine(bread);
  const startOffset = editorOf(input).state.selection.main.head + 1;
  select(input,startOffset);
  press(input,'Tab');
  await waitFor(() => expect(release).toBeDefined());
  // 移動中の仮表示でも見た目の順番は変わらず段だけ下がる
  expect(body(input)).toBe('買い物\n牛乳\n卵\nパン\nバター');
  expect(input.querySelector<HTMLElement>('[data-outline-block="bread"]')?.style.paddingLeft).toBe('6em');
  release();
  await waitFor(() => expect(input.querySelector('[data-outline-block="bread"]')?.getAttribute('data-outline-parent')).toBe(shop.id));
  expect(moves[0]).toEqual({new_parent_id:shop.id,sort_order:3,leave_reference:false});
  expect(Number(moves[0]?.sort_order)).toBeGreaterThan(egg.sort_order!);
  expect(body(input)).toBe('買い物\n牛乳\n卵\nパン\nバター');
  expect(input).toHaveFocus();
  const breadStart = '買い物\n牛乳\n卵\n'.length;
  expect(editorOf(input).state.selection.main.head).toBe(breadStart + 1);
  // Shift+Tabで買い物とバターの間の元の位置に戻る
  press(input,'Tab',{shiftKey:true});
  await waitFor(() => expect(moves).toHaveLength(2));
  await waitFor(() => expect(input.querySelector('[data-outline-block="bread"]')?.getAttribute('data-outline-parent')).toBe(base.id));
  expect(moves[1]).toEqual({new_parent_id:base.id,sort_order:2,leave_reference:false});
  expect(body(input)).toBe('買い物\n牛乳\n卵\nパン\nバター');
  expect(input.querySelector<HTMLElement>('[data-outline-block="bread"]')?.style.paddingLeft).toBe('4.6em');
  expect(editorOf(input).state.selection.main.head).toBe(breadStart + 1);
});

test('折りたたみ中の親にTabすると末尾に入り、展開してカーソル位置を保つ',async () => {
  const shop:Doc = {...base,id:'shop',parent_id:base.id,title:'買い物',sort_order:1};
  const milk:Doc = {...base,id:'milk',parent_id:shop.id,title:'牛乳',sort_order:1};
  const egg:Doc = {...base,id:'egg',parent_id:shop.id,title:'卵',sort_order:2};
  const bread:Doc = {...base,id:'bread',parent_id:base.id,title:'パン',sort_order:2};
  const moves:Record<string,unknown>[] = [];
  mount((url,init) => {
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id)
      return reply(page(base,[shop,bread],{has_children_ids:[shop.id]}));
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === shop.id)
      return reply(page(shop,[milk,egg],{ancestors:[base]}));
    if (url.pathname === '/api/docs/nodes/bread/move' && init.method === 'POST') {
      const data = JSON.parse(String(init.body));
      moves.push(data);
      return reply({node:{...bread,parent_id:data.new_parent_id,sort_order:data.sort_order,updated_at:'v1'}});
    }
  });
  const input = await editLine(bread);
  expect(body(input)).toBe('買い物\nパン');
  select(input,editorOf(input).state.selection.main.head + 1);
  press(input,'Tab');
  await waitFor(() => expect(screen.getByRole('button',{name:'買い物の下を閉じる'})).toBeInTheDocument());
  expect(moves).toEqual([{new_parent_id:shop.id,sort_order:3,leave_reference:false}]);
  expect(body(input)).toBe('買い物\n牛乳\n卵\nパン');
  expect(input.querySelector('[data-outline-block="bread"]')?.getAttribute('data-outline-parent')).toBe(shop.id);
  expect(input).toHaveFocus();
  expect(editorOf(input).state.selection.main.head).toBe('買い物\n牛乳\n卵\n'.length + 1);
});

test('続きのページがある親へのTabは続きを読み込んでから末尾に置き、読み込み失敗時はエラーを出す',async () => {
  const shop:Doc = {...base,id:'shop',parent_id:base.id,title:'買い物',sort_order:1};
  const milk:Doc = {...base,id:'milk',parent_id:shop.id,title:'牛乳',sort_order:1};
  const egg:Doc = {...base,id:'egg',parent_id:shop.id,title:'卵',sort_order:2};
  const cheese:Doc = {...base,id:'cheese',parent_id:shop.id,title:'チーズ',sort_order:3};
  const bread:Doc = {...base,id:'bread',parent_id:base.id,title:'パン',sort_order:2};
  const cursors:(string|null)[] = [];
  const moves:Record<string,unknown>[] = [];
  mount((url,init) => {
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id)
      return reply(page(base,[shop,bread],{has_children_ids:[shop.id]}));
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === shop.id) {
      const cursor = url.searchParams.get('cursor');
      cursors.push(cursor);
      if (!cursor) return reply(page(shop,[milk,egg],{ancestors:[base],next_cursor:'p2'}));
      return reply(page(shop,[cheese],{ancestors:[base],next_cursor:null}));
    }
    if (url.pathname === '/api/docs/nodes/bread/move' && init.method === 'POST') {
      const data = JSON.parse(String(init.body));
      moves.push(data);
      return reply({node:{...bread,parent_id:data.new_parent_id,sort_order:data.sort_order,updated_at:'v1'}});
    }
  });
  const input = await editLine(bread);
  press(input,'Tab');
  await waitFor(() => expect(moves).toHaveLength(1));
  expect(cursors).toEqual([null,'p2']);
  expect(moves[0]).toEqual({new_parent_id:shop.id,sort_order:4,leave_reference:false});
  expect(body(input)).toBe('買い物\n牛乳\n卵\nチーズ\nパン');
});

test('続きのページを読み込みきれない親へのTabは移動せずエラーを表示する',async () => {
  const shop:Doc = {...base,id:'shop',parent_id:base.id,title:'買い物',sort_order:1};
  const milk:Doc = {...base,id:'milk',parent_id:shop.id,title:'牛乳',sort_order:1};
  const bread:Doc = {...base,id:'bread',parent_id:base.id,title:'パン',sort_order:2};
  const {mock} = mount((url) => {
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id)
      return reply(page(base,[shop,bread],{has_children_ids:[shop.id]}));
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === shop.id) {
      if (!url.searchParams.get('cursor')) return reply(page(shop,[milk],{ancestors:[base],next_cursor:'p2'}));
      return reply({detail:'server error'},500);
    }
  });
  const input = await editLine(bread);
  press(input,'Tab');
  expect(await screen.findByRole('alert')).toHaveTextContent('続きの段落を読み込んでから移動してください。');
  expect(writeCalls(mock)).toHaveLength(0);
  expect(body(input)).toBe('買い物\nパン');
  expect(input.querySelector('[data-outline-block="bread"]')?.getAttribute('data-outline-parent')).toBe(base.id);
});

test('sort_orderが同じ兄弟がある時のupとdownは後ろの詰まった兄弟だけをずらして新しい版を木へ反映する',async () => {
  const store = new Map<string,Doc>([
    ['a',{...base,id:'a',parent_id:base.id,title:'行A',sort_order:1,updated_at:'a0'}],
    ['b',{...base,id:'b',parent_id:base.id,title:'行B',sort_order:1,updated_at:'b0'}],
    ['c',{...base,id:'c',parent_id:base.id,title:'行C',sort_order:1,updated_at:'c0'}],
    ['d',{...base,id:'d',parent_id:base.id,title:'行D',sort_order:2,updated_at:'d0'}],
  ]);
  const patches:{id:string;body:Record<string,unknown>;version:string|null}[] = [];
  rows([...store.values()],(url,init) => {
    if (init.method !== 'PATCH') return;
    const id = url.pathname.split('/').at(-1)!;
    const data = JSON.parse(String(init.body));
    const version = new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At');
    patches.push({id,body:data,version});
    const next = {...store.get(id)!,...data,updated_at:id + '-' + patches.length};
    store.set(id,next);
    return reply({node:next});
  });
  // up: 行Cを上に移動（行A(1)と行B(1)の間に入るため行Bだけをずらし、行D(2)は触らない）
  const input = await editLine(store.get('c')!);
  press(input,'ArrowUp',{ctrlKey:true,altKey:true});
  await waitFor(() => expect(body(input)).toBe('行A\n行C\n行B\n行D'));
  expect(patches.map(p => p.id)).toEqual(['b','c']);
  expect(patches[0]?.version).toBe('b0');
  expect(patches[1]?.version).toBe('c0');
  expect(store.get('a')!.sort_order!).toBeLessThan(store.get('c')!.sort_order!);
  expect(store.get('c')!.sort_order!).toBeLessThan(store.get('b')!.sort_order!);
  expect(store.get('b')!.sort_order!).toBeLessThan(store.get('d')!.sort_order!);
  // ずらした行Bを続けて編集すると、ずらし後のupdated_atが送られる
  const bField = await editLine(store.get('b')!);
  write(bField,'行B改');
  press(bField,'s',{ctrlKey:true});
  await waitFor(() => expect(patches).toHaveLength(3));
  expect(patches[2]).toEqual({id:'b',body:{title:'行B改'},version:'b-1'});
});

test('sort_orderが同じ兄弟がある時のdownは詰まった後続兄弟だけをずらして移動する',async () => {
  const store = new Map<string,Doc>([
    ['a',{...base,id:'a',parent_id:base.id,title:'行A',sort_order:1,updated_at:'a0'}],
    ['b',{...base,id:'b',parent_id:base.id,title:'行B',sort_order:1,updated_at:'b0'}],
    ['c',{...base,id:'c',parent_id:base.id,title:'行C',sort_order:1,updated_at:'c0'}],
    ['d',{...base,id:'d',parent_id:base.id,title:'行D',sort_order:2,updated_at:'d0'}],
  ]);
  const patches:{id:string;body:Record<string,unknown>}[] = [];
  rows([...store.values()],(url,init) => {
    if (init.method !== 'PATCH') return;
    const id = url.pathname.split('/').at(-1)!;
    const data = JSON.parse(String(init.body));
    patches.push({id,body:data});
    const next = {...store.get(id)!,...data,updated_at:id + '-' + patches.length};
    store.set(id,next);
    return reply({node:next});
  });
  const input = await editLine(store.get('a')!);
  press(input,'ArrowDown',{ctrlKey:true,altKey:true});
  await waitFor(() => expect(body(input)).toBe('行B\n行A\n行C\n行D'));
  expect(patches.map(p => p.id)).toEqual(['c','a']);
  expect(store.get('b')!.sort_order!).toBeLessThan(store.get('a')!.sort_order!);
  expect(store.get('a')!.sort_order!).toBeLessThan(store.get('c')!.sort_order!);
  expect(store.get('c')!.sort_order!).toBeLessThan(store.get('d')!.sort_order!);
});

test('sort_orderが同じ兄弟がある時のindentとoutdentが成功し、ずらした兄弟の版を木へ反映する',async () => {
  const a:Doc = {...base,id:'a',parent_id:base.id,title:'親A',sort_order:1,updated_at:'a0'};
  const c1:Doc = {...base,id:'c1',parent_id:a.id,title:'子1',sort_order:1,updated_at:'c1-0'};
  const c2:Doc = {...base,id:'c2',parent_id:a.id,title:'子2',sort_order:1,updated_at:'c2-0'};
  const store = new Map<string,Doc>([
    ['a',a],
    ['b',{...base,id:'b',parent_id:base.id,title:'行B',sort_order:1,updated_at:'b0'}],
    ['c',{...base,id:'c',parent_id:base.id,title:'行C',sort_order:1,updated_at:'c0'}],
    ['d',{...base,id:'d',parent_id:base.id,title:'行D',sort_order:2,updated_at:'d0'}],
  ]);
  const calls:{method:string;id:string;body:Record<string,unknown>;version:string|null}[] = [];
  mount((url,init) => {
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id)
      return reply(page(base,[store.get('a')!,store.get('b')!,store.get('c')!,store.get('d')!],{has_children_ids:[a.id]}));
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === a.id)
      return reply(page(a,[c1,c2],{ancestors:[base]}));
    const match = /^\/api\/docs\/nodes\/([^/]+)(\/move)?$/.exec(url.pathname);
    if (match && (init.method === 'PATCH' || init.method === 'POST')) {
      const id = match[1]!;
      const data = JSON.parse(String(init.body));
      const version = new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At');
      calls.push({method:init.method,id,body:data,version});
      const prev = store.get(id)!;
      const next = {...prev,...data,parent_id:data.new_parent_id ?? prev.parent_id,updated_at:id + '-' + calls.length};
      store.set(id,next);
      return reply({node:next});
    }
  });
  // indent: 親Aの子が同じsort_order(1,1)でも末尾(2)に入る
  const input = await editLine(store.get('b')!);
  press(input,'Tab');
  await waitFor(() => expect(input.querySelector('[data-outline-block="b"]')?.getAttribute('data-outline-parent')).toBe(a.id));
  expect(body(input)).toBe('親A\n子1\n子2\n行B\n行C\n行D');
  expect(calls[0]).toEqual({method:'POST',id:'b',body:{new_parent_id:a.id,sort_order:2,leave_reference:false},version:'b0'});
  // outdent: 親A(1)と行C(1)の間へ戻す時に行Cだけをずらして移動する（行D(2)は触らない）
  press(input,'Tab',{shiftKey:true});
  await waitFor(() => expect(input.querySelector('[data-outline-block="b"]')?.getAttribute('data-outline-parent')).toBe(base.id));
  expect(calls.slice(1).map(call => [call.method,call.id])).toEqual([['PATCH','c'],['POST','b']]);
  expect(store.get('a')!.sort_order!).toBeLessThan(store.get('b')!.sort_order!);
  expect(store.get('b')!.sort_order!).toBeLessThan(store.get('c')!.sort_order!);
  expect(store.get('c')!.sort_order!).toBeLessThan(store.get('d')!.sort_order!);
  // ずらした行Cの新しいupdated_atが木へ反映されている
  const cField = await editLine(store.get('c')!);
  write(cField,'行C改');
  press(cField,'s',{ctrlKey:true});
  await waitFor(() => expect(calls).toHaveLength(4));
  expect(calls[3]).toEqual({method:'PATCH',id:'c',body:{title:'行C改'},version:'c-2'});
});

test('兄弟のsort_orderをずらす途中で失敗した場合は移動を中止し、既存の失敗扱いでエラー表示する',async () => {
  const store = new Map<string,Doc>([
    ['a',{...base,id:'a',parent_id:base.id,title:'行A',sort_order:1,updated_at:'a0'}],
    ['b',{...base,id:'b',parent_id:base.id,title:'行B',sort_order:1,updated_at:'b0'}],
    ['c',{...base,id:'c',parent_id:base.id,title:'行C',sort_order:1,updated_at:'c0'}],
    ['d',{...base,id:'d',parent_id:base.id,title:'行D',sort_order:1,updated_at:'d0'}],
    ['e',{...base,id:'e',parent_id:base.id,title:'行E',sort_order:2,updated_at:'e0'}],
  ]);
  const patches:{id:string;body:Record<string,unknown>;version:string|null}[] = [];
  rows([...store.values()],(url,init) => {
    if (init.method !== 'PATCH') return;
    const id = url.pathname.split('/').at(-1)!;
    const data = JSON.parse(String(init.body));
    const version = new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At');
    patches.push({id,body:data,version});
    if (id === 'c') return reply({detail:'conflict'},409);
    const next = {...store.get(id)!,...data,updated_at:id + '-' + patches.length};
    store.set(id,next);
    return reply({node:next});
  });
  const input = await editLine(store.get('a')!);
  press(input,'ArrowDown',{ctrlKey:true,altKey:true});
  expect(await screen.findByRole('alert')).toHaveTextContent('別の編集');
  // 後ろから順にずらして行Cで失敗するため、行Aは移動しない
  expect(patches.map(p => p.id)).toEqual(['d','c']);
  expect(body(input)).toBe('行A\n行B\n行C\n行D\n行E');
  // 既に成功した行Dの新しいupdated_atは木へ反映済み
  const dField = await editLine(store.get('d')!);
  write(dField,'行D改');
  press(dField,'s',{ctrlKey:true});
  await waitFor(() => expect(patches).toHaveLength(3));
  expect(patches[2]).toEqual({id:'d',body:{title:'行D改'},version:'d-1'});
});

test('コードのEnterは段落を分割せず、Ctrl+Sはタブや末尾空白・出典を保持する',async () => {
  const {mock} = rows([code],(url,init) => {
    if (url.pathname.endsWith('/example')) return reply({node:{...code,...JSON.parse(String(init.body))}});
  });
  const input = await editLine(code);
  const view=editorOf(input);
  view.dispatch({changes:{from:0,to:view.state.doc.length,insert:'\n\tコード  '},selection:{anchor:7}});
  press(input,'Enter');
  expect(mock).toHaveBeenCalledTimes(4);
  press(input,'s',{ctrlKey:true});
  await waitFor(()=>expect(mock.mock.calls).toHaveLength(5));
  expect(body(input)).toBe('\n\tコード  \n');
  expect(JSON.parse(String(mock.mock.calls[4]?.[1]?.body))).toEqual({body_json:{...code.body_json,content:'\n\tコード  \n'}});
});

test('Ctrl+Bは文字装飾し、Ctrl+Kは本文を変えずにグローバルへ抜け、参照は実在IDを選択して挿入する',async () => {
  const {mock}=rows([alpha],url => url.pathname === '/api/docs/search' ? reply({results:[{id:'ref',title:'移行先'}]}) : undefined);
  const input = await editLine(alpha);
  select(input,0,2);
  press(input,'b',{ctrlKey:true});
  expect(body(input)).toBe('**資料**整理');
  const view=editorOf(input);
  expect(view.state.selection.main.from).toBe(2);
  expect(view.state.selection.main.to).toBe(4);
  select(input,6,8);
  const seen:KeyboardEvent[]=[];
  const listener=(event:KeyboardEvent)=>seen.push(event);
  window.addEventListener('keydown',listener);
  try {
    expect(fireEvent.keyDown(input,{key:'k',ctrlKey:true})).toBe(true);
  } finally {
    window.removeEventListener('keydown',listener);
  }
  flush();
  expect(seen).toHaveLength(1);
  expect(seen[0]?.defaultPrevented).toBe(false);
  expect(body(input)).toBe('**資料**整理');
  select(input,0,view.state.doc.length);
  press(input,'k',{ctrlKey:true,shiftKey:true});
  type(screen.getByLabelText('参照するページを検索'),'移行');
  const match = await screen.findByRole('button',{name:'移行先'});
  match.focus();
  fireEvent.click(match);
  flush();
  expect(body(input)).toBe('[[node:ref|移行先]]');
  expect(input).toHaveFocus();
  expect(mock.mock.calls.some(([,options]) => options?.method === 'PATCH')).toBe(false);
});

test('右クリックのUは1回で複製し、右パネルは入力元のページを保持する',async () => {
  const {artifact} = await captureArtifact(async () => {
    const {mock} = rows([alpha,beta],(url,init) => {
      if (url.pathname.endsWith('/alpha/duplicate')) {
        const body = JSON.parse(String(init.body));
        return reply({created:{...alpha,id:body.new_id,title:'資料整理 copy',sort_order:1.5},reordered:[]});
      }
      if (url.searchParams.get('parent_id') === 'alpha') return reply(page(alpha,[{...beta,parent_id:alpha.id,id:'child',title:'下の階層'}]));
    });
    await screen.findByText('資料整理');
    fireEvent.contextMenu(screen.getByText('資料整理'));
    flush();
    const dialog = screen.getByRole('dialog',{name:'段落の操作'});
    press(dialog,'u');
    press(dialog,'u',{repeat:true});
    await screen.findByText('資料整理 copy');
    expect(writeCalls(mock).filter(([,init])=>init?.method==='POST')).toHaveLength(1);
    expect(screen.queryByRole('button',{name:'資料整理の操作'})).toBeNull();
    fireEvent.contextMenu(screen.getByText('資料整理'));
    flush();
    press(screen.getByRole('dialog'),'o');
    const preview = await screen.findByRole('complementary',{name:'右パネル'});
    await within(preview).findByText('下の階層');
    expect(screen.getByRole('heading',{name:base.title})).toBeInTheDocument();
    fireEvent.click(within(preview).getByRole('button',{name:'分割表示を閉じる'}));
    flush();
    expect(screen.queryByRole('dialog')).toBeNull();
  },{scenario:'docs-menu-copy-preview'});
  expectNoDiagnostics(artifact);
});

test('閲覧権限と管理ノードは右クリックでも変更不可',async () => {
  const {mock}=rows([{...alpha,permission:'read'}, {...beta,system_key:'project_mail:archived'}]);
  const label = await screen.findByText(alpha.title);
  expect(screen.queryByRole('button',{name:/直接編集/})).toBeNull();
  fireEvent.contextMenu(label);
  flush();
  const panel = screen.getByRole('dialog');
  expect(within(panel).queryByText('複製')).toBeNull();
  for (const key of ['u','d','m','t','g']) press(panel,key);
  expect(writeCalls(mock)).toHaveLength(0);
});

test('段落の編集中にインデントする場合は先に本文を確定し、取得した版で移動する',async () => {
  const {mock} = rows([alpha,beta],(url,init) => {
    if (url.pathname === '/api/docs/nodes/beta' && init.method === 'PATCH') return reply({node:{...beta,title:'修正',updated_at:'v2'}});
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === 'alpha') return reply(page(alpha,[]));
    if (url.pathname === '/api/docs/nodes/beta/move') return reply({node:{...beta,title:'修正',updated_at:'v3',parent_id:'alpha',sort_order:0}});
  });
  const input = await editLine(beta);
  write(input,'修正');
  press(input,'Tab');
  await screen.findByRole('button',{name:'資料整理の下を閉じる'});
  const edit=mock.mock.calls.find(([path])=>String(path).endsWith('/beta/move'));
  expect(new Headers(edit?.[1]?.headers).get('X-AoiTalk-Expected-Updated-At')).toBe('v2');
  expect(body(input)).toBe('資料整理\n修正');
});

test('サイドバーのOとSは独立した移動先を使い、Alt履歴に分割先を保持する', async () => {
  const {artifact}=await captureArtifact(async () => {
    const child = {...alpha,parent_id:target.id,title:'右側の段落'};
    const {mock} = rows([alpha,beta],(url,init) => {
      if (url.searchParams.get('parent_id') === target.id) return reply(page(target,[child]));
      if (url.pathname.endsWith('/alpha') && init.method === 'PATCH') return reply({node:{...child,title:'右側だけ編集'}});
    });
    await heading(base.title);
    const link = await screen.findByRole('link',{name:target.title});
    fireEvent.contextMenu(link);
    flush();
    press(screen.getByRole('dialog',{name:'ページの操作'}),'s');
    const panel = await screen.findByRole('complementary',{name:'右パネル'});
    await within(panel).findByText(child.title);
    expect(screen.getByRole('heading',{name:base.title})).toBeInTheDocument();
    const line = await editLine(child,panel);
    write(line,'右側だけ編集');
    press(line,'s',{ctrlKey:true});
    await within(panel).findByText('右側だけ編集');
    expect(mock.mock.calls.filter(([,init])=>init?.method === 'PATCH')).toHaveLength(1);
    fireEvent.contextMenu(link);
    flush();
    press(screen.getByRole('dialog',{name:'ページの操作'}),'o');
    await waitFor(() => expect(screen.queryByRole('heading',{name:base.title})).toBeNull());
    press(document.body,'ArrowLeft',{altKey:true});
    await heading(base.title);
    expect(screen.getByRole('complementary',{name:'右パネル'})).toBeVisible();
    press(document.body,'ArrowRight',{altKey:true});
    await waitFor(() => expect(screen.queryByRole('heading',{name:base.title})).toBeNull());
  },{scenario:'docs-panel-independent'});
  expectNoDiagnostics(artifact);
});

test('古い案件情報はサーバーが許可した場合のみKを表示し、キャンセル・失敗・部分成功を区別する',async () => {
  const obsolete = {...alpha,system_key:'project_information:duplicate:p',project_id:'p'};
  let permitted = false;
  const {mock} = rows([obsolete],(url,init) => {
    if (url.pathname === '/api/projects/p/information/cleanup') {
      if (init.method === 'POST') return reply({cleaned:true,archived_node_ids:['alpha'],task_binding_error:'再確認してください。'});
      return reply({can_cleanup:permitted});
    }
  });
  await screen.findByText(alpha.title);
  fireEvent.contextMenu(screen.getByText(alpha.title));
  flush();
  const menu = screen.getByRole('dialog');
  await waitFor(() => expect(mock).toHaveBeenCalledTimes(5));
  expect(within(menu).queryByText('staleをクリーンアップ')).toBeNull();
  press(menu,'k');
  expect(writeCalls(mock).some(([,init])=>init?.method==='POST')).toBe(false);
  fireEvent(menu,new Event('cancel',{cancelable:true}));
  flush();
  permitted = true;
  fireEvent.contextMenu(screen.getByText(alpha.title));
  const key = await screen.findByText('staleをクリーンアップ');
  const confirm = vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  press(key,'k');
  expect(writeCalls(mock).some(([,init])=>init?.method==='POST')).toBe(false);
  press(key,'k');
  await screen.findByText(/タスクの連携解除に失敗/);
  expect(confirm).toHaveBeenCalledTimes(2);
  const posts = writeCalls(mock).filter(([,opts])=>opts?.method === 'POST');
  expect(posts).toHaveLength(1);
  expect(JSON.parse(String(posts[0]?.[1]?.body))).toEqual({node_id:'alpha',cascade:true,expected_updated_at:alpha.updated_at});
});

test('ピン留めとチェックは原文を変更せず表示だけを版照合して送信する', async () => {
  const {mock}=rows([alpha],(url,init) => {
    if (url.pathname.endsWith('/presentation')) {
      const node = url.pathname.includes('/alpha/') ? alpha : base;
      const data = JSON.parse(String(init.body));
      return reply({node:{...node,display_props:data,updated_at:'v2'}});
    }
  });
  await screen.findByText(alpha.title);
  fireEvent.contextMenu(screen.getByRole('link',{name:base.title}));
  flush();
  press(screen.getByRole('dialog'),'p');
  await screen.findByText('固定');
  fireEvent.contextMenu(screen.getByText(alpha.title));
  flush();
  press(screen.getByRole('dialog'),'t');
  const check=await screen.findByRole('checkbox',{name:'資料整理 のチェック'});
  expect(check).not.toBeChecked();
  fireEvent.click(check);
  await waitFor(() => expect(screen.getByRole('checkbox',{name:'資料整理 のチェック'})).toBeChecked());
  expect(writeCalls(mock).filter(([,opts])=>opts?.method === 'POST').map(([,opts])=>JSON.parse(String(opts?.body)))).toEqual([
    {pinned_sidebar:true,expected_updated_at:base.updated_at},
    {show_checkbox:true,checked:false,expected_updated_at:alpha.updated_at},
    {show_checkbox:true,checked:true,expected_updated_at:'v2'},
  ]);
});

test('Ctrl+Rで対象を確認して一括置換し、元に戻す・やり直すを直近の版で行う',async () => {
  const {artifact}=await captureArtifact(async () => {
    const cases = [alpha,{...beta,title:'資料整理（追加）'}];
    const mutations: {id:string;title:string;expected_updated_at:string}[][]=[];
    rows([...cases,{...beta,id:'readonly',title:'別の資料',permission:'read'}],(url,init) => {
      if (url.pathname !== '/api/docs/outline/replace') return;
      const body = JSON.parse(String(init.body));
      mutations.push(body.rows);
      return reply({nodes:cases.map((row,index) => ({...row,title:body.rows[index].title,updated_at:'v'+mutations.length}))});
    });
    await screen.findByText('資料整理');
    press(document.body,'r',{ctrlKey:true});
    const panel=within(screen.getByRole('region',{name:'検索置換'}));
    type(panel.getByLabelText('検索'),'資料');
    type(panel.getByLabelText('置換'),'仕様');
    fireEvent.click(panel.getByRole('button',{name:'すべて置換'}));
    flush();
    expect(panel.getByText(/2件の段落を変更/)).toBeVisible();
    expect(mutations).toHaveLength(0);
    fireEvent.click(panel.getByRole('button',{name:'置換を確定'}));
    await screen.findByText('2件を置換しました。');
    expect(mutations[0]?.map(row=>row.title)).toEqual(['仕様整理','仕様整理（追加）']);
    fireEvent.click(panel.getByRole('button',{name:'検索を閉じる'}));
    flush();
    press(document.body,'z',{ctrlKey:true});
    await screen.findByText('2件を元に戻しました。');
    expect(mutations[1]?.map(row=>row.title)).toEqual(['資料整理','資料整理（追加）']);
    expect(mutations[1]?.map(row=>row.expected_updated_at)).toEqual(['v1','v1']);
    press(document.body,'y',{ctrlKey:true});
    await screen.findByText('2件をやり直しました。');
    expect(mutations[2]?.map(row=>row.expected_updated_at)).toEqual(['v2','v2']);
    expect(screen.getByText('別の資料')).toBeVisible();
  },{scenario:'outline-replace-undo-redo'});
  expectNoDiagnostics(artifact);
});

test('検索で展開した子の最後の一致を消しても、その後の保存が止まらない',async()=>{
  const child={...beta,parent_id:alpha.id,title:'探す語'};
  const edits:string[]=[];
  mount((url,init)=>{
    if(url.pathname==='/api/docs/browse'){
      const parent=url.searchParams.get('parent_id');
      if(parent===base.id)return reply(page(base,[alpha],{has_children_ids:[alpha.id]}));
      if(parent===alpha.id)return reply(page(alpha,[child],{ancestors:[base]}));
    }
    if(init.method==='PATCH' && url.pathname.startsWith('/api/docs/nodes/')){
      const node=url.pathname.endsWith('/beta') ? child : alpha;
      const title=JSON.parse(String(init.body)).title;
      edits.push(title);
      return reply({node:{...node,title,updated_at:'v'+edits.length}});
    }
  });
  await screen.findByText(alpha.title);
  press(document.body,'f',{ctrlKey:true});
  const field=within(screen.getByRole('region',{name:'ページ内検索'})).getByLabelText('検索');
  type(field,child.title);
  await screen.findByText('1 / 1');
  write(await editLine(child),'編集済み');
  press(field,'Escape');
  await waitFor(()=>expect(screen.queryByRole('region',{name:'ページ内検索'})).toBeNull());
  const next=await editLine(alpha);
  write(next,'次の編集');
  press(next,'f',{ctrlKey:true});
  await screen.findByRole('region',{name:'ページ内検索'});
  expect(edits).toEqual(['編集済み','次の編集']);
});

test('閲覧用のMarkdownページも題名と本文を分けて検索する',async()=>{
  const guide={...base,permission:'read' as const,body_json:{format:'doc_block',block_type:'markdown',content:'見本の本文'}};
  mount(url=>{
    if(url.pathname==='/api/docs/browse' && url.searchParams.get('parent_id')===base.id)return reply(page(guide,[]));
  });
  await screen.findByText(base.title,{selector:'h2'});
  fireEvent.click(button('ページ内検索'));
  const panel=within(await screen.findByRole('region',{name:'ページ内検索'}));
  const field=panel.getByLabelText('検索');
  type(field,base.title);
  await panel.findByText('1 / 1');
  expect(document.querySelector('h2.doc-match-current')).not.toBeNull();
  type(field,'本文');
  await panel.findByText('1 / 1');
  expect(document.querySelector('h2.doc-match-current')).toBeNull();
});

test('ページ検索は選択なしで折り畳みと次ページを巡回し、閉じると元の表示に戻る',async()=>{
  const first={...alpha,title:'VRAM と vram'};
  const nested={...beta,id:'nested',parent_id:first.id,title:'日本語 VRAM'};
  const sibling={...beta,id:'sibling',root_page_id:'sibling'};
  const {mock}=mount(url=>{
    if(url.pathname!=='/api/docs/browse')return;
    const parent=url.searchParams.get('parent_id');
    if(parent===base.id)return reply(url.searchParams.has('cursor')
      ? page(base,[{...beta,title:'追加 VRAM'}])
      : page(base,[first,sibling],{has_children_ids:[first.id,sibling.id],next_cursor:'next'}));
    if(parent===first.id)return reply(page(first,[nested],{ancestors:[base]}));
  });
  await screen.findByText(first.title);
  const trigger=button('ページ内検索');
  trigger.focus();
  fireEvent.click(trigger);
  flush();
  const panel=within(screen.getByRole('region',{name:'ページ内検索'}));
  const field=panel.getByLabelText('検索');
  type(field,base.title);
  await panel.findByText('1 / 1');
  expect(panel.queryByRole('button',{name:'次へ'})).toBeNull();
  expect(panel.queryByRole('button',{name:'前へ'})).toBeNull();
  expect(document.querySelector('h2.doc-match-current')).not.toBeNull();
  type(field,'VRAM');
  await panel.findByText('1 / 4');
  expect(field).toHaveFocus();
  expect(document.querySelector('.doc-match-current')?.textContent).toBe('VRAM');
  press(field,'Enter');
  expect(document.querySelector('.doc-match-current')?.textContent).toBe('vram');
  press(field,'Enter');
  expect(document.querySelector('[data-outline-block="nested"] .doc-match-current')).not.toBeNull();
  press(field,'Enter');
  expect(document.querySelector('[data-outline-block="beta"] .doc-match-current')).not.toBeNull();
  press(field,'r',{ctrlKey:true});
  expect(panel.getByLabelText('置換')).toBeVisible();
  expect(field).toHaveValue('VRAM');
  press(field,'f',{ctrlKey:true});
  expect(panel.queryByLabelText('置換')).toBeNull();
  type(field,'日本語');
  expect(panel.getByText('1 / 1')).toBeVisible();
  press(field,'Escape');
  expect(trigger).toHaveFocus();
  expect(document.querySelector('[data-outline-block="nested"], .doc-match-current, .doc-match')).toBeNull();
  expect(mock.mock.calls.some(([url])=>String(url).includes('parent_id=sibling'))).toBe(false);
  expect(writeCalls(mock)).toHaveLength(0);
});

test('追加読込の失敗は0件扱いせず、既読行を維持して再試行できる',async()=>{
  let retries=0;
  mount(url=>{
    if(url.pathname!=='/api/docs/browse' || url.searchParams.get('parent_id')!==base.id)return;
    if(!url.searchParams.has('cursor'))return reply(page(base,[alpha],{next_cursor:'next'}));
    return ++retries===1 ? reply({detail:'failed'},500) : reply(page(base,[beta]));
  });
  await screen.findByText(alpha.title);
  press(document.body,'f',{ctrlKey:true});
  const panel=within(screen.getByRole('region',{name:'ページ内検索'}));
  type(panel.getByLabelText('検索'),'未登録');
  await panel.findByText('未完了');
  expect(screen.getByText(alpha.title)).toBeVisible();
  expect(panel.queryByText('0 / 0')).toBeNull();
  fireEvent.click(panel.getByRole('button',{name:'再試行'}));
  await panel.findByText('0 / 0');
  expect(screen.getByText(beta.title)).toBeVisible();
});

test('Ctrl+Fと検索内Enterは記号を正規表現にせず、入力欄とIMEの操作を分離する', async () => {
  const {mock} = rows([{...alpha,title:'first [A] [a]'}]);
  await screen.findByText('first [A] [a]');
  press(document.body,'f',{ctrlKey:true,isComposing:true});
  expect(screen.queryByRole('region',{name:'ページ内検索'})).toBeNull();
  press(document.body,'f',{ctrlKey:true});
  const control = within(screen.getByRole('region',{name:'ページ内検索'}));
  const field = control.getByLabelText('検索');
  type(field,'[a]');
  expect(control.getByText('1 / 2')).toBeVisible();
  press(field,'Enter');
  expect(control.getByText('2 / 2')).toBeVisible();
  press(field,'Enter',{shiftKey:true});
  expect(control.getByText('1 / 2')).toBeVisible();
  press(field,'Escape');
  expect(screen.queryByRole('region',{name:'ページ内検索'})).toBeNull();
  expect(mock.mock.calls).toHaveLength(4);
});

test('エイリアスの空行と重複を除き、版を照合して保存する',async () => {
  let doc:Doc = {...base,aliases:['最初の名前']};
  const {mock} = mount((url,init) => {
    if (url.searchParams.get('parent_id') === base.id) return reply(page(doc,[]));
    if (url.pathname.endsWith('/presentation')) {
      doc = {...doc,aliases:JSON.parse(String(init.body)).aliases};
      return reply({node:doc});
    }
  });
  await heading(base.title);
  fireEvent.click(button('エイリアス 1'));
  const input = await screen.findByLabelText('検索用の別名');
  expect(input).toHaveValue('最初の名前');
  type(input,'設計資料\n設計資料, 旧名称\n\n  ');
  press(input,'Enter',{ctrlKey:true});
  await screen.findByRole('button',{name:'エイリアス 2'});
  const request = mock.mock.calls.find(([url]) => String(url).endsWith('/presentation'));
  expect(request?.[0]).toBe('/api/docs/nodes/guide/presentation');
  expect(JSON.parse(String(request?.[1]?.body))).toEqual({expected_updated_at:base.updated_at,aliases:['設計資料','旧名称']});
});

test('Docs検索はタグ候補を決定した時点で適用し、解除時に空の検索を送信しない',async()=>{
  const {mock}=mount(url=>url.pathname==='/api/docs/search' ? reply({results:[{id:'found',title:'打ち合わせの記録'}]}) : undefined);
  await heading(base.title);
  fireEvent.click(button('検索するタグ'));flush();
  fireEvent.click(screen.getByRole('option',{name:'記録'}));flush();
  await screen.findByText('打ち合わせの記録');
  fireEvent.click(button('検索するタグ'));flush();
  fireEvent.click(screen.getByRole('option',{name:'すべてのタグ'}));flush();
  expect(screen.queryByText('打ち合わせの記録')).toBeNull();
  const searches=mock.mock.calls.filter(([url])=>String(url).includes('/api/docs/search?'));
  expect(searches).toHaveLength(1);
  expect(new URL(String(searches[0]![0]),location.origin).searchParams.get('tag')).toBe('記録');
});

test('Docs検索は文字を消すと即座に通常表示へ戻り、解除ボタンはない',async()=>{
  const {mock}=mount(url=>url.pathname==='/api/docs/search'
    ? reply({results:[{id:'found',title:url.searchParams.get('q')?'文字の一致':'タグの一致'}]}) : undefined);
  await heading(base.title);
  const input=screen.getByLabelText('Docsを検索',{selector:'input'});
  type(input,'会議');
  fireEvent.click(button('検索'));flush();
  await screen.findByText('文字の一致');
  expect(screen.queryByRole('button',{name:'解除'})).toBeNull();
  type(input,'');
  expect(screen.queryByText('文字の一致')).toBeNull();
  expect(screen.queryByText(/検索結果/)).toBeNull();
  // Tag chosen: emptying the text re-applies the tag alone, keeping the tag.
  type(input,'会議');
  fireEvent.click(button('検索するタグ'));flush();
  fireEvent.click(screen.getByRole('option',{name:'記録'}));flush();
  await screen.findByText('文字の一致');
  type(input,'');
  await screen.findByText('タグの一致');
  const searches=mock.mock.calls.filter(([url])=>String(url).includes('/api/docs/search?'))
    .map(([url])=>new URL(String(url),location.origin).searchParams);
  expect(searches.at(-1)?.get('q') ?? '').toBe('');
  expect(searches.at(-1)?.get('tag')).toBe('記録');
});

test('Ctrl+Shift+D・日付移動はフォームやIMEの操作を奪わず既存の日付に復帰できる',async () => {
  const day = {...base,id:'date',node_type:'day',day_date:'2026-12-31',title:'年末'};
  const next = {...day,id:'next',day_date:'2027-01-01',title:'元日'};
  const {mock} = mount(url => {
    if (url.searchParams.get('parent_id') === day.id) return reply(page(day,[]));
    if (url.searchParams.get('parent_id') === next.id) return reply(page(next,[]));
    if (url.pathname === '/api/docs/today') return reply({node:url.searchParams.has('date') ? next : day});
  },{section:'docs',id:day.id});
  await heading(day.title);
  const input = screen.getByLabelText('Docsを検索',{selector:'input'});
  expect(fireEvent.keyDown(input,{key:'ArrowLeft',altKey:true})).toBe(true);
  press(document.body,'ArrowRight',{ctrlKey:true,altKey:true,isComposing:true});
  expect(mock.mock.calls).toHaveLength(4);
  press(document.body,'ArrowRight',{ctrlKey:true,altKey:true});
  await heading(next.title);
  expect(mock.mock.calls.some(([url]) => String(url).endsWith('/today?date=2027-01-01'))).toBe(true);
  press(document.body,'D',{ctrlKey:true,shiftKey:true});
  await heading(day.title);
});

test('インライン記法をHTMLとして実行せず、危険なリンクを開けない',async () => {
  rows([{...alpha,title:'**太字** *斜体* [安全](https://example.org/) [危険](javascript:alert) <img src=x>'}]);
  const link = await screen.findByRole('link',{name:'安全'});
  expect(link).toHaveAttribute('rel','noreferrer noopener');
  expect(screen.queryByRole('link',{name:'危険'})).toBeNull();
  expect(screen.getByText('太字').tagName).toBe('STRONG');
  expect(screen.getByText('斜体').tagName).toBe('EM');
  expect(document.querySelector('article img:not(.cm-widgetBuffer)')).toBeNull();
});

test('本文は単一の編集面で短い行を挟んでも桁を維持し、Alt矢印で複数行へ一括入力する',async()=>{
  const initial=[{...alpha,title:'012345'}, {...beta,title:'x'}, {...beta,id:'gamma',title:'abcdef'}];
  const {mock}=rows(initial,(url,init)=>{
    if(url.pathname.endsWith('/outline/replace')){
      const {rows:patch}=JSON.parse(String(init.body)) as {rows:{id:string;title:string}[]};
      return reply({nodes:patch.map(p=>({...initial.find(n=>n.id===p.id),title:p.title,updated_at:'v2'}))});
    }
  });
  const field=await editLine(initial[0]!);
  const view=editorOf(field);
  expect(screen.getAllByRole('textbox',{name:'Docs 本文'})).toHaveLength(1);
  expect(screen.queryByText('段落を追加')).toBeNull();
  expect(screen.queryByRole('button',{name:'保存'})).toBeNull();
  select(field,4);
  press(field,'ArrowDown');
  expect(view.state.selection.main.head).toBe(8);
  press(field,'ArrowDown');
  expect(view.state.selection.main.head).toBe(13);
  press(field,'ArrowUp',{altKey:true});
  press(field,'ArrowUp',{altKey:true});
  expect(view.state.selection.ranges.map(r=>r.head)).toEqual([4,8,13]);
  view.dispatch(view.state.replaceSelection('!'));flush();
  expect(body(field)).toBe('0123!45\nx!\nabcd!ef');
  await waitFor(()=>expect(mock.mock.calls.some(([path])=>String(path).endsWith('/outline/replace'))).toBe(true));
  expect(writeCalls(mock).filter(([,init])=>init?.method==='POST')).toHaveLength(1);
  expect(view.state.selection.ranges).toHaveLength(3);
});

test('通常ドラッグ相当の行間選択と置換を同じ原稿に適用し、読み取り専用行は変更させない',async()=>{
  const {mock}=rows([alpha,beta,{...beta,id:'guard',title:'管理',permission:'read'}],url=>
    url.pathname.endsWith('/join')?reply({node:{...alpha,title:'資料作録',updated_at:'v2'},archived_id:'beta'}):undefined);
  const field=await editLine(alpha);
  const view=editorOf(field);
  select(field,2,6);
  expect(view.state.sliceDoc(2,6)).toBe('整理\n記');
  view.dispatch(view.state.replaceSelection('作'));flush();
  expect(body(field)).toBe('資料作録\n管理');
  await waitFor(()=>expect(mock.mock.calls.some(([path])=>String(path).endsWith('/join'))).toBe(true));
  view.dispatch({changes:{from:5,to:7,insert:'不可'}});flush();
  expect(body(field)).toBe('資料作録\n管理');
  expect(await screen.findByRole('alert')).toHaveTextContent('読み取り専用');
});

test('保存応答を待つ間の入力を失わず、直前の保存済み版で後続変更を保存する',async()=>{
  let finish!:(r:Response)=>void;
  const revisions:string[]=[];
  const {guards}=rows([alpha],(url,init)=>{
    if(!url.pathname.endsWith('/alpha'))return;
    revisions.push(new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At')!);
    if(revisions.length===1)return new Promise<Response>(resolve=>{finish=resolve;});
    return reply({node:{...alpha,title:'原稿B',updated_at:'v3'}});
  });
  const field=await editLine(alpha);
  write(field,'原稿A');
  press(field,'s',{ctrlKey:true});
  await waitFor(()=>expect(revisions).toEqual([alpha.updated_at]));
  write(field,'原稿B');
  finish(reply({node:{...alpha,title:'原稿A',updated_at:'v2'}}));
  await waitFor(()=>expect(guards.size).toBe(0));
  expect(revisions).toEqual([alpha.updated_at,'v2']);
  expect(body(field)).toBe('原稿B');
  expect(field).toHaveFocus();
});

test('空のページにそのまま入力し、明示的な追加操作なしに最初のノードを作る',async()=>{
  const {guards,mock}=rows([], (url,init)=>{
    if(url.pathname==='/api/docs/nodes' && init.method==='POST')return reply({node:{...alpha,...JSON.parse(String(init.body))}});
  });
  const field=await screen.findByRole('textbox',{name:'Docs 本文'});
  write(field,'最初の行');press(field,'s',{ctrlKey:true});
  await waitFor(()=>expect(guards.size).toBe(0));
  const created=mock.mock.calls.find(([path,init])=>String(path)==='/api/docs/nodes' && init?.method==='POST');
  expect(JSON.parse(String(created?.[1]?.body))).toMatchObject({parent_id:base.id,title:'最初の行'});
  expect(body(field)).toBe('最初の行');
});

test('コードページを直接開いた場合も同じエディタで原文と出典を維持する',async()=>{
  const {mock,guards}=mount((url,init)=>{
    if(url.pathname.endsWith('/browse')&&url.searchParams.get('parent_id')===code.id)return reply(page(code,[]));
    if(url.pathname.endsWith('/example')&&init.method==='PATCH')return reply({node:{...code,...JSON.parse(String(init.body)),updated_at:'v2'}});
  },{section:'docs',id:code.id});
  const field=await editLine(code);
  const view=editorOf(field);
  view.dispatch({changes:{from:0,to:view.state.doc.length,insert:'\n\tconst v = 2;  \n'}});flush();
  press(field,'s',{ctrlKey:true});
  await waitFor(()=>expect(guards.size).toBe(0));
  expect(JSON.parse(String(mock.mock.calls.at(-1)?.[1]?.body))).toEqual({body_json:{...code.body_json,content:'\n\tconst v = 2;  \n'}});
});

test('入力位置でページ補完を選び、本文からフォーカスを奪わず閉じる。古い検索は破棄する',async()=>{
  const stale=Promise.withResolvers<Response>();
  const {mock}=rows([alpha],url=>{
    if(url.pathname==='/api/docs/search')return url.searchParams.get('q')==='前'?stale.promise:
      reply({results:[{id:'ref',title:'参照資料'}]});
  });
  const field=await editLine(alpha);
  write(field,'資料整理 [[前');
  await waitFor(()=>expect(mock.mock.calls.some(([path])=>String(path).includes('search?'))).toBe(true));
  write(field,'資料整理 [[参照');
  await screen.findByRole('option',{name:/参照資料/});
  stale.resolve(reply({results:[{id:'old',title:'古い応答'}]}));
  expect(field).toHaveFocus();
  expect(screen.queryByRole('option',{name:/古い応答/})).toBeNull();
  press(field,'Enter');
  expect(body(field)).toBe('資料整理 [[node:ref|参照資料]]');
  expect(screen.queryByRole('listbox')).toBeNull();
  expect(mock.mock.calls.some(([,init])=>init?.method==='PATCH')).toBe(false);
});

test('タスク候補から完了済みを除外し、選択したIDをTabで挿入する',async()=>{
  const {mock}=rows([alpha],url=>url.pathname==='/api/tasks'?reply([
    {id:'done',title:'完了作業',status:'closed'},{id:'active',title:'会議準備',status:'open'},
  ]):undefined);
  const field=await editLine(alpha);
  write(field,'資料整理 @task 会議');
  await screen.findByRole('option',{name:/会議準備/});
  expect(screen.queryByRole('option',{name:/完了作業/})).toBeNull();
  press(field,'Tab');
  expect(body(field)).toBe('資料整理 [[task:active|会議準備]] ');
  expect(titleError(body(field))).toBe('');
  expect(writeCalls(mock).some(([,init])=>init?.method==='POST')).toBe(false);
});

test('タグとチェックボックスの補完は制御文字列を段落として保存しない',async()=>{
  const writes:unknown[]=[];
  rows([alpha],(url,init)=>{
    if(init.method!=='POST' || url.pathname.endsWith('/attachments/for-nodes'))return;
    const data=JSON.parse(String(init.body));
    writes.push(data);
    if(url.pathname.endsWith('/supertags'))return reply({ok:true});
    if(url.pathname.endsWith('/presentation'))return reply({node:{...alpha,display_props:data,updated_at:'v2'}});
  });
  const field=await editLine(alpha);
  write(field,'資料整理 #記');
  await screen.findByRole('option',{name:'#記録'});
  press(field,'Enter');
  await waitFor(()=>expect(writes).toEqual([{supertag_id:'t1'}]));
  expect(body(field)).toBe('資料整理');
  await waitFor(()=>expect(screen.queryByText('保存中…')).toBeNull());
  write(field,'資料整理 /checkbox');
  await screen.findByRole('option',{name:/チェックボックス/});
  press(field,'Enter');
  await waitFor(()=>expect(writes[1]).toEqual({expected_updated_at:alpha.updated_at,show_checkbox:true,checked:false}));
  expect(body(field)).toBe('資料整理');
});

test('スラッシュ補完から親の属性を選択し入力値だけ保存する',async()=>{
  const writes:unknown[]=[];
  rows([alpha],(url,init)=>{
    if(url.pathname==='/api/docs/nodes/guide')return reply({node:base,fields:[{id:'due',name:'期限',field_type:'date'}],
      field_values:[],supertags:[],supertag_fields:[],edges:[]});
    if(url.pathname==='/api/docs/nodes/guide/fields/due') {
      writes.push(JSON.parse(String(init.body)));
      expect(new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At')).toBe('absent');
      return reply({ok:true});
    }
  });
  const field=await editLine(alpha);
  write(field,'資料整理 /field');
  await screen.findByRole('option',{name:/^\/field\s*フィールド/});
  press(field,'Enter');
  await screen.findByRole('option',{name:/期限/});
  press(field,'Enter');
  const trigger=await screen.findByRole('button',{name:/^期限を変更/});
  fireEvent.click(trigger);flush();
  const value=screen.getByLabelText('期限');
  type(value,'2026-12-15');press(value,'Enter');
  fireEvent.click(screen.getByRole('button',{name:'属性を保存'}));flush();
  await waitFor(()=>expect(writes).toEqual([{value:'2026-12-15'}]));
  expect(body(field)).toBe('資料整理');
});

test('URL単独の貼付だけで選択肢を表示し、外部取得をせずリンクに変換する',async()=>{
  const {mock}=rows([alpha]);
  const field=await editLine(alpha);
  const url='https://example.test/doc';
  const view=editorOf(field);
  view.dispatch({changes:{from:0,to:view.state.doc.length,insert:url},selection:{anchor:url.length},userEvent:'input.paste'});
  flush();
  fireEvent.click(await screen.findByRole('option',{name:'タイトル付きリンク'}));flush();
  expect(body(field)).toBe('[example.test](https://example.test/doc)');
  expect(mock).toHaveBeenCalledTimes(4);
});

test('貼り付けたURLの後ろの全角の記号はリンクの外に残し、対の半角括弧はURLに含める',async()=>{
  rows([alpha]);
  const field=await editLine(alpha);
  const view=editorOf(field);
  const paste=(text:string)=>{
    view.dispatch({changes:{from:0,to:view.state.doc.length,insert:text},selection:{anchor:text.length},userEvent:'input.paste'});
    flush();
  };
  paste('https://example.test/doc）。');
  const option=await screen.findByRole('option',{name:'タイトル付きリンク'});
  expect(screen.queryByRole('option',{name:'ブックマークカード'})).toBeNull();
  fireEvent.click(option);flush();
  expect(body(field)).toBe('[example.test](https://example.test/doc)）。');
  paste('https://en.wikipedia.org/wiki/Mercury_(disambiguation)');
  await screen.findByRole('option',{name:'ブックマークカード'});
  fireEvent.click(screen.getByRole('option',{name:'タイトル付きリンク'}));flush();
  expect(body(field)).toBe('[en.wikipedia.org](https://en.wikipedia.org/wiki/Mercury_(disambiguation))');
  paste('資料 https://example.test/doc');
  expect(screen.queryByRole('listbox')).toBeNull();
});

test('本文のリンクは半角括弧を含むURLを開き、紛れた全角の記号の手前で切る',async()=>{
  const wiki='https://en.wikipedia.org/wiki/Mercury_(disambiguation)';
  rows([{...alpha,title:'（[水星]('+wiki+')）と[例](https://example.test/doc）)'}]);
  expect(await screen.findByRole('link',{name:'水星'})).toHaveAttribute('href',wiki);
  expect(screen.getByRole('link',{name:'例'})).toHaveAttribute('href','https://example.test/doc');
});

test('Markdown・コード本文では補完を開かず、編集中のIMEキーは横取りしない',async()=>{
  rows([code,alpha]);
  const input=await editLine(code);
  write(input,'[[資料');
  expect(screen.queryByRole('listbox')).toBeNull();
  const field=await editLine(alpha);
  write(field,'資料整理 /');
  await screen.findByRole('option',{name:/チェックボックス/});
  press(field,'Enter',{isComposing:true});
  expect(body(field)).toContain('資料整理 /');
  press(field,'Escape');
  expect(screen.queryByRole('listbox')).toBeNull();
});

test('行頭記号を入力中に処理し、見出し文字列と形式を別々に保存する',async()=>{
  let value=alpha;
  const writes:unknown[]=[];
  rows([alpha],(url,init)=>{
    if(url.pathname==='/api/docs/nodes/alpha' && init.method==='PATCH'){
      const data=JSON.parse(String(init.body));
      writes.push(data);
      value={...value,...data,updated_at:'v'+writes.length};
      return reply({node:value});
    }
  });
  const field=await editLine(alpha);
  write(field,'## 見出し');
  expect(body(field)).toBe('見出し');
  press(field,'s',{ctrlKey:true});
  await waitFor(()=>expect(writes).toEqual([{title:'見出し'},{body_json:{format:'doc_block',block_type:'heading_2'}}]));
});

test('属性候補を確定せず絞り込み、AI候補も明示保存するまで書き込まない',async()=>{
  const calls:string[]=[];
  rows([alpha],(url,init)=>{
    if(url.pathname==='/api/docs/nodes/alpha' || url.pathname==='/api/docs/nodes/guide')
      return reply({node:url.pathname.endsWith('alpha')?alpha:base,
        fields:[{id:'due',name:'期限',field_type:'date'},{id:'place',name:'場所',field_type:'text'}],
        field_values:[],supertags:[],supertag_fields:[],edges:[]});
    if((init.method==='POST'||init.method==='PUT') && !url.pathname.endsWith('/attachments/for-nodes'))calls.push(url.pathname);
    if(url.pathname==='/api/ai/docs/command')return reply({result:{fields:[{name:'期限',value:'2026-12-25'}]}});
    if(url.pathname.endsWith('/fields/due'))return reply({ok:true});
  });
  const field=await editLine(alpha);
  write(field,'資料整理 /field');
  await screen.findByText('/field');press(field,'Enter');
  await screen.findByRole('option',{name:/場所/});
  write(field,'資料整理 /field期');
  await screen.findByRole('option',{name:/期限/});
  expect(screen.queryByRole('option',{name:/場所/})).toBeNull();
  press(field,'Escape');
  write(field,'資料整理 /field ai');
  await screen.findByText('/field ai');press(field,'Enter');
  await screen.findByRole('option',{name:/2026-12-25/});press(field,'Enter');
  await screen.findByRole('button',{name:'期限を変更 2026/12/25'});
  expect(calls).toEqual(['/api/ai/docs/command']);
  fireEvent.click(screen.getByRole('button',{name:'属性を保存'}));flush();
  await waitFor(()=>expect(calls).toEqual(['/api/ai/docs/command','/api/docs/nodes/alpha/fields/due']));
});

test.each(['alias','move'])('入力行で /%s を開き、フォーカスを入力欄に置く',async command=>{
  rows([alpha],url=>url.pathname==='/api/docs/search'?reply({results:[target]}):undefined);
  const field=await editLine(alpha);
  write(field,'資料整理 /'+command);
  await screen.findByText('/'+command);
  press(field,'Enter');
  const panel=await screen.findByRole('dialog');
  expect(panel).toHaveAttribute('aria-modal','false');
  expect(panel.querySelector('textarea,input[type=search]')).toHaveFocus();
  if(command==='move')await within(panel).findByText(target.title);
  expect(body(field)).toBe('資料整理');
});

test('ブックマークでは生のURLを取得せず、確認済みの構造データからリンクカードを表示する',async()=>{
  const url='https://example.test/docs';
  const bookmark={url,title:'example.test',domain:'example.test',description:'',favicon:''};
  const tagged={...alpha,title:'example.test '+url,body_json:{bookmark}};
  const {mock}=rows([tagged]);
  const card=await screen.findByRole('link',{name:'ブックマークを開く example.test'});
  expect(card).toHaveAttribute('href',url);
  expect(card).toHaveAttribute('rel','noopener noreferrer');
  expect(mock).toHaveBeenCalledTimes(4);
});

test('未保存の見出しショートカットを取り消した後で通常の段落を書いても見出しにならない',async()=>{
  const writes:unknown[]=[];
  rows([alpha],(url,init)=>{
    if(url.pathname==='/api/docs/nodes/alpha' && init.method==='PATCH'){
      const data=JSON.parse(String(init.body));writes.push(data);
      return reply({node:{...alpha,...data,updated_at:'v1'}});
    }
  });
  const field=await editLine(alpha);
  write(field,'## 見出し');
  expect(undo(editorOf(field))).toBe(true);flush();
  expect(body(field)).toBe(alpha.title);
  write(field,'通常の行');
  press(field,'s',{ctrlKey:true});
  await waitFor(()=>expect(screen.queryByText('保存中…')).toBeNull());
  expect(writes).toEqual([{title:'通常の行'}]);
});

test('ページタイトルで変換中は確定せず、Enterで表示版を一度だけ保存して本文へ移る',async()=>{
  const writes:unknown[]=[];
  const {guards}=rows([alpha],(url,init)=>{
    if(url.pathname==='/api/docs/nodes/guide' && init.method==='PATCH'){
      writes.push(JSON.parse(String(init.body)));
      expect(new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At')).toBe(base.updated_at);
      return reply({node:{...base,title:'設計資料',updated_at:'v2'}});
    }
  });
  const input=await screen.findByLabelText('ページタイトル');
  const body=await screen.findByRole('textbox',{name:'Docs 本文'});
  input.focus();type(input,'設計資料');
  press(input,'Enter',{isComposing:true});
  expect(writes).toHaveLength(0);
  press(input,'Enter');
  expect(body).toHaveFocus();
  await heading('設計資料');
  expect(writes).toEqual([{title:'設計資料'}]);
  await waitFor(()=>expect(guards.size).toBe(0));
  input.focus();press(input,'ArrowDown');
  expect(body).toHaveFocus();
  expect(writes).toHaveLength(1);
});

test('タイトル末尾からタグへ移動し、Escでタイトル末尾に戻る',async()=>{
  rows([alpha],url=>url.pathname==='/api/docs/nodes/guide'?reply({
    node:base,fields:[],field_values:[],supertag_fields:[],edges:[],
    supertags:[{id:'t1',name:'記録'},{id:'t2',name:'会議'}],
  }):undefined);
  const input=await screen.findByLabelText('ページタイトル') as HTMLInputElement;
  input.focus();input.setSelectionRange(input.value.length,input.value.length);
  const first=await screen.findByRole('button',{name:'#記録'});
  press(input,'ArrowRight');
  expect(first).toHaveFocus();
  press(first,'ArrowRight');
  const next=screen.getByRole('button',{name:'#会議'});
  expect(next).toHaveFocus();
  press(next,'Escape');
  expect(input).toHaveFocus();
  expect(input.selectionStart).toBe(input.value.length);
});

test('ベンチマークページはタブなしで表とグラフが本文最上部に出る',async()=>{
  const bench={...base,id:'bench',title:'ローカルLLMベンチマーク',display_props:{supertag_app:'model_benchmark'}};
  const section={...base,id:'records-section',parent_id:'bench',title:'計測レコード'};
  const note={...base,id:'note',parent_id:'bench',title:'条件・環境・所見'};
  const record=(id:string,title:string,model:string,speed:number)=>({...base,id,parent_id:'records-section',title,
    fields:[],model,speed});
  const records=[record('r1','Basalt Run1','Basalt',500),record('r2','Basalt Run2','Basalt',600),record('r3','Glimmer','Glimmer',250)];
  const fields=[
    {id:'f-model',name:'モデル名',field_type:'text',system_key:'model_benchmark_model_name',sort_order:0},
    {id:'f-speed',name:'生成速度 (tok/s)',field_type:'number',system_key:'model_benchmark_tokens_per_second',sort_order:1},
    {id:'f-vram',name:'VRAM使用量 (GB)',field_type:'number',system_key:'model_benchmark_vram_gb',sort_order:2},
  ];
  mount(url=>{
    if(url.pathname==='/api/docs/browse' && !url.searchParams.get('parent_id'))
      return reply(page(null,[bench],{can_create_root:true,supertags:[{
        id:'tag-bench',name:'モデルベンチマーク',system_key:'model_benchmark',pinned_field_ids:['f-model','f-speed'],
        config_json:{default_layout:'dashboard',amount_field_key:'model_benchmark_tokens_per_second',
          category_field_key:'model_benchmark_model_name',dashboard_aggregation:'average'},
      }]}));
    if(url.pathname==='/api/docs/browse' && url.searchParams.get('parent_id')==='bench')
      return reply(page(bench,[section,note],{has_children_ids:['records-section']}));
    if(url.pathname==='/api/docs/browse' && url.searchParams.get('parent_id')==='records-section')
      return reply(page(section,records,{ancestors:[bench]}));
    const found=records.find(item=>url.pathname==='/api/docs/nodes/'+item.id);
    if(found)return reply({node:found,fields,supertag_fields:[],edges:[],
      supertags:[{id:'tag-bench',name:'モデルベンチマーク',system_key:'model_benchmark'}],
      field_values:[
        {node_id:found.id,field_id:'f-model',value_text:found.model},
        {node_id:found.id,field_id:'f-speed',value_number:found.speed},
        {node_id:found.id,field_id:'f-vram',value_number:24},
      ]});
  },{section:'docs',id:'bench'});
  await heading('ローカルLLMベンチマーク');
  expect(screen.queryByRole('link',{name:'子ページ表'})).toBeNull();
  expect(screen.queryByRole('link',{name:'属性'})).toBeNull();
  expect(screen.getByRole('button',{name:'履歴'})).toBeVisible();
  const panel=await screen.findByTestId('docs-supertag-app-panel');
  await waitFor(()=>expect(panel).toHaveTextContent('モデルベンチマーク'));
  expect(panel).toHaveTextContent('生成速度 (tok/s)（モデル別平均）');
  expect(panel).toHaveTextContent('550');
  expect(panel).toHaveTextContent('Basalt Run2');
  expect(panel).toHaveTextContent('VRAM使用量 (GB)');
  await waitFor(()=>expect(document.body).not.toHaveTextContent('計測レコード\nBasalt'));
});

test('検索ノードはフィルタをEnterで適用し、検索結果のタイトルは再取得した版で更新する',async()=>{
  const opaque={include_archived:false};
  const meta={unit:'日'};
  const searchNode={...base,node_type:'search',query_json:{limit:50,and:[opaque,{text:'',exact:false},{field_id:'d456fa02-33c1-4683-9088-46d8fd83ec1f',op:'contains',meta,value:'未確定'}]}};
  const writes:unknown[]=[];
  const saved:{version:string|null;body:unknown}[]=[];
  const queries:string[]=[];
  mount((url,init)=>{
    if(url.pathname==='/api/docs/browse' && url.searchParams.get('parent_id')==='guide')
      return reply(page(searchNode,[]));
    if(url.pathname==='/api/docs/nodes/guide' && init.method==='PATCH') {
      const body=JSON.parse(String(init.body));
      saved.push({version:new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At'),body});
      return reply({node:{...searchNode,...body,updated_at:'q'+saved.length}});
    }
    if(url.pathname==='/api/docs/search'){
      queries.push(url.searchParams.get('q')??'');return reply({results:[alpha]});
    }
    if(url.pathname==='/api/docs/browse' && url.searchParams.get('parent_id')==='alpha')return reply(page(alpha,[]));
    if(url.pathname==='/api/docs/nodes/alpha' && init.method==='PATCH'){
      writes.push(JSON.parse(String(init.body)));
      return reply({node:{...alpha,title:'改訂版',updated_at:'v2'}});
    }
    if(url.pathname==='/api/docs/nodes/alpha')return reply({node:alpha,fields:[{id:'d456fa02-33c1-4683-9088-46d8fd83ec1f',name:'件名',field_type:'text'}],
      field_values:[{node_id:'alpha',field_id:'d456fa02-33c1-4683-9088-46d8fd83ec1f',value_text:'原稿'}],supertags:[],supertag_fields:[],edges:[]});
  });
  const filter=await screen.findByLabelText('テキストフィルタ');
  type(filter,'資料');press(filter,'Enter');
  await waitFor(()=>expect(queries.at(-1)).toBe('資料'));
  await screen.findByText('条件に合うページはありません。');
  const value=screen.getByLabelText('属性の値');
  type(value,'原稿');press(value,'Enter');
  await waitFor(()=>expect(saved).toEqual([
    {version:base.updated_at,body:{query_json:{limit:50,and:[opaque,{text:'資料',exact:false},{field_id:'d456fa02-33c1-4683-9088-46d8fd83ec1f',op:'contains',meta,value:'未確定'}]}}},
    {version:'q1',body:{query_json:{limit:50,and:[opaque,{text:'資料',exact:false},{field_id:'d456fa02-33c1-4683-9088-46d8fd83ec1f',op:'contains',meta,value:'原稿'}]}}},
  ]));
  const original=await screen.findByLabelText('Title 資料整理');
  original.focus();
  const editable=await waitFor(()=>{
    const target=screen.getByLabelText('Title 資料整理');
    expect(target).not.toHaveAttribute('readonly');
    return target;
  });
  editable.focus();type(editable,'改訂版');press(editable,'Enter');
  await waitFor(()=>expect(writes).toEqual([{title:'改訂版'}]));
  expect(await screen.findByLabelText('Title 改訂版')).toHaveValue('改訂版');
});

test('タグ条件を保存した検索ノードは開いた時点で属性を列にした表を表示する',async()=>{
  const searchNode={...base,node_type:'search',query_json:{and:[{tag:'tag1'}]}};
  mount(url=>{
    if(url.pathname==='/api/docs/browse' && url.searchParams.get('parent_id')==='guide')return reply(page(searchNode,[]));
    if(url.pathname==='/api/docs/search')return reply({results:[alpha]});
    if(url.pathname==='/api/docs/nodes/alpha')return reply({node:alpha,fields:[{id:'f1',name:'発行日',field_type:'text'}],
      field_values:[{node_id:'alpha',field_id:'f1',value_text:'2026/12/01'}],supertags:[],supertag_fields:[],edges:[]});
  });
  const table=await screen.findByRole('region',{name:'検索結果テーブル'});
  expect(await within(table).findByRole('columnheader',{name:'発行日'})).toBeVisible();
  expect(within(table).getByRole('cell',{name:'2026/12/01'})).toBeVisible();
  expect(within(table).queryByRole('button',{name:'属性で絞り込む'})).toBeNull();
  expect(within(table).getByLabelText('対象の属性')).toBeVisible();
  expect(within(table).queryByRole('button',{name:'解除'})).toBeNull();
});

test('タグ条件のない検索ノードは属性の取得をボタン操作まで待つ',async()=>{
  const searchNode={...base,node_type:'search',query_json:{and:[]}};
  const {mock}=mount(url=>{
    if(url.pathname==='/api/docs/browse' && url.searchParams.get('parent_id')==='guide')return reply(page(searchNode,[]));
    if(url.pathname==='/api/docs/search')return reply({results:[alpha]});
  });
  const table=await screen.findByRole('region',{name:'検索結果テーブル'});
  expect(await within(table).findByRole('button',{name:'属性で絞り込む'})).toBeVisible();
  expect(mock.mock.calls.some(([url])=>String(url).includes('/api/docs/nodes/alpha'))).toBe(false);
});

test('レコード用の新規テーブルは既存の定義APIへ一度だけ送信する',async()=>{
  const writes:unknown[]=[];
  rows([alpha],(url,init)=>{
    if(url.pathname==='/api/docs/tag-definitions'){
      const data=JSON.parse(String(init.body));
      writes.push(data);
      return reply({ok:true,entity:{...data,id:'table1'}});
    }
    if(url.pathname==='/api/docs/search')return reply({results:[]});
  });
  fireEvent.click(await screen.findByRole('button',{name:'レコード定義'}));flush();
  fireEvent.click(await screen.findByRole('button',{name:/新規テーブル/}));flush();
  const name=await screen.findByLabelText('テーブル名');
  expect(name).toHaveFocus();
  type(name,'申請台帳');fireEvent.submit(name.closest('form')!);
  await screen.findByRole('button',{name:'#申請台帳'});
  expect(writes).toEqual([{name:'申請台帳',definition_role:'record_schema',base_type:'record',icon:'table-2'}]);
});


test('属性は値のあるものと必須だけ表示し、未設定はトグルで展開する',async()=>{
  mount(url=>{
    if(url.pathname==='/api/docs/nodes/guide')return reply({
      node:base,
      fields:[
        {id:'when',name:'日時',field_type:'text',sort_order:1},
        {id:'cast',name:'登場人物',field_type:'text',sort_order:2},
        {id:'must',name:'確認者',field_type:'text',sort_order:3,required:true},
      ],
      field_values:[{field_id:'when',node_id:base.id,value_text:'2024/06/04'}],
      supertags:[{id:'t1',name:'記録'}],supertag_fields:[],edges:[],
    });
  });
  await heading(base.title);
  expect(await screen.findByText('2024/06/04')).toBeVisible();
  expect(screen.getByText('確認者（必須）')).toBeVisible();
  expect(screen.queryByText('登場人物')).toBeNull();
  expect(screen.getAllByText('未設定')).toHaveLength(1); // 必須の確認者だけ
  fireEvent.click(button('未設定の属性を表示（1）'));flush();
  expect(screen.getByText('登場人物')).toBeVisible();
  expect(button('登場人物を編集')).toBeVisible();
  fireEvent.click(button('未設定の属性を隠す'));flush();
  expect(screen.queryByText('登場人物')).toBeNull();
});

test('属性欄は上下で移動し、未変更のときは保存せず変更時だけ版付きで確定する',async()=>{
  const writes:unknown[]=[];
  mount((url,init)=>{
    if(url.pathname==='/api/docs/nodes/guide' && !init.method)return reply({
      node:base,fields:[{id:'first',name:'件名',field_type:'text'},{id:'second',name:'担当部署',field_type:'text'}],
      field_values:writes.length?[{field_id:'first',node_id:base.id,value_text:'確定',updated_at:'v2'}]:[],
      supertags:[],supertag_fields:[],edges:[],
    });
    if(url.pathname==='/api/docs/nodes/guide/fields/first') {
      expect(new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At')).toBe('absent');
      writes.push(JSON.parse(String(init.body)));
      return reply({ok:true});
    }
  });
  flush();
  fireEvent.click(await screen.findByRole('button',{name:'未設定の属性を表示（2）'}));flush();
  fireEvent.click(await screen.findByRole('button',{name:'件名を編集'}));flush();
  const first=await screen.findByLabelText('件名');
  expect(first).toHaveFocus();
  press(first,'ArrowDown',{isComposing:true});
  expect(first).toHaveFocus();
  press(first,'ArrowDown');
  const next=await screen.findByLabelText('担当部署');
  expect(next).toHaveFocus();
  press(next,'ArrowUp');
  expect(writes).toHaveLength(0);
  const original=await screen.findByLabelText('件名');
  type(original,'確定');press(original,'ArrowDown');
  await waitFor(()=>expect(writes).toEqual([{value:'確定'}]));
  expect(await screen.findByLabelText('担当部署')).toHaveFocus();
  press(screen.getByLabelText('担当部署'),'Escape');
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(writes).toHaveLength(1);
});

test('検索条件を無視する旧サーバーでは保存成功にせず、入力を保持する',async()=>{
  const searchNode={...base,node_type:'search',query_json:{and:[]}};
  mount((url,init)=>{
    if(url.pathname==='/api/docs/browse' && url.searchParams.get('parent_id')==='guide')return reply(page(searchNode,[]));
    if(url.pathname==='/api/docs/search')return reply({results:[]});
    if(url.pathname==='/api/docs/nodes/guide' && init.method==='PATCH')return reply({node:searchNode});
  });
  const filter=await screen.findByLabelText('テキストフィルタ');
  type(filter,'会議');press(filter,'Enter');
  expect(await screen.findByRole('alert')).toHaveTextContent('検索条件を保存できませんでした');
  expect(filter).toHaveValue('会議');
  expect(screen.queryByText('検索条件を保存しました。')).toBeNull();
});

test.each([{permission:'read' as const},{system_key:'protected-search'}])('閲覧のみ・管理下の検索条件は書き込まない %o',async flags=>{
  const searchNode={...base,...flags,node_type:'search',query_json:{and:[]}};
  const {mock}=mount(url=>{
    if(url.pathname==='/api/docs/browse' && url.searchParams.get('parent_id')==='guide')return reply(page(searchNode,[]));
    if(url.pathname==='/api/docs/search')return reply({results:[]});
  });
  const filter=await screen.findByLabelText('テキストフィルタ');
  type(filter,'会議');press(filter,'Enter');
  expect(filter).toHaveValue('会議');
  expect(mock.mock.calls.some(([,init])=>init?.method==='PATCH')).toBe(false);
});

test('検索のタグ、入力有無の変更は対象の句だけ差し替えて、拡張付きの句を消さない',()=>{
  const field='d456fa02-33c1-4683-9088-46d8fd83ec1f';
  const tag={tag:'tag1',include_descendants:true};
  const extra={field_id:field,op:'contains',value:'原稿',meta:{unit:'日'}};
  const old={and:[tag,extra,{text:'先頭'},{text:'残す'}],limit:60,sort:'updated_desc'};
  const filters=readFilters(old);
  const next=updateQuery(old,{...filters,text:'変更',tag:'tag2',op:'is_set'});
  expect(next).toEqual({...old,and:[{...tag,tag:'tag2'},{field_id:field,op:'is_set',meta:extra.meta},{text:'変更'},{text:'残す'}]});
  expect(()=>updateQuery(old,{...filters,tag:''})).toThrow('削除できません');
  expect(()=>updateQuery(old,{...filters,field:''})).toThrow('削除できません');
  expect(old.and[0]).toEqual(tag);
  expect(old.and[1]).toEqual(extra);
});

test.each(['> 引用','[x] 事項','## 本文'])('既存行の末尾入力で保存済みの行頭記号を消さない %s',async title=>{
  const literal={...alpha,title};
  const writes:unknown[]=[];
  rows([literal],(url,init)=>{
    if(url.pathname==='/api/docs/nodes/alpha' && init.method==='PATCH'){
      const data=JSON.parse(String(init.body));
      writes.push(data);
      return reply({node:{...literal,...data,updated_at:'v2'}});
    }
  });
  const field=await editLine(literal);
  const view=editorOf(field);
  view.dispatch({changes:{from:title.length,insert:'追記'},selection:{anchor:title.length+2},userEvent:'input.type'});
  flush();
  expect(body(field)).toBe(title+'追記');
  press(field,'s',{ctrlKey:true});
  await waitFor(()=>expect(writes).toEqual([{title:title+'追記'}]));
});

test('移動先は矢印とEnterで確認し、移動を確定するまで書き込まない',async()=>{
  const {mock}=mount(url=>url.pathname==='/api/docs/search'?reply({results:[hub,target]}):undefined);
  await heading('設計メモ');
  fireEvent.click(button('ページを移動'));
  const dialog=within(await screen.findByRole('dialog'));
  const field=dialog.getByRole('searchbox');
  type(field,'会議');
  submit('検索');
  await dialog.findByRole('button',{name:target.title});
  press(field,'ArrowDown',{isComposing:true});
  press(field,'ArrowUp');
  press(field,'Enter');
  expect(await dialog.findByRole('button',{name:'このページの下に移動'})).toBeVisible();
  expect(mock.mock.calls.some(([path])=>String(path).includes('parent_id=other'))).toBe(true);
  expect(writeCalls(mock).some(([,init])=>init?.method==='POST')).toBe(false);
});

test.each(['owner','read','read_only'] as const)('ページ自身の添付はセクションではなく本文フローにインライン表示し、削除は権限と応答IDを照合する %s',async role=>{
  const data=['a','b'].map(id=>({id,node_id:base.id,file_name:id+'.txt',size_bytes:10,media_kind:'file'}));
  const {mock}=mount((url,init)=>{
    if(url.pathname==='/api/docs/browse' && url.searchParams.get('parent_id')===base.id)
      return reply(page({...base,permission:role==='read'?'read':'owner',read_only:role==='read_only'},[alpha]));
    if(url.pathname==='/api/docs/nodes/guide')
      return reply({node:{...base,permission:role==='read'?'read':'owner',read_only:role==='read_only'},
        fields:[{id:'f1',name:'件名',field_type:'text'}],field_values:[],supertags:[],supertag_fields:[],edges:[]});
    if(url.pathname==='/api/docs/attachments/for-nodes')
      return reply({attachments:{[base.id]:data}});
    if(init.method==='DELETE')return reply({success:true,id:'b',node_id:'other'});
  });
  await heading('設計メモ');
  const a=await screen.findByRole('link',{name:/a\.txt/});
  expect(screen.getByRole('link',{name:/b\.txt/})).toBeVisible();
  // 上寄せの「添付ファイル」セクションは無い。ページ添付はOutline内のフローに出る
  expect(screen.queryByRole('region',{name:'添付ファイル'})).toBeNull();
  const outline=document.querySelector('[data-outline-root]')!;
  expect(outline.contains(a)).toBe(true);
  const follows=(before:Element,after:Element)=>!!(before.compareDocumentPosition(after)&Node.DOCUMENT_POSITION_FOLLOWING);
  const alphaLine=document.querySelector('[data-outline-block="alpha"]')!;
  expect(follows(a,alphaLine)).toBe(true);
  const deletes=()=>mock.mock.calls.filter(([,init])=>init?.method==='DELETE');
  if(role!=='owner'){
    expect(screen.queryByRole('button',{name:'b.txtを削除'})).toBeNull();
    return;
  }
  vi.spyOn(window,'confirm').mockReturnValue(true);
  fireEvent.click(button('b.txtを削除'));
  await screen.findByText(/添付ファイルを削除しました|削除できません|確認できません/);
  expect(deletes()).toHaveLength(1);
  expect(String(deletes()[0]?.[0])).toBe('/api/docs/attachments/b?node_id=guide');
});

test('行の添付画像はその行の下・次の行の前にインライン表示される',async()=>{
  const image={id:'img1',node_id:'alpha',file_name:'graph.png',mime_type:'image/png',size_bytes:99,media_kind:'image',alt_text:'グラフ'};
  const file={id:'doc1',node_id:'beta',file_name:'memo.pdf',mime_type:'application/pdf',size_bytes:12,media_kind:'file'};
  rows([alpha,beta],url=>{
    if(url.pathname==='/api/docs/attachments/for-nodes')
      return reply({attachments:{alpha:[image],beta:[file]}});
  });
  await heading('設計メモ');
  const img=await screen.findByRole('img',{name:'グラフ'});
  expect(img.getAttribute('src')).toContain('/api/docs/attachments/img1/thumbnail');
  const follows=(before:Element,after:Element)=>!!(before.compareDocumentPosition(after)&Node.DOCUMENT_POSITION_FOLLOWING);
  const alphaLine=document.querySelector('[data-outline-block="alpha"]')!;
  const betaLine=document.querySelector('[data-outline-block="beta"]')!;
  expect(follows(alphaLine,img)).toBe(true);
  expect(follows(img,betaLine)).toBe(true);
  const memo=screen.getByRole('link',{name:/memo\.pdf/});
  expect(follows(betaLine,memo)).toBe(true);
  expect(screen.queryByRole('region',{name:'添付ファイル'})).toBeNull();
});

test.each(['paste','drop'] as const)('画像の%sでその行のノードに添付され行の下に出る',async mode=>{
  const image={id:'img9',node_id:'alpha',file_name:'pasted.png',mime_type:'image/png',size_bytes:10,media_kind:'image',alt_text:'貼った画像'};
  let attached=false;
  const {mock}=rows([alpha,beta],(url,init)=>{
    if(url.pathname==='/api/docs/attachments/for-nodes')
      return reply({attachments:attached?{alpha:[image]}:{}});
    if(url.pathname==='/api/docs/ingest/uploads')
      return reply({uploads:[{upload_id:'up1'}]});
    if(url.pathname==='/api/docs/nodes/alpha/attachments' && init.method==='POST'){
      attached=true;
      return reply({attachment:image});
    }
  });
  const field=await editLine(alpha);
  const file=new File(['png'],'pasted.png',{type:'image/png'});
  if(mode==='paste'){
    fireEvent.paste(field,{clipboardData:{files:[file],getData:()=>'',types:['Files']}});
  }else{
    const betaLine=document.querySelector('[data-outline-block="beta"]')!;
    // ドロップ位置の行（beta）ではなく、まずalpha行へ落として対象行を確認する
    const alphaLine=document.querySelector('[data-outline-block="alpha"]')!;
    fireEvent.dragOver(alphaLine,{dataTransfer:{files:[file],types:['Files']}});
    expect(alphaLine.getAttribute('data-drop-target')).toBe('yes');
    expect(betaLine.getAttribute('data-drop-target')).toBeNull();
    fireEvent.drop(alphaLine,{dataTransfer:{files:[file],types:['Files']}});
  }
  const img=await screen.findByRole('img',{name:'貼った画像'});
  const follows=(before:Element,after:Element)=>!!(before.compareDocumentPosition(after)&Node.DOCUMENT_POSITION_FOLLOWING);
  expect(follows(document.querySelector('[data-outline-block="alpha"]')!,img)).toBe(true);
  expect(follows(img,document.querySelector('[data-outline-block="beta"]')!)).toBe(true);
  expect(mock.mock.calls.some(([path])=>String(path)==='/api/docs/nodes/alpha/attachments')).toBe(true);
  expect(body(field)).toBe(alpha.title+'\n'+beta.title);
});


test('段落のキーボード移動と埋込コードの編集開始はIME確定と区別する',async()=>{
  rows([alpha,code]);
  const first=await screen.findByRole('group',{name:alpha.title+'を編集'});
  const second=screen.getByRole('group',{name:code.title+'を編集'});
  first.focus();
  press(first,'ArrowDown',{isComposing:true});
  expect(first).toHaveFocus();
  press(first,'ArrowDown');
  expect(second).toHaveFocus();
  press(second,' ');
  const field=screen.getByLabelText('Docs 本文');
  expect(field).toHaveFocus();
  const view=editorOf(field);
  expect(view.state.selection.main.head).toBe(view.state.doc.length);
});


test('AI候補をEscで閉じるとコマンドを本文に残さず、属性の保存も行わない',async()=>{
  const {mock}=rows([alpha],url=>{
    if(url.pathname==='/api/docs/nodes/alpha')return reply({node:alpha,
      fields:[{id:'f1',name:'件名',field_type:'text'}],field_values:[],supertags:[],supertag_fields:[],edges:[]});
    if(url.pathname==='/api/ai/docs/command')return reply({result:{fields:[{name:'件名',value:'テスト'}]}});
  });
  const field=await editLine(alpha);
  write(field,alpha.title+' /field');
  write(field,alpha.title+' /field ');
  write(field,alpha.title+' /field a');
  write(field,alpha.title+' /field ai');
  await screen.findByRole('option',{name:/\/field ai/});
  press(field,'Enter');
  await screen.findByRole('option',{name:/テスト/});
  press(field,'Escape',{isComposing:true});
  expect(screen.getByRole('option',{name:/テスト/})).toBeVisible();
  press(field,'Escape');
  expect(body(field)).toBe(alpha.title);
  press(field,'s',{ctrlKey:true});
  expect(mock.mock.calls.filter(([,init])=>['PATCH','PUT'].includes(init?.method??''))).toHaveLength(0);
});

test('Docsの削除は確認ダイアログ経由で物理削除DELETE APIを呼び、アーカイブAPIを呼ばない',async()=>{
  let deleted = false;
  const {mock} = mount((url, init) => {
    if (url.pathname === '/api/docs/browse' && !url.searchParams.get('parent_id')) {
      return reply(page(null, deleted ? [target] : [base, target]));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id) {
      return reply(page(base, [alpha]));
    }
    if (url.pathname === '/api/docs/nodes/' + base.id && init.method === 'DELETE') {
      expect(new Headers(init.headers).get('X-AoiTalk-Expected-Updated-At')).toBe(base.updated_at);
      deleted = true;
      return reply({ ok: true, id: base.id, deleted_ids: [base.id, alpha.id] });
    }
  });
  await screen.findByText(alpha.title);
  expect(screen.queryByRole('button', { name: 'ページをアーカイブ' })).toBeNull();
  fireEvent.click(button('ページを削除'));
  flush();
  const dialog = await screen.findByRole('dialog');
  expect(within(dialog).getByRole('heading', { name: 'ページを完全に削除' })).toBeInTheDocument();
  expect(within(dialog).getByText(/元に戻せません/)).toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole('button', { name: '下のページも含めて完全に削除' }));
  flush();
  await screen.findByText('ページを削除しました。');
  expect(mock.mock.calls.some(([path, init]) => String(path) === '/api/docs/nodes/' + base.id && init?.method === 'DELETE')).toBe(true);
  expect(mock.mock.calls.some(([path]) => String(path).endsWith('/archive'))).toBe(false);
});

test('browse応答にattachmentsが同梱されていれば展開時にattachments/for-nodesを追加発行しない', async () => {
  const child = { ...alpha, id: 'child1', parent_id: alpha.id, title: '子ノード本文' };
  const file = { id: 'att1', node_id: child.id, file_name: 'spec.pdf', size_bytes: 128, media_kind: 'file' };
  const { mock } = mount((url) => {
    if (url.pathname === '/api/docs/browse' && !url.searchParams.get('parent_id')) {
      return reply(page(null, [base], { has_children_ids: [base.id], attachments: { [base.id]: [] } }));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id) {
      expect(url.searchParams.get('include_attachments')).toBe('1');
      expect(url.searchParams.get('limit')).toBe('80');
      return reply(page(base, [alpha], { has_children_ids: [alpha.id], attachments: { [base.id]: [], [alpha.id]: [] } }));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === alpha.id) {
      return reply(page(alpha, [child], { attachments: { [alpha.id]: [], [child.id]: [file] } }));
    }
  });
  await heading('設計メモ');
  fireEvent.click(button(alpha.title + 'の下を表示'));
  await screen.findByText('子ノード本文');
  const link = await screen.findByRole('link', { name: /spec\.pdf/ });
  expect(link).toBeVisible();
  expect(mock.mock.calls.some(([path]) => String(path).includes('/attachments/for-nodes'))).toBe(false);
});

test('展開クリック直後に親行の直下へインライン読み込み表示が出て、折りたたみ後の再展開は追加通信せず即時復帰する', async () => {
  const child = { ...alpha, id: 'child2', parent_id: alpha.id, title: '遅延到着の子' };
  const deferred = Promise.withResolvers<Response>();
  let childBrowseCalls = 0;
  mount((url) => {
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id) {
      return reply(page(base, [alpha], { has_children_ids: [alpha.id], attachments: { [base.id]: [], [alpha.id]: [] } }));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === alpha.id) {
      childBrowseCalls += 1;
      return deferred.promise;
    }
  });
  await heading('設計メモ');
  fireEvent.click(button(alpha.title + 'の下を表示'));
  flush();
  expect(button(alpha.title + 'の下を閉じる')).toHaveAttribute('aria-expanded', 'true');
  expect(document.querySelector('[data-inline-loading="alpha"]')).not.toBeNull();
  deferred.resolve(reply(page(alpha, [child], { attachments: { [alpha.id]: [], [child.id]: [] } })));
  await screen.findByText('遅延到着の子');
  expect(document.querySelector('[data-inline-loading="alpha"]')).toBeNull();
  expect(childBrowseCalls).toBe(1);

  // 折りたたみ→再展開はキャッシュヒットで追加通信なし
  fireEvent.click(button(alpha.title + 'の下を閉じる'));
  flush();
  expect(screen.queryByText('遅延到着の子')).toBeNull();
  fireEvent.click(button(alpha.title + 'の下を表示'));
  flush();
  expect(screen.getByText('遅延到着の子')).toBeVisible();
  expect(childBrowseCalls).toBe(1);
});

test('展開ボタンへのhover先読みがdebounce後に1回だけ走り、進行中のクリックと重複通信しない', async () => {
  const child = { ...alpha, id: 'child3', parent_id: alpha.id, title: '先読みの子' };
  const deferred = Promise.withResolvers<Response>();
  let childBrowseCalls = 0;
  mount((url) => {
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === base.id) {
      return reply(page(base, [alpha], { has_children_ids: [alpha.id], attachments: { [base.id]: [], [alpha.id]: [] } }));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === alpha.id) {
      childBrowseCalls += 1;
      return deferred.promise;
    }
  });
  await heading('設計メモ');
  const expandBtn = button(alpha.title + 'の下を表示');
  fireEvent.pointerEnter(expandBtn);
  await waitFor(() => expect(childBrowseCalls).toBe(1));
  // 先読み完了前にクリックしても追加リクエストを出さず、インライン読み込み表示に昇格する
  fireEvent.click(expandBtn);
  flush();
  expect(childBrowseCalls).toBe(1);
  expect(document.querySelector('[data-inline-loading="alpha"]')).not.toBeNull();
  deferred.resolve(reply(page(alpha, [child], { attachments: { [alpha.id]: [], [child.id]: [] } })));
  await screen.findByText('先読みの子');
  expect(childBrowseCalls).toBe(1);
});

test('直下の子レコードが同名Supertagと型付きフィールドを持つページ（アプリケーション台帳）は表形式で表示し、非レコード子は残す', async () => {
  const ledgerPage: Doc = { ...base, id: 'ledger-root', title: 'アプリケーション台帳', display_props: {} };
  const ruleChild: Doc = { ...base, id: 'rule-node', parent_id: 'ledger-root', title: '運用ルール・新規ポートの予約方法' };
  const rec1: Doc = { ...base, id: 'rec-3000', parent_id: 'ledger-root', title: 'TCP 03000｜41_AoiTalk｜FastAPI' };
  const rec2: Doc = { ...base, id: 'rec-16333', parent_id: 'ledger-root', title: 'TCP 16333｜41_AoiTalk｜Qdrant native' };
  const tag = {
    id: 'tag-app-ledger', name: 'アプリケーション台帳', system_key: null, pinned_field_ids: [],
    config_json: { default_layout: 'table', accent_color: '#0d9488', registry_root_id: 'ledger-root' },
  };
  const fields = [
    { id: 'f-date', supertag_id: tag.id, name: '台帳確認日', field_type: 'date', sort_order: 8 },
    { id: 'f-port', supertag_id: tag.id, name: '台帳ポート番号', field_type: 'number', sort_order: 1 },
    { id: 'f-repo', supertag_id: tag.id, name: '台帳リポジトリ', field_type: 'text', sort_order: 2 },
    { id: 'f-use', supertag_id: tag.id, name: '台帳用途', field_type: 'text', sort_order: 3 },
    { id: 'f-proto', supertag_id: tag.id, name: '台帳プロトコル', field_type: 'options', sort_order: 4 },
    { id: 'f-state', supertag_id: tag.id, name: '台帳状態', field_type: 'options', sort_order: 5 },
  ];
  const supertag_fields = [
    { supertag_id: tag.id, field_id: 'f-port', required: true, sort_order: 1 },
    { supertag_id: tag.id, field_id: 'f-repo', required: true, sort_order: 2 },
    { supertag_id: tag.id, field_id: 'f-use', required: false, sort_order: 3 },
    { supertag_id: tag.id, field_id: 'f-proto', required: true, sort_order: 4 },
    { supertag_id: tag.id, field_id: 'f-state', required: true, sort_order: 5 },
    { supertag_id: tag.id, field_id: 'f-date', required: false, sort_order: 8 },
  ];
  mount((url) => {
    if (url.pathname === '/api/docs/browse' && !url.searchParams.get('parent_id')) {
      return reply(page(null, [ledgerPage], { can_create_root: true, supertags: [tag] }));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === 'ledger-root') {
      return reply(page(ledgerPage, [ruleChild, rec1, rec2]));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === 'rec-3000') {
      return reply(page(rec1, [], { ancestors: [ledgerPage] }));
    }
    if (url.pathname === '/api/docs/nodes/rule-node') {
      return reply({ node: ruleChild, fields: [], field_values: [], supertags: [], supertag_fields: [], edges: [] });
    }
    if (url.pathname === '/api/docs/nodes/rec-3000') {
      return reply({
        node: rec1, fields, supertags: [tag], supertag_fields, edges: [],
        field_values: [
          { node_id: rec1.id, field_id: 'f-port', value_number: 3000 },
          { node_id: rec1.id, field_id: 'f-repo', value_text: '41_AoiTalk' },
          { node_id: rec1.id, field_id: 'f-use', value_text: 'FastAPI' },
          { node_id: rec1.id, field_id: 'f-proto', value_text: 'TCP' },
          { node_id: rec1.id, field_id: 'f-state', value_text: '稼働確認' },
          { node_id: rec1.id, field_id: 'f-date', value_datetime: '2026-12-08T00:00:00' },
        ],
      });
    }
    if (url.pathname === '/api/docs/nodes/rec-16333') {
      return reply({
        node: rec2, fields, supertags: [tag], supertag_fields, edges: [],
        field_values: [
          { node_id: rec2.id, field_id: 'f-port', value_number: 16333 },
          { node_id: rec2.id, field_id: 'f-repo', value_text: '41_AoiTalk' },
          // 台帳用途と確認日は未設定 -> 空欄（? や — ではない）
          { node_id: rec2.id, field_id: 'f-proto', value_text: 'TCP' },
          { node_id: rec2.id, field_id: 'f-state', value_text: '予約済' },
        ],
      });
    }
  }, { section: 'docs', id: 'ledger-root' });

  await heading('アプリケーション台帳');
  const panel = await screen.findByTestId('docs-supertag-app-panel');
  await waitFor(() => expect(panel).toHaveTextContent('2件'));

  // 横幅拡張（paperWide）が適用される
  const article = document.querySelector('article');
  expect(article?.className).toMatch(/paperWide/);

  // 列順は sort_order 通り
  const headers = within(panel).getAllByRole('columnheader').map((el) => el.textContent?.trim());
  expect(headers).toEqual(['台帳ポート番号', '台帳リポジトリ', '台帳用途', '台帳プロトコル', '台帳状態', '台帳確認日', '詳細']);

  // 数値はそのまま（3000 / 16333）、日付は YYYY-MM-DD、空セルは空欄
  const rows = within(panel).getAllByRole('row').slice(1);
  expect(rows).toHaveLength(2);
  const firstCells = within(rows[0]!).getAllByRole('cell').map((el) => el.textContent?.trim());
  expect(firstCells).toEqual(['3000', '41_AoiTalk', 'FastAPI', 'TCP', '稼働確認', '2026-12-08', '開く']);
  const secondCells = within(rows[1]!).getAllByRole('cell').map((el) => el.textContent?.trim());
  expect(secondCells).toEqual(['16333', '41_AoiTalk', '', 'TCP', '予約済', '', '開く']);

  // 非レコード子は下のアウトラインに残り、表に出たレコードはアウトラインに重複しない
  const outlineRoot = document.querySelector('[data-outline-root]')!;
  expect(outlineRoot).toHaveTextContent('運用ルール・新規ポートの予約方法');
  expect(outlineRoot).not.toHaveTextContent('TCP 03000｜41_AoiTalk｜FastAPI');

  // 絞り込みとソートが機能する
  const filter = within(panel).getByLabelText('表を絞り込む');
  type(filter, '16333');
  await waitFor(() => expect(within(panel).getAllByRole('row').slice(1)).toHaveLength(1));
  type(filter, '');
  await waitFor(() => expect(within(panel).getAllByRole('row').slice(1)).toHaveLength(2));
  fireEvent.click(within(panel).getByRole('button', { name: /台帳ポート番号/ }));
  fireEvent.click(within(panel).getByRole('button', { name: /台帳ポート番号/ }));
  await waitFor(() => {
    const descFirst = within(within(panel).getAllByRole('row')[1]!).getAllByRole('cell')[0]!.textContent?.trim();
    expect(descFirst).toBe('16333');
  });

  // 行リンクからレコード詳細へ遷移できる
  fireEvent.click(within(panel).getByRole('link', { name: 'TCP 03000｜41_AoiTalk｜FastAPIを開く' }));
  await heading('TCP 03000｜41_AoiTalk｜FastAPI');
});

test('直下子が複数ページにまたがる場合もページングを辿って全レコードを表に出す', async () => {
  const ledgerPage: Doc = { ...base, id: 'big-ledger', title: 'アプリケーション台帳', display_props: {} };
  const recA: Doc = { ...base, id: 'r-a', parent_id: 'big-ledger', title: 'TCP 03000' };
  const recB: Doc = { ...base, id: 'r-b', parent_id: 'big-ledger', title: 'TCP 03001' };
  const tag = { id: 'tag-big', name: 'アプリケーション台帳', system_key: null, pinned_field_ids: [], config_json: { default_layout: 'table' } };
  const field = { id: 'f-port', supertag_id: tag.id, name: 'ポート', field_type: 'number', sort_order: 1 };
  mount((url) => {
    if (url.pathname === '/api/docs/browse' && !url.searchParams.get('parent_id')) {
      return reply(page(null, [ledgerPage], { can_create_root: true, supertags: [tag] }));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === 'big-ledger') {
      const cursor = url.searchParams.get('cursor');
      if (!cursor) return reply(page(ledgerPage, [recA], { next_cursor: 'page-2' }));
      if (cursor === 'page-2') return reply(page(ledgerPage, [recB], { next_cursor: null }));
    }
    if (url.pathname === '/api/docs/nodes/r-a') {
      return reply({ node: recA, fields: [field], supertags: [tag], supertag_fields: [{ supertag_id: tag.id, field_id: field.id, required: true, sort_order: 1 }], field_values: [{ node_id: recA.id, field_id: field.id, value_number: 3000 }], edges: [] });
    }
    if (url.pathname === '/api/docs/nodes/r-b') {
      return reply({ node: recB, fields: [field], supertags: [tag], supertag_fields: [{ supertag_id: tag.id, field_id: field.id, required: true, sort_order: 1 }], field_values: [{ node_id: recB.id, field_id: field.id, value_number: 3001 }], edges: [] });
    }
  }, { section: 'docs', id: 'big-ledger' });

  const panel = await screen.findByTestId('docs-supertag-app-panel');
  await waitFor(() => expect(panel).toHaveTextContent('2件'));
  expect(panel).toHaveTextContent('3000');
  expect(panel).toHaveTextContent('3001');
  // 台帳の指定（registry_root_id）がない表はレコード名の列を出す
  expect(within(panel).getAllByRole('columnheader').map((el) => el.textContent?.trim())).toEqual(['レコード', 'ポート']);
  expect(within(panel).getByRole('link', { name: 'TCP 03000' })).toBeInTheDocument();
});

test('同名Supertagがあっても直下子にレコードが無い通常フォルダページは表化しない', async () => {
  const folderPage: Doc = { ...base, id: 'impressions', title: '感想', display_props: {} };
  const child1: Doc = { ...base, id: 'movies', parent_id: 'impressions', title: '映画' };
  const tag = { id: 'tag-imp', name: '感想', system_key: null, pinned_field_ids: [], config_json: {} };
  mount((url) => {
    if (url.pathname === '/api/docs/browse' && !url.searchParams.get('parent_id')) {
      return reply(page(null, [folderPage], { can_create_root: true, supertags: [tag] }));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === 'impressions') {
      return reply(page(folderPage, [child1]));
    }
    if (url.pathname === '/api/docs/nodes/movies') {
      return reply({ node: child1, fields: [], field_values: [], supertags: [], supertag_fields: [], edges: [] });
    }
  }, { section: 'docs', id: 'impressions' });

  await heading('感想');
  await screen.findByText('映画');
  expect(screen.queryByTestId('docs-supertag-app-panel')).toBeNull();
});

test('resolveTableTargetとcollectColumns・formatCellValueの境界条件を守る', () => {
  const cardTag = { id: 't-card', name: 'Card', system_key: 'card', config_json: { default_layout: 'cards' } };
  const tableTag = { id: 't-tbl', name: '台帳', system_key: null, pinned_field_ids: ['f2'], config_json: { default_layout: 'table' } };
  expect(resolveTableTarget({ ...base, title: 'Card' }, [cardTag])).toBeNull();
  expect(resolveTableTarget({ ...base, title: '台帳' }, [tableTag])?.tag.id).toBe('t-tbl');
  expect(resolveTableTarget({ ...base, title: '別名', id: 'root-x' }, [{ ...tableTag, config_json: { registry_root_id: 'root-x' } }])?.tag.id).toBe('t-tbl');
  expect(resolveTableTarget({ ...base, title: '通常ページ' }, [tableTag])).toBeNull();
  // 表示形式の指定がない同名Supertag（資料・感想など）は表にしない
  expect(resolveTableTarget({ ...base, title: '資料' }, [{ ...tableTag, name: '資料', config_json: {} }])).toBeNull();
  expect(resolveTableTarget({ ...base, title: '資料' }, [{ ...tableTag, name: '資料', config_json: null }])).toBeNull();

  const f1 = { id: 'f1', supertag_id: 't-tbl', name: '番号', field_type: 'number', sort_order: 1 };
  const f2 = { id: 'f2', supertag_id: 't-tbl', name: '名称', field_type: 'text', sort_order: 2 };
  const cols = collectColumns(tableTag, [{
    node: base,
    details: { node: base, fields: [f1, f2], field_values: [], supertags: [tableTag], supertag_fields: [], edges: [] },
  }]);
  expect(cols.map((c) => c.id)).toEqual(['f2', 'f1']);

  expect(formatCellValue(f1, { node_id: 'n', field_id: 'f1', value_number: 3000 })).toBe('3000');
  expect(formatCellValue(f1, { node_id: 'n', field_id: 'f1', value_number: 3000 }, { groupNumber: true })).toBe('3,000');
  expect(formatCellValue(f2, undefined)).toBe('');
  expect(formatCellValue({ id: 'd', name: '日付', field_type: 'date' }, { node_id: 'n', field_id: 'd', value_datetime: '2026-12-08T00:00:00' })).toBe('2026-12-08');
  expect(formatCellValue({ id: 'c', name: '確認', field_type: 'checkbox' }, { node_id: 'n', field_id: 'c', value_json: { value: true } })).toBe('はい');
  expect(formatCellValue({ id: 'r', name: '参照', field_type: 'reference' }, { node_id: 'n', field_id: 'r', target_node_id: 'uuid-1' })).toBe('参照先');
});

test('子ノード1件の取得失敗（403等）でも残りのレコードを表表示し、default_layout=tableのみの空フォルダはローディング枠を出さない', async () => {
  const folderPage: Doc = { ...base, id: 'personal-docs', title: '個人書類', display_props: {} };
  const folderChild: Doc = { ...base, id: 'folder-cat', parent_id: 'personal-docs', title: '領収書・支払い' };
  const folderTag = { id: 'tag-pdoc', name: '個人書類', system_key: 'personal_document', config_json: { default_layout: 'table' }, pinned_field_ids: [] };
  const pendingProp = Promise.withResolvers<Response>();
  mount((url) => {
    if (url.pathname === '/api/docs/browse' && !url.searchParams.get('parent_id')) {
      return reply(page(null, [folderPage], { can_create_root: true, supertags: [folderTag] }));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === 'personal-docs') {
      return reply(page(folderPage, [folderChild]));
    }
    if (url.pathname === '/api/docs/nodes/folder-cat') return pendingProp.promise;
  }, { section: 'docs', id: 'personal-docs' });
  await heading('個人書類');
  // 読み込み中でもローディング枠・paperWide を先出ししない
  expect(screen.queryByTestId('docs-supertag-app-panel')).toBeNull();
  expect(document.querySelector('article')?.className).not.toMatch(/paperWide/);
  pendingProp.resolve(reply({ node: folderChild, fields: [], field_values: [], supertags: [], supertag_fields: [], edges: [] }));
  await screen.findByText('領収書・支払い');
  expect(screen.queryByTestId('docs-supertag-app-panel')).toBeNull();
});

test('子ノードの一部が403で失敗しても残りのレコードを表形式で継続表示する', async () => {
  const ledgerPage: Doc = { ...base, id: 'partial-ledger', title: 'アプリケーション台帳', display_props: {} };
  const okRec: Doc = { ...base, id: 'ok-1', parent_id: 'partial-ledger', title: 'TCP 03000' };
  const deniedRec: Doc = { ...base, id: 'denied-1', parent_id: 'partial-ledger', title: '秘密ノード' };
  const tag = { id: 'tag-p', name: 'アプリケーション台帳', system_key: null, pinned_field_ids: [], config_json: { registry_root_id: 'partial-ledger' } };
  const field = { id: 'f-p', supertag_id: tag.id, name: 'ポート', field_type: 'number', sort_order: 1 };
  mount((url) => {
    if (url.pathname === '/api/docs/browse' && !url.searchParams.get('parent_id')) {
      return reply(page(null, [ledgerPage], { can_create_root: true, supertags: [tag] }));
    }
    if (url.pathname === '/api/docs/browse' && url.searchParams.get('parent_id') === 'partial-ledger') {
      return reply(page(ledgerPage, [okRec, deniedRec]));
    }
    if (url.pathname === '/api/docs/nodes/ok-1') {
      return reply({ node: okRec, fields: [field], supertags: [tag], supertag_fields: [{ supertag_id: tag.id, field_id: field.id, required: true, sort_order: 1 }], field_values: [{ node_id: okRec.id, field_id: field.id, value_number: 3000 }], edges: [] });
    }
    if (url.pathname === '/api/docs/nodes/denied-1') {
      return reply({ detail: 'forbidden' }, 403);
    }
  }, { section: 'docs', id: 'partial-ledger' });

  const panel = await screen.findByTestId('docs-supertag-app-panel');
  await waitFor(() => expect(panel).toHaveTextContent('3000'));
  expect(panel).toHaveTextContent('一部 1 件を取得できませんでした');
});

