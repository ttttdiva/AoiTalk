import { insertNewline } from '@codemirror/commands';
import { copyWithFeedback, showFeedback } from '../../shell/copyFeedback';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { EditorState, StateEffect, StateField, Transaction } from '@codemirror/state';
import { invertedEffects } from '@codemirror/commands';
import { Decoration, EditorView, type DecorationSet } from '@codemirror/view';
import { createTextEditor } from '../../shell/textEditor';
import { ApiError } from '../../platform';
import { search, save, properties, attachmentsForNodes, attachUpload, deleteAttachment, type Change } from './api';
import { stage } from './clip';
import { createCompletions, trigger, type Operation, type Session, type Item } from './completions';
import { FieldForm, type FieldEdit } from './editor';
import { allowed, explicitBlank } from './model';
import c from './completions.module.css';
import { projectRows, textOf, positions, persist, sameRows, revise, type Row } from './documentBuffer';
import { editingKeys } from './documentKeys';
import { decorate, contextRow } from './documentDecorations';
import { checkbox, move, formatRow, presentation, outlineError, type Direction } from './outlineActions';
import { createRequest } from './resources';
import type { OutlineProps } from './outline';
import type { Attachment, Match } from './model';
import { SearchTable } from './TableViews';
import { More } from './navigation';
import { RowMenu,type MenuPosition } from './RowMenu';
import { pastedUrl } from './urlText';
import s from './docs.module.css';

const markMatches=StateEffect.define<DecorationSet>();
const matches=StateField.define<DecorationSet>({
  create:()=>Decoration.none,
  update:(old,tr)=>tr.effects.find(effect=>effect.is(markMatches))?.value ?? old.map(tr.changes),
  provide:field=>EditorView.decorations.from(field),
});

const replaceRows=StateEffect.define<Row[]>();
const rejectedEdit=StateEffect.define<string>();
type Format={kind:string;checked:boolean};
const shortcut=StateEffect.define<Format>();
const cancelShortcut=StateEffect.define<Format>();


export default function DocumentEditor(props:OutlineProps) {
  const {tree,lines}=untrack(()=>props);
  // Temporarily reveal the active match without changing saved folds.
  const expanded=createMemo(()=>{
    const path=lines.marks()?.path;
    return path?.length ? new Set([...lines.expanded(),...path]) : lines.expanded();
  });
  const projection=createMemo(()=>projectRows(props.page,tree,expanded(),props.hiddenIds));
  const [failure,setFailure]=createSignal('');
  const [saving,setSaving]=createSignal(false);
  const [context,setContext]=createSignal<MenuPosition>();
  const [ref,setRef]=createSignal<{start:number;end:number}>();
  const [query,setQuery]=createSignal('');
  const [selected,setSelected]=createSignal(0);
  const results=createRequest<Match[]>();
  let host!:HTMLDivElement;
  let view:EditorView|undefined;
  let rows:Row[]=[], saved:Row[]=[];
  let timer:number|undefined,lookupTimer:number|undefined;
  let preview: {id:string;delta:number}|undefined;
  let busy:false|'text'|'move'|'structure'=false,disposed=false;
  let release:(()=>void)|undefined;
  let after:(()=>void)|undefined;
  const controller=new AbortController();
  const formats=new Map<string,Format>();
  const [property,setProperty]=createSignal<FieldEdit>();
  let fieldDirty=false;
  createEffect(property,editing=>{
    fieldDirty=false;
    if(editing)return lines.guard(()=>!fieldDirty || window.confirm('入力中の属性を破棄して移動しますか？'));
  });
  // Plain mirror: CodeMirror decorations read this synchronously on dispatch,
  // before a Solid signal update would flush.
  let attachmentData:ReadonlyMap<string,Attachment[]>=tree.allAttachments();
  let attaching=false;
  const pageWritable=()=>{
    const parent=props.page.parent;
    return !!parent && props.online && allowed(parent,'attachment',props.page.ancestors);
  };
  async function refreshNodeAttachments(nodeId:string) {
    const map=await attachmentsForNodes([nodeId],controller.signal);
    if (disposed || controller.signal.aborted) return;
    if (!map.has(nodeId)) map.set(nodeId,[]);
    tree.mergeAttachments(map);
  }
  function attachFiles(nodeId:string,writable:boolean,files:File[]) {
    if (!files.length) return;
    if (!nodeId || !writable || !props.online) {
      setFailure('この行には添付できません。');
      return;
    }
    if (attaching) { showFeedback('添付中です。'); return; }
    // Flush pending text first so a just-created row exists on the server.
    following(()=>{ void (async()=>{
      attaching=true; setFailure('');
      const progress=showFeedback('添付中…',{persist:true,busy:true});
      try {
        const uploads=await stage(files,controller.signal);
        for (const uploadId of uploads) await attachUpload(nodeId,uploadId,controller.signal);
        if (disposed) return;
        await refreshNodeAttachments(nodeId);
        if (disposed) return;
        showFeedback(files.every(file=>file.type.startsWith('image/')) ? '画像を添付しました。' : 'ファイルを添付しました。');
      } catch(reason) {
        if (!disposed) setFailure(outlineError(reason));
      } finally { attaching=false; progress.dismiss(); }
    })(); });
  }
  function removeAttachment(item:Attachment) {
    if (!props.online || !window.confirm(item.file_name+'を削除しますか？')) return;
    void (async()=>{
      try {
        await deleteAttachment(item,controller.signal);
        if (disposed) return;
        await refreshNodeAttachments(item.node_id);
        if (disposed) return;
        showFeedback('添付ファイルを削除しました。');
      } catch(reason) {
        if (!disposed) setFailure(outlineError(reason));
      }
    })();
  }
  const completion=createCompletions(props,acceptCompletion,()=>schedule());
  const dirty=()=>!sameRows(rows,saved);
  const read=()=>projectRows(props.page,tree,expanded(),props.hiddenIds).rows;
  function current() {
    return view ? rows[positions(rows).at(view.state.selection.main.head)] : undefined;
  }
  function protect() {
    if (dirty() || busy) release??=lines.guard(resume=>untrack(()=>{
      if (resume && !failure() && !ref() && !completion.active()) after=resume;
      if (busy) return false;
      if (!dirty()) return true;
      if (!failure()) {void flush();return false;}
      const discard=window.confirm('保存できなかった変更を破棄して移動しますか？');
      if (discard) clearTimeout(timer);
      return discard;
    }));
    else {release?.();release=undefined;}
  }
  function sync(next:Row[],focusId?:string,col=0,baseline=next) {
    const editor=view;
    if (!editor || busy || (baseline===next && dirty())) return;
    const old=editor.state.doc.toString(), value=textOf(next);
    const same=old===value;
    let from=0,tail=0;
    if (!same) {
      while (from<old.length && from<value.length && old[from]===value[from]) from++;
      while (tail<old.length-from && tail<value.length-from && old.at(-1-tail)===value.at(-1-tail)) tail++;
    }
    const pos=focusId?next.findIndex(r=>r.id===focusId):-1;
    const anchor=pos<0?0:positions(next).starts[pos]!+Math.min(next[pos]!.text.length,col);
    saved=baseline;rows=next;
    editor.dispatch({effects:replaceRows.of(next),annotations:Transaction.addToHistory.of(false),
      ...(!same && {changes:{from,to:old.length-tail,insert:value.slice(from,value.length-tail)}}),
      ...(pos>=0 && {selection:{anchor},scrollIntoView:true})});
    if (pos>=0) editor.focus();
  }
  function following(action:()=>void) {
    completion.reset();
    if (!dirty() && !busy) {action();return;}
    after=action;
    if (!busy) void flush();
  }
  function schedule(delay=420) {
    clearTimeout(timer);
    protect();
    if (dirty() && !busy && !ref() && !completion.active()) timer=window.setTimeout(()=>untrack(()=>void flush()),delay);
  }
  async function flush() {
    clearTimeout(timer);
    if (busy || !view || disposed || ref() || completion.active()) return;
    if (view.composing) {schedule();return;}
    if (!props.online && dirty()) {setFailure('接続が戻るまで原稿を保持しています。');return;}
    let resume:(()=>void)|undefined;
    busy='text';
    protect();
    setSaving(true);
    setFailure('');
    try {
      while (dirty() && !disposed && !completion.active()) {
        const snapshot=rows;
        // Editing the final match can collapse its parent. Verify the saved
        // draft with its original folds, then sync the current search view.
        const draftFolds=new Set(snapshot.filter(row=>row.depth>0).map(row=>row.parent));
        await persist(tree,saved,snapshot,controller.signal);
        if (disposed) return;
        const committed=projectRows(props.page,tree,draftFolds,props.hiddenIds).rows;
        if (!sameRows(snapshot,committed)) throw new Error('保存中にページの構成が変わりました。原稿を保持しています。');
        saved=committed;
      }
      if(disposed || completion.active())return;
      for(const row of saved) {
        const style=formats.get(row.id);
        if(!style || !row.text.trim() || !row.node)continue;
        busy='structure';
        if(style.kind==='checkbox')await presentation(tree,row.node,{show_checkbox:true,checked:style.checked},controller.signal);
        else await formatRow(tree,row.node,{format:'doc_block',block_type:style.kind},controller.signal);
        formats.delete(row.id);
      }
      busy=false;
      protect();
      if (disposed || completion.active()) return;
      sync(read());
      resume=after;after=undefined;
    } catch(reason) {
      after=undefined;
      preview=undefined;
      if (!disposed) view.dispatch({effects:replaceRows.of(rows.slice())});
      if (!disposed) setFailure(reason instanceof Error && !(reason instanceof ApiError)?reason.message:outlineError(reason));
    } finally {busy=false;setSaving(false);protect();}
    resume?.();
  }
  function structure(row:Row,kind:Direction|'check') {
    if (!props.online || !row.writable || row.pageBody) return;
    const caret=view?.state.selection.main.head??0;
    const offset=caret-(positions(rows).starts[rows.indexOf(row)]??0);
    const hierarchical=kind==='indent'||kind==='outdent';
    if (hierarchical && busy!=='move' && busy!=='structure') {
      const i=rows.indexOf(row);
      if (kind==='indent' && !rows.slice(0,i).some(r=>r.parent===row.parent && !r.pageBody)) return;
      if (kind==='outdent' && !row.depth) return;
      preview={id:row.id,delta:kind==='indent'?1:-1};
      view?.dispatch({effects:replaceRows.of(rows.slice())});
    }
    following(()=>void apply());
    async function apply() {
      const source=rows.find(r=>r.id===row.id);
      const node=source && tree.status(source.parent)?.page?.nodes.find(n=>n.id===row.id);
      if (!node || busy || disposed) {
        preview=undefined;
        if (!disposed) sync(read());
        return;
      }
      busy=hierarchical?'move':'structure';protect();setSaving(true);setFailure('');
      try {
        if (kind==='check') await checkbox(tree,node,controller.signal);
        else {
          const moved=await move(tree,node,kind,controller.signal);
          if (moved?.parent_id && kind==='indent') lines.expand(moved.parent_id,true);
        }
        await Promise.resolve();
      } catch(reason) {if(!disposed)setFailure(outlineError(reason));}
      finally {
        preview=undefined;
        busy=false;setSaving(false);
        if (!disposed) {
          const next=read();
          // Rebase typing during a move by stable ID, including newly revealed siblings.
          if (hierarchical && dirty()) {
            const edits=new Map(rows.filter((r,i)=>r.text!==saved[i]?.text).map(r=>[r.id,r.text]));
            const active=current();
            const col=(view?.state.selection.main.head??0)-(positions(rows).starts[rows.indexOf(active!)]??0);
            if (next.filter(r=>edits.has(r.id)).length===edits.size)
              sync(next.map(r=>edits.has(r.id)?{...r,text:edits.get(r.id)!}:r),active?.id,col,next);
            else setFailure('移動先を確認できません。入力内容を保持しています。');
          } else sync(next,row.id,Math.max(0,offset));
          protect();
          const fn=after;after=undefined;
          if (!failure() && fn) following(fn);
          else if (!failure() && dirty()) schedule(0);
        }
      }
    }
  }
  function toggle(row:Row,open=!lines.expanded().has(row.id)) {
    if (!row.children) return;
    if (open) void tree.load(row.id);
    following(()=>{
      lines.expand(row.id,open);
      if (view && !disposed) view.dispatch({effects:replaceRows.of(rows.slice())});
    });
  }
  function menu(row:Row,e:MouseEvent) {
    e.preventDefault();
    const trigger=view!.contentDOM;
    const rect=(e.target as HTMLElement).getBoundingClientRect();
    const x=e.clientX||rect.left,y=e.clientY||rect.bottom;
    following(()=>{
      const node=tree.status(row.parent)?.page?.nodes.find(n=>n.id===row.id);
      if(node)setContext({node,trigger,x,y});
    });
  }
  function open(id:string){following(()=>lines.open(id));}
  const rowTags=createRequest<Awaited<ReturnType<typeof properties>>>();
  let tagBar:HTMLDivElement|undefined;
  function rowControl(id:string) {
    return Array.from(host.querySelectorAll<HTMLElement>('[data-row-control]')).find(el=>el.dataset.rowControl===id);
  }
  function rowKey(row:Row,event:KeyboardEvent) {
    if (event.defaultPrevented || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey ||
        event.isComposing || event.keyCode===229 || !view) return;
    const i=rows.findIndex(r=>r.id===row.id);
    if (i<0)return;
    if (event.key==='Enter' || event.key===' ') {
      if (!event.repeat) {
        const anchor=positions(rows).starts[i]!+rows[i]!.text.length;
        view.dispatch({selection:{anchor},scrollIntoView:true});
        view.focus();
      }
    } else if (event.key==='ArrowDown' || event.key==='ArrowUp') {
      const next=rows[i+(event.key==='ArrowUp'?-1:1)];
      if (next) {
        const control=rowControl(next.id);
        if (control) control.focus();
        else {
          const anchor=positions(rows).starts[rows.indexOf(next)]!;
          view.dispatch({selection:{anchor},scrollIntoView:true});
          view.focus();
        }
      } else if (!i && event.key==='ArrowUp') {
        host.closest('article')?.querySelector<HTMLInputElement>('[data-docs-page-title]')?.focus();
      }
    } else if (event.key==='ArrowRight') {
      if (!event.repeat) void rowTags.run(signal=>properties(row.id,signal));
    } else return;
    event.preventDefault();event.stopPropagation();
  }
  createEffect(()=>rowTags.state().value, result=>{
    if (result && result.supertags.length && document.activeElement===rowControl(result.node.id))
      onSettled(()=>tagBar?.querySelector('button')?.focus());
  });
  const actions={toggle,prefetch:(id:string)=>tree.schedulePrefetch(id),cancelPrefetch:(id:string)=>tree.cancelPrefetch(id),
    rowKey,panelId:lines.panelId,
    query:(row:Row)=>following(()=>lines.openPanel(lines.panelId()===row.id?'':row.id)),projects:()=>following(props.projects),check:(row:Row)=>structure(row,'check'),
    copy:(text:string)=>{void copyWithFeedback(text, '本文をコピーしました').catch(()=>setFailure('本文をコピーできません。'));},removeAttachment};
  function find(value:string) {
    setQuery(value);setSelected(0);results.clear();clearTimeout(lookupTimer);
    if(value.trim())lookupTimer=window.setTimeout(()=>void results.run(signal=>search(value.trim(),'',null,12,signal)),160);
  }
  function reference(typed=false) {
    if(!view || !current()?.writable) return;
    const {from,to}=view.state.selection.main;
    setRef({start:typed?from-2:from,end:to});
    find(typed?'':view.state.sliceDoc(from,to));
    clearTimeout(timer);
    onSettled(()=>host.parentElement?.querySelector<HTMLInputElement>('[data-reference-search]')?.focus());
  }
  function dismiss(item?:Match) {
    const pos=ref();
    if (!pos||!view)return;
    clearTimeout(lookupTimer);
    results.clear();setRef(undefined);
    if (item && /^[a-zA-Z0-9_-]+$/.test(item.id)) {
      const text='[[node:'+item.id+'|'+item.title.replace(/[\]\r\n|]/g,' ')+']]';
      view.dispatch({changes:{from:pos.start,to:pos.end,insert:text},selection:{anchor:pos.start+text.length}});
    }
    view.focus();
    queueMicrotask(()=>untrack(()=>schedule()));
  }

  function suggest(editor:EditorView) {
    const row=current();
    const selection=editor.state.selection;
    if(!row?.writable || row.content || !props.online || selection.ranges.length!==1 || !selection.main.empty)return;
    const head=selection.main.head;
    const line=editor.state.doc.lineAt(head);
    const token=trigger(editor.state.sliceDoc(line.from,head),editor.state.sliceDoc(head,line.to),head);
    if(token)completion.show(editor,row,token);
  }
  function acceptCompletion(session:Session,item:Item) {
    const {token,editor,row}=session;
    if(current()?.id!==row.id || view!==editor || !props.online || busy==='structure')return;
    const operation=item.operation ?? (item.command && item.command!=='field' && item.command!=='field ai'
      ? {kind:item.command} : undefined);
    const insert=item.insert??'';
    const start=token.kind==='command' || token.kind==='field' || token.kind==='ai'
      ? token.from-(token.from && editor.state.sliceDoc(token.from-1,token.from)===' '?1:0) : token.from;
    editor.dispatch({changes:{from:start,to:token.to,insert},selection:{anchor:start+insert.length},userEvent:'input.complete'});
    editor.focus();
    if(!operation){schedule();return;}
    const updated=current();
    if(!updated || updated.id!==row.id)return;
    // Entering a command in the placeholder of an empty page is not a
    // request to persist an explicit blank paragraph.
    if(saved.length===1 && !saved[0]?.id && rows.length===1 && !updated.text && !busy) {
      rows=saved;
      editor.dispatch({effects:replaceRows.of(rows),annotations:Transaction.addToHistory.of(false)});
      protect();
    }
    following(()=>perform(updated,operation));
  }
  function perform(row:Row,op:Operation) {
    const branch=tree.status(row.parent)?.page;
    const node=branch?.nodes.find(n=>n.id===row.id);
    if(!branch?.parent || !props.online)return;
    const path=[...branch.ancestors,branch.parent];
    if(op.kind==='field') {
      if(fieldDirty && !window.confirm('入力中の属性を破棄して変更しますか？'))return;
      const {owner,field,before,required,value}=op.choice;
      const target=owner===branch.parent.id?branch.parent:node;
      if(!target || target.id!==owner || !allowed(target,'field',owner===branch.parent.id?branch.ancestors:path))return;
      setProperty({type:'field',node:target,field,before,required,...(value!==undefined && {proposal:value})});
      onSettled(()=>host.parentElement?.querySelector<HTMLElement>('[data-field-inline] :is(input,textarea,select)')?.focus());
      return;
    }
    if(op.kind==='checkbox' && !row.text.trim()) {
      formats.set(current()?.id??row.id,{kind:'checkbox',checked:false});
      return;
    }
    if(!node || !allowed(node,'title',path) || explicitBlank(node)) {
      setFailure('操作する段落に本文を入力してください。');
      return;
    }
    if(op.kind==='alias' || op.kind==='move') {
      if(op.kind==='move' && !allowed(node,'move',path))return;
      const line=Array.from(host.querySelectorAll<HTMLElement>('[data-outline-line]')).find(el=>el.dataset.outlineLine===row.id);
      props.edit({type:op.kind==='alias'?'aliases':'move',node,anchor:line??host});
      return;
    }
    void writeExtra(async signal=>{
      if(op.kind==='checkbox' && !node.system_key) {
        await presentation(tree,node,{show_checkbox:true,checked:false},signal);
      } else if(op.kind==='bookmark') {
        await formatRow(tree,node,{bookmark:{url:op.url,title:op.title,domain:op.title,description:'',favicon:''}},signal);
      } else if(op.kind==='tag' && allowed(node,'tag',path)) {
        await save({kind:'add',node,data:{supertag_id:op.tagId}},signal);
        showFeedback('タグを付けました。');
      } else if(op.kind==='search' && allowed(node,'child',path)) {
        const id=await save({kind:'create',data:{id:crypto.randomUUID(),title:'新しい検索',parent_id:node.id,
          project_id:node.project_id,node_type:'search'}},signal);
        if(signal.aborted)return;
        tree.update(row.parent,old=>({...old,has_children_ids:[...new Set([...old.has_children_ids,node.id])]}));
        lines.expand(node.id,true);
        await tree.load(node.id,'refresh');
        if(!signal.aborted)after=()=>lines.open(id);
      } else throw new ApiError(403,'この操作は許可されていません。');
    });
  }
  async function writeExtra(run:(signal:AbortSignal)=>Promise<void>) {
    if(busy || !props.online || disposed)return;
    busy='structure';protect();setSaving(true);setFailure('');
    try {await run(controller.signal);}
    catch(error){if(!disposed)setFailure(outlineError(error));after=undefined;}
    finally {
      busy=false;protect();setSaving(false);
      if(!disposed){sync(read());const next=after;after=undefined;next?.();}
    }
  }
  function commitField(change:Change) {
    if(change.kind!=='field')return;
    void writeExtra(async signal=>{
      await save(change,signal);
      if(!signal.aborted){setProperty(undefined);showFeedback('属性を保存しました。');view?.focus();}
    });
  }

  onSettled(()=>{
    let cleanup:(()=>void)|undefined;
    queueMicrotask(()=>{if(!disposed) cleanup=untrack(mount);});
    return ()=>{disposed=true;cleanup?.();};
  });
  function mount(){
    saved=rows=read();
    const active=(state:EditorState,items:Row[])=>{
      if (!view?.hasFocus) return new Set<string>();
      const map=positions(items);
      return new Set(state.selection.ranges.map(r=>items[map.at(r.head)]?.id??''));
    };
    const data=StateField.define<Row[]>({
      create:()=>rows,
      update:(previous,tr)=>tr.effects.find(e=>e.is(replaceRows))?.value??previous,
      provide:field=>EditorView.decorations.compute([field,'selection'],state=>{
        const items=state.field(field);
        const pending=preview;
        let shown=items;
        if (pending) {
          const start=items.findIndex(r=>r.id===pending.id);
          if (start>=0) {
            shown=items.slice();
            for(let i=start;i<items.length && (i===start || items[i]!.depth>items[start]!.depth);i++)
              shown[i]={...items[i]!,depth:items[i]!.depth+pending.delta};
          }
        }
        return untrack(()=>decorate(shown,expanded(),tree,actions,active(state,items),attachmentData,props.page.parent?.id??'',pageWritable(),props.online));
      }),
    });
    function redraw(){
      queueMicrotask(()=>{if(view&&!disposed)view.dispatch({effects:replaceRows.of(rows.slice())});});
    }
    let dropMark:HTMLElement|undefined;
    function clearDrop(){ if(dropMark){delete dropMark.dataset.dropTarget;dropMark=undefined;} }
    function dropTarget(event:DragEvent,editor:EditorView) {
      const el=event.target instanceof Element ? event.target : undefined;
      const block=el?.closest<HTMLElement>('[data-attachments-for]');
      if (block?.dataset.attachmentsFor) {
        const row=rows.find(item=>item.id===block.dataset.attachmentsFor);
        return {nodeId:block.dataset.attachmentsFor,writable:row?row.writable:pageWritable(),mark:block};
      }
      const line=el?.closest<HTMLElement>('[data-outline-block]');
      let row=line?.dataset.outlineBlock ? rows.find(item=>item.id===line.dataset.outlineBlock) : undefined;
      if (!row) {
        try {
          const pos=editor.posAtCoords({x:event.clientX,y:event.clientY});
          if (pos!=null) row=rows[positions(rows).at(pos)];
        } catch { /* No layout yet; the drop target stays unresolved. */ }
      }
      const mark=row ? Array.from(host.querySelectorAll<HTMLElement>('[data-outline-line]'))
        .find(item=>item.dataset.outlineLine===row!.id) : undefined;
      return row ? {nodeId:row.id,writable:row.writable,mark} : undefined;
    }
    function highlightDrop(event:DragEvent,editor:EditorView) {
      const mark=dropTarget(event,editor)?.mark;
      if (mark===dropMark) return;
      clearDrop();
      if (mark) { mark.dataset.dropTarget='yes'; dropMark=mark; }
    }
    const editor=createTextEditor(host,textOf(rows),'Docs 本文',[
      data, matches,
      // Undo a pending format together with the input that introduced it.
      invertedEffects.of(tr=>tr.effects.flatMap(effect=>effect.is(shortcut)?[cancelShortcut.of(effect.value)]:
        effect.is(cancelShortcut)?[shortcut.of(effect.value)]:[])),
      // Consume a Markdown prefix in the same input transaction. A bare
      // prefix does not create an empty heading or a checkbox in storage.
      EditorState.transactionFilter.of(tr=>{
        if(!tr.docChanged || !tr.isUserEvent('input.type') || view?.composing ||
          tr.newSelection.ranges.length!==1 || !tr.newSelection.main.empty ||
          tr.startState.doc.lines!==tr.newDoc.lines)return tr;
        const line=tr.newDoc.lineAt(tr.newSelection.main.head);
        const prefix=/^(#{1,3}|>|\[[ xX]?])\s/;
        const match=prefix.exec(line.text);
        if(!match || tr.newSelection.main.head<line.from+match[0].length)return tr;
        // A literal marker from stored text or paste must survive edits later in the line.
        if(prefix.test(tr.startState.doc.line(line.number).text))return tr;
        let insertedPrefix=false;
        tr.changes.iterChangedRanges((_a,_b,from,to)=>{
          if(from<line.from+match[0].length && to>line.from && to>from) insertedPrefix=true;
        });
        if(!insertedPrefix)return tr;
        const row=current();
        if(!row?.writable || row.content || row.node?.system_key)return tr;
        const marker=match[1]!;
        const kind=marker.startsWith('#')?'heading_'+marker.length:marker==='>'?'quote':'checkbox';
        return [tr,{sequential:true,changes:{from:line.from,to:line.from+match[0].length},
          effects:shortcut.of({kind,checked:marker.toLowerCase()==='[x]'})}];
      }),
      // CodeMirror history skips transaction filters. Extend undo and redo
      // as well so the row offsets and versions follow the document atomically.
      EditorState.transactionExtender.of(tr=>untrack(()=>{
        if(!tr.docChanged || tr.effects.some(e=>e.is(replaceRows)))return null;
        try {
          if (!props.online || busy==='structure') throw new Error('現在は編集できません。');
          const next=revise(tr.startState.field(data),tr.changes);
          if (busy==='move' && (next.length!==rows.length || next.some((r,i)=>r.id!==rows[i]?.id)))
            throw new Error('移動が終わってから行を分割・結合してください。');
          if (textOf(next)!==tr.newDoc.toString()) throw new Error('行の範囲を確認してください。');
          return {effects:replaceRows.of(next)};
        } catch(reason){return {effects:rejectedEdit.of((reason as Error).message)};}
      })),
      EditorView.domEventHandlers({keydown(event,editor) {
        if(editor.composing)return false;
        return untrack(()=>completion.key(event));
      }}),
      editingKeys({deferEnter:()=>{
        if(busy!=='move')return false;
        following(()=>{if(view && !disposed)insertNewline(view);});
        return true;
      },save:()=>void flush(),move:kind=>{const row=current();if(row)structure(row,kind);},
        expand:value=>{const row=current();if(row)toggle(row,value);},open:()=>{const row=current();if(row)open(row.id);},
        typed:()=>!!current()?.content,reference:()=>reference()}),
      EditorView.domEventHandlers({
        paste(event){
          const files=Array.from(event.clipboardData?.files??[]);
          if (!files.length || event.clipboardData?.getData('text/plain')) return false;
          event.preventDefault(); event.stopPropagation();
          const row=current();
          attachFiles(row?.id??'',!!row?.writable,files);
          return true;
        },
        dragover(event,editor){
          if (!event.dataTransfer?.types.includes('Files')) return false;
          event.preventDefault(); event.stopPropagation();
          event.dataTransfer.dropEffect='copy';
          highlightDrop(event,editor);
          return true;
        },
        dragleave(event){
          if (event.relatedTarget instanceof Node && host.contains(event.relatedTarget)) return false;
          clearDrop();
          return false;
        },
        drop(event,editor){
          const files=Array.from(event.dataTransfer?.files??[]);
          clearDrop();
          if (!files.length) return false;
          // A single .md/.txt keeps the existing meeting-import drop.
          if (files.length===1 && /\.(md|txt)$/i.test(files[0]!.name)) return false;
          event.preventDefault(); event.stopPropagation();
          const target=dropTarget(event,editor);
          attachFiles(target?.nodeId??'',!!target?.writable,files);
          return true;
        },
        dblclick(event,editor){
          if (editor.composing || event.button !== 0 || event.altKey || event.metaKey ||
            event.ctrlKey || event.shiftKey || !(event.target instanceof Element) ||
            event.target.closest('a,button,input,select,textarea,.doc-margin,.doc-caption')) return false;
          const id=contextRow(event,editor);
          const row=id && rows.find(item=>item.id===id);
          if (!row || row.pageBody || !row.node || explicitBlank(row.node)) return false;
          event.preventDefault();
          open(row.id);
          return true;
        },
        contextmenu(event,editor){
          const id=contextRow(event,editor);
          const row=rows.find(r=>r.id===id);
          if(!row || row.pageBody)return false;
          menu(row,event);return true;
        },
        click(event){
          const anchor=event.target instanceof Element ? event.target.closest('a') : null;
          if (!anchor)return false;
          if(anchor.dataset.reference)open(anchor.dataset.reference);
          else if(anchor.dataset.taskReference) {
            const id=anchor.dataset.taskReference;
            following(()=>lines.task(id));
          }
          else if(anchor.dataset.projectList)actions.projects();
          else return false;
          event.preventDefault();return true;
        },
        focus(){redraw();},
        compositionend(){
          queueMicrotask(()=>untrack(()=>{if(view && !disposed){suggest(view);schedule();}}));
          return false;
        },
        blur(){completion.reset();redraw();queueMicrotask(()=>untrack(()=>{if(!disposed && dirty() && !ref() && !failure())void flush();}));},
      }),
      EditorView.updateListener.of(update=>untrack(()=>{
        if (!update.docChanged) {
          if(update.selectionSet && completion.active())completion.close();
          return;
        }
        if(update.transactions.every(t=>t.annotation(Transaction.addToHistory)===false))return;
        rows=update.state.field(data);
        const row=current();
        const style=update.transactions.flatMap(t=>t.effects).find(e=>e.is(shortcut))?.value;
        if(row?.id && formats.has('') && rows.length===1) {
          formats.set(row.id,formats.get('')!);
          formats.delete('');
        }
        if(style && row)formats.set(row.id,style);
        if(row && update.transactions.some(t=>t.effects.some(e=>e.is(cancelShortcut))))formats.delete(row.id);
        const typed=!update.view.composing && update.transactions.some(t=>t.isUserEvent('input.type')||t.isUserEvent('delete'));
        if(!typed || !row || !completion.continueField(update.view,row)) {
          completion.reset();
          if(typed)suggest(update.view);
        }
        if(update.transactions.some(t=>t.isUserEvent('input.paste'))) {
          const row=current();
          if(row?.writable && !row.content && update.state.selection.ranges.length===1)
            update.changes.iterChanges((_a,_b,from,to,value)=>{
              const pasted=pastedUrl(value.toString());
              if(to!==update.state.selection.main.head || !pasted)return;
              try {
                const parsed=new URL(pasted.url);
                if(parsed.username||parsed.password)return;
                completion.show(update.view,row,{kind:'url',query:pasted.url,rest:pasted.rest,from,to});
              } catch { /* Invalid URLs remain plain text. */ }
            });
        }
        schedule(update.startState.doc.lines!==update.state.doc.lines?0:420);
      })),
    ],transaction=>{
      const failure=transaction.effects.find(e=>e.is(rejectedEdit));
      if(!failure)return true;
      setFailure(failure.value);
      return false;
    });
    view=editor;
    function linkKey(event:KeyboardEvent) {
      // Keep browser IME input native without falling through to the editor's
      // standard movement, indentation or history keymaps during conversion.
      if(event.isComposing || event.keyCode===229) {event.stopPropagation();return;}
      const target=event.target instanceof Element ? event.target.closest<HTMLAnchorElement>('a[data-task-reference]') : null;
      if(!target || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey ||
        (event.key!==' ' && event.key!=='Enter'))return;
      event.preventDefault();event.stopPropagation();
      if(!event.repeat) following(()=>lines.task(target.dataset.taskReference!));
    }
    host.addEventListener('keydown',linkKey,{capture:true,signal:controller.signal});
    const disconnect=lines.connect({following,current:()=>current()?.id,focus:()=>{
      editor.dispatch({selection:{anchor:0},scrollIntoView:true});
      editor.focus();
    }});
    function prevent(e:BeforeUnloadEvent){if(dirty()||busy||fieldDirty)e.preventDefault();}
    window.addEventListener('beforeunload',prevent);
    return ()=>{
      disposed=true;disconnect();release?.();clearTimeout(timer);clearTimeout(lookupTimer);
      window.removeEventListener('beforeunload',prevent);controller.abort();editor.destroy();view=undefined;
    };
  }
  createEffect(lines.panelId,()=>{if(view && !disposed)view.dispatch({effects:replaceRows.of(rows.slice())});});
  // Refresh inline loading widgets whenever an expanded child transitions loading state.
  const loadingExpanded=createMemo(()=>{
    const active:string[]=[];
    for (const id of expanded()) {
      const state=tree.status(id);
      if (state?.loading && !state.page) active.push(id);
    }
    return active.join(',');
  });
  createEffect(loadingExpanded,()=>{if(view && !disposed)view.dispatch({effects:replaceRows.of(rows.slice())});});
  // Sync tree-level attachment cache into CodeMirror decorations.
  createEffect(()=>tree.attachmentVersion(),()=>{
    attachmentData=tree.allAttachments();
    if (view && !disposed) view.dispatch({effects:replaceRows.of(rows.slice())});
  });
  // Fallback fetch only for visible rows whose attachments were not already
  // bundled in /api/docs/browse (e.g. older responses or uncached rows).
  const missingAttachmentIds=createMemo(()=>{
    tree.attachmentVersion();
    const wanted=[props.page.parent?.id??'',...projection().rows.map(row=>row.id)].filter(Boolean);
    const missing:string[]=[];
    const seen=new Set<string>();
    for (const id of wanted) {
      if (seen.has(id) || tree.hasAttachments(id)) continue;
      seen.add(id);
      missing.push(id);
    }
    return missing.join(',');
  });
  let attachmentFetch:AbortController|undefined;
  createEffect(missingAttachmentIds,key=>{
    const ids=key ? key.split(',') : [];
    attachmentFetch?.abort();
    if (!ids.length) return;
    const fetchController=new AbortController();
    attachmentFetch=fetchController;
    void attachmentsForNodes(ids,fetchController.signal).then(map=>{
      if (disposed || fetchController.signal.aborted) return;
      for (const id of ids) if (!map.has(id)) map.set(id,[]);
      tree.mergeAttachments(map);
    },reason=>{
      if (!disposed && !fetchController.signal.aborted) showFeedback('添付を取得できませんでした。',{alert:true});
      void reason;
    });
  });
  createEffect(()=>({next:projection().rows,marks:lines.marks()}),({next,marks})=>{
    const editor=view;
    if(!editor || disposed)return;
    if(next!==saved)sync(next);
    if(!marks) {
      if(editor.state.field(matches).size)editor.dispatch({effects:markMatches.of(Decoration.none)});
      return;
    }
    const {starts}=positions(rows);
    const offsets=new Map(rows.map((row,i)=>[row.id,starts[i]!]));
    let active:number|undefined;
    const ranges=marks.hits.flatMap((hit,i)=>{
      if(hit.id===null)return [];
      const offset=offsets.get(hit.id);
      if(offset===undefined || offset+hit.start+hit.length>editor.state.doc.length)return [];
      const from=offset+hit.start;
      if(i===marks.index)active=from;
      return [Decoration.mark({class:i===marks.index?'doc-match-current':'doc-match'}).range(from,from+hit.length)];
    });
    editor.dispatch({effects:[markMatches.of(Decoration.set(ranges,true)),
      ...(active===undefined?[]:[EditorView.scrollIntoView(active,{y:'nearest'})])]});
  });
  createEffect(()=>props.online,online=>{if(online && dirty())schedule();});
  return <div class={s.document}>
    <Show when={props.page.parent?.node_type==='search' && props.page.parent}>{parent=>
      <SearchTable tree={tree} lines={lines} online={props.online} open={props.open} parent={parent()}/>}
    </Show>
    <div ref={host} class={s.surface}/>
    <Show when={rowTags.state().value}>{info=>
      <div class={s.rowTags} ref={el=>{tagBar=el;}} onKeyDown={e=>{
        if(e.isComposing || e.keyCode===229 || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey)return;
        const buttons=Array.from(e.currentTarget.querySelectorAll('button'));
        const index=buttons.indexOf(e.target as HTMLButtonElement);
        if(e.key==='Escape' || (e.key==='ArrowLeft' && index===0)) {
          rowControl(info().node.id)?.focus();rowTags.clear();
        } else if(e.key==='ArrowLeft' || e.key==='ArrowRight') {
          buttons[index+(e.key==='ArrowLeft'?-1:1)]?.focus();
        } else return;
        e.stopPropagation();e.preventDefault();
      }}>
        <span>{info().node.title}</span>
        <For each={info().supertags} fallback={<span>タグはありません。</span>}>{tag=>
          <button onClick={()=>following(()=>lines.openTag(info().node.id,tag))}>#{tag.name}</button>}
        </For>
        <button onClick={()=>{rowControl(info().node.id)?.focus();rowTags.clear();}}>閉じる</button>
      </div>}
    </Show>
    <Show when={rowTags.state().error}><p role="alert">{rowTags.state().error}</p></Show>
    <Show when={completion.popup()}><completion.Menu/></Show>
    <Show when={property()} keyed>{editor=>
      <div data-field-inline="" class={c.field} onInput={()=>{fieldDirty=true;}} onKeyDown={e=>{
        if(e.isComposing || e.keyCode===229 || saving())return;
        if(e.key==='Escape') {e.preventDefault();setProperty(undefined);view?.focus();}
        else if(e.key==='Enter' && !e.shiftKey && editor.field.field_type!=='long_text' &&
          e.target instanceof HTMLElement && e.target.matches('input:not([type=checkbox]),textarea')) {
          e.preventDefault();e.currentTarget.querySelector<HTMLButtonElement>('button.primary')?.click();
        }
      }}>
        <fieldset disabled={saving() || !props.online}>
          <FieldForm editor={editor} commit={commitField}/>
          <button onClick={()=>{setProperty(undefined);view?.focus();}}>取消</button>
        </fieldset>
      </div>}
    </Show>
    <Show when={saving()}><span class={s.saveState} role="status">保存中…</span></Show>
    <Show when={failure()}><div class={s.problem} role="alert">{failure()}
      <Show when={dirty()}><button onClick={()=>void flush()}>再試行</button></Show>
    </div></Show>
    <Show when={ref()}><div class={s.references} onKeyDown={event=>{
      if(event.isComposing || event.keyCode===229)return;
      const items=results.state().value??[];
      if(event.key==='Escape')dismiss();
      else if(event.key==='Enter' && items[selected()])dismiss(items[selected()]);
      else if(items.length && ['ArrowDown','ArrowUp'].includes(event.key))
        setSelected((selected()+items.length+(event.key==='ArrowDown'?1:-1))%items.length);
      else return;
      event.preventDefault();event.stopPropagation();
    }}>
      <input type="search" data-reference-search="" aria-label="参照するページを検索" value={query()} onInput={e=>find(e.currentTarget.value)}/>
      <button onClick={()=>dismiss()}>キャンセル</button>
      <Show when={results.state().error}><p role="alert">{results.state().error}</p></Show>
      <For each={results.state().value}>{(item,i)=><button aria-pressed={selected()===i()?'true':'false'} onClick={()=>dismiss(item)}>{item.title}</button>}</For>
    </div></Show>
    <Show when={context()} keyed>{position=>
      <RowMenu cleaned={props.cleaned} position={position} page={tree.status(position.node.parent_id??'')?.page??props.page}
        lines={lines} tree={tree} edit={props.edit} online={props.online} close={()=>setContext(undefined)}/>}
    </Show>
    <For each={projection().more}>{id=><More tree={tree} parent={id}/>}</For>
    <More tree={tree} parent={props.page.parent?.id??''}/>
  </div>;
}
