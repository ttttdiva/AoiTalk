import { type Range } from '@codemirror/state';
import { Decoration, type EditorView, WidgetType } from '@codemirror/view';
import { apiUrl } from '../../platform';
import { hashFor } from '../../shell/routes';
import { isProjectList, label, projectWithoutVisibleChildren, type Attachment } from './model';
import type { Row } from './documentBuffer';
import type { Tree } from './resources';
import { linkTarget, linkUrl } from './urlText';

interface Events {
  toggle:(row:Row)=>void;
  prefetch:(id:string)=>void;
  cancelPrefetch:(id:string)=>void;
  query:(row:Row)=>void;
  panelId:()=>string;
  rowKey:(row:Row,event:KeyboardEvent)=>void;
  check:(row:Row)=>void;
  projects:()=>void;
  copy:(text:string)=>void;
  removeAttachment:(item:Attachment)=>void;
}

class Margin extends WidgetType {
  readonly queryOpen:boolean;
  constructor(readonly row:Row,readonly expanded:boolean,readonly actions:Events) {
    super();
    this.queryOpen=row.node?.node_type==='search' && actions.panelId()===row.id;
  }
  override eq(other:Margin) {return this.queryOpen===other.queryOpen && this.row.node===other.row.node && this.row.children===other.row.children &&
    this.expanded===other.expanded && this.row.depth===other.row.depth && this.row.text===other.row.text;}
  toDOM() {
    const {row,actions}=this;
    const el=document.createElement('span'); el.className='doc-margin';
    const node=row.node;
    if (!node) return el;
    const name=label(node)||'空行';
    el.tabIndex=0;
    el.dataset.rowControl=row.id;
    el.setAttribute('role','group');
    el.setAttribute('aria-label',name+(row.writable?'を編集':'（閲覧のみ）'));
    el.onkeydown=event=>{ if(event.target===el)actions.rowKey(row,event); };
    function button(title:string,icon:string,action:(event:MouseEvent)=>void) {
      const b=document.createElement('button');
      b.type='button'; b.title=title; b.setAttribute('aria-label',title);
      b.textContent=icon; b.onclick=action; el.appendChild(b);
      return b;
    }
    if (node.node_type==='search') {
      const toggle=button(name+'の検索結果を'+(this.queryOpen?'閉じる':'表示'),this.queryOpen?'⌄':'⌕',()=>actions.query(row));
      toggle.setAttribute('aria-expanded',String(this.queryOpen));
      toggle.onkeydown=e=>e.stopPropagation();
    }
    if (row.content) button(name+'の本文をコピー','⧉',()=>actions.copy(row.text));
    if (row.pageBody) return el;
    if (node.display_props?.show_checkbox===true || node.body_json?.block_type==='checkbox') {
      const box=document.createElement('input');box.type='checkbox';
      box.checked=(node.display_props?.checked??node.body_json?.checked)===true;
      box.disabled=!row.writable;box.setAttribute('aria-label',name+' のチェック');
      box.onclick=event=>{event.preventDefault();actions.check(row);};
      el.appendChild(box);
    }
    if (row.children) {
      const expandBtn=button(name+(this.expanded?'の下を閉じる':'の下を表示'),this.expanded?'⌄':'›',()=>actions.toggle(row));
      expandBtn.className='doc-toggle';
      expandBtn.setAttribute('aria-expanded',String(this.expanded));
      expandBtn.onpointerenter=()=>{if(!this.expanded)actions.prefetch(row.id);};
      expandBtn.onpointerleave=()=>actions.cancelPrefetch(row.id);
      expandBtn.onfocus=()=>{if(!this.expanded)actions.prefetch(row.id);};
      expandBtn.onblur=()=>actions.cancelPrefetch(row.id);
    }
    return el;
  }
}

class InlineLoading extends WidgetType {
  constructor(readonly nodeId:string,readonly depth:number){super();}
  override eq(other:InlineLoading){return this.nodeId===other.nodeId && this.depth===other.depth;}
  toDOM(){
    const el=document.createElement('div');
    el.className='doc-inline-loading';
    el.dataset.inlineLoading=this.nodeId;
    el.setAttribute('role','status');
    el.style.paddingLeft=(4.6+this.depth*1.4)+'em';
    const bar=document.createElement('span');
    bar.className='doc-inline-loading-bar';
    bar.setAttribute('aria-hidden','true');
    const text=document.createElement('span');
    text.textContent='読み込み中…';
    el.append(bar,text);
    return el;
  }
}

class Caption extends WidgetType {
  constructor(readonly text:string){super();}
  override eq(other:Caption){return other.text===this.text;}
  toDOM(){const span=document.createElement('span');span.className='doc-caption';span.textContent=this.text;return span;}
}

class Bookmark extends WidgetType {
  constructor(readonly title:string,readonly url:URL){super();}
  override eq(other:Bookmark){return this.title===other.title && this.url.href===other.url.href;}
  toDOM(){
    const anchor=document.createElement('a');
    anchor.className='doc-bookmark';
    anchor.href=this.url.href;
    anchor.rel='noopener noreferrer';
    anchor.target='_blank';
    anchor.title=this.url.href;
    anchor.setAttribute('aria-label','ブックマークを開く '+this.title);
    const title=document.createElement('strong');
    title.textContent=this.title;
    const detail=document.createElement('small');
    detail.textContent=this.url.hostname+this.url.pathname;
    anchor.append(title,detail);
    return anchor;
  }
}

// Attachments belong to a node, so they render in the flow directly under
// that node's row (block widget after the row, before the next row).
class Attachments extends WidgetType {
  constructor(readonly nodeId:string,readonly items:Attachment[],readonly depth:number,
    readonly writable:boolean,readonly actions:Events) { super(); }
  override eq(other:Attachments) {
    return this.nodeId===other.nodeId && this.items===other.items &&
      this.depth===other.depth && this.writable===other.writable;
  }
  toDOM(view:EditorView) {
    const {actions}=this;
    const box=document.createElement('div');
    box.className='doc-attachments';
    box.dataset.attachmentsFor=this.nodeId;
    for (const item of this.items) {
      const path=apiUrl('/api/docs/attachments/'+encodeURIComponent(item.id));
      const image=item.media_kind==='image' || item.mime_type?.startsWith('image/');
      const wrap=document.createElement('div');
      wrap.className='doc-attachment';
      const link=document.createElement('a');
      link.href=path;
      link.dataset.attachment=item.id;
      if (image) {
        link.className='doc-attachment-image';
        link.target='_blank'; link.rel='noopener noreferrer';
        link.title=item.file_name+'（原寸を開く）';
        const img=document.createElement('img');
        img.src=path+'/thumbnail?w=960';
        img.alt=item.alt_text || item.file_name;
        img.loading='lazy';
        img.onload=()=>view.requestMeasure();
        if (item.width && item.height) { img.width=item.width; img.height=item.height; }
        link.appendChild(img);
        wrap.appendChild(link);
        if (item.caption) {
          const caption=document.createElement('div');
          caption.className='doc-attachment-caption';
          caption.textContent=item.caption;
          wrap.appendChild(caption);
        }
      } else {
        link.className='doc-attachment-file';
        link.download=item.file_name;
        link.textContent=item.file_name;
        const size=document.createElement('small');
        size.textContent=' '+item.size_bytes.toLocaleString('ja-JP')+' B';
        link.appendChild(size);
        wrap.appendChild(link);
      }
      if (this.writable) {
        const remove=document.createElement('button');
        remove.type='button';
        remove.className='doc-attachment-remove';
        remove.textContent='削除';
        remove.setAttribute('aria-label',item.file_name+'を削除');
        remove.onclick=event=>{event.preventDefault();event.stopPropagation();actions.removeAttachment(item);};
        wrap.appendChild(remove);
      }
      box.appendChild(wrap);
    }
    return box;
  }
}

function bookmarkWidget(row:Row) {
  const data=row.node?.body_json?.bookmark;
  if(!data || typeof data!=='object' || !('url' in data) || typeof data.url!=='string' ||
    !('title' in data) || typeof data.title!=='string' || !data.title.trim() ||
    row.text!==data.title+' '+data.url)return;
  try {
    const url=new URL(data.url);
    if(!url.username && !url.password && ['https:','http:'].includes(url.protocol))return new Bookmark(data.title,url);
  } catch { /* Unsupported or incomplete bookmarks stay editable as text. */ }
}

const richTokens=new RegExp(String.raw`\[\[(node|task|user):([a-zA-Z0-9_-]+)(?:\|([^\]\r\n]*))?]]|\[([^\]\r\n]+)\]\((${linkUrl})\)|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*|\x60([^\x60\n]+)\x60`,'g');

function rich(ranges:Range<Decoration>[],text:string,start:number) {
  for (const m of text.matchAll(richTokens)) {
    const [,kind,id,alias,caption,url,strong,em,code]=m;
    const from=start+m.index, to=from+m[0].length;
    const value=alias||id||caption||strong||em||code;
    if (!value) continue;
    let attributes:Record<string,string>={};
    if (url) {
      try {
        const parsed=new URL(linkTarget(url));
        if (parsed.username||parsed.password||!['https:','http:'].includes(parsed.protocol)) continue;
        attributes={href:parsed.href,target:'_blank',rel:'noreferrer noopener'};
      } catch {continue;}
    }
    if(id) attributes=kind==='task'?{href:hashFor('tasks',id),'data-task-reference':id,tabindex:'0',contenteditable:'false'}:
      kind==='user'?{class:'doc-user',title:'ユーザー'}:{href:hashFor('docs',id),'data-reference':id};
    const left=from+(id && kind ? kind.length+3+(alias?id.length+1:0) : strong ? 2 : 1);
    const right=left+value.length;
    if (left>from) ranges.push(Decoration.replace({}).range(from,left));
    ranges.push(Decoration.mark({tagName:kind==='user'?'span':id||url?'a':strong?'strong':em?'em':'code',attributes}).range(left,right));
    if (right<to) ranges.push(Decoration.replace({}).range(right,to));
  }
}

export function decorate(rows:Row[],expanded:Set<string>,tree:Tree,actions:Events,active:Set<string>,
  attachments:ReadonlyMap<string,Attachment[]>=new Map(),pageId='',pageWritable=false,online=false) {
  const ranges:Range<Decoration>[]=[];
  // The page node's own attachments have no finer position than the page
  // title itself, so they sit in the flow at the head of the body (no
  // section heading), unless the page body row already carries them.
  const pageItems=pageId && !rows.some(row=>row.id===pageId) ? attachments.get(pageId) : undefined;
  if (pageItems?.length) ranges.push(Decoration.widget({
    widget:new Attachments(pageId,pageItems,0,pageWritable&&online,actions),block:true,side:-1}).range(0));
  let from=0;
  const branchCache=new Map<string,ReturnType<Tree['status']>>();
  const statusOf=(id:string)=>{
    if (branchCache.has(id)) return branchCache.get(id);
    const value=tree.status(id);
    branchCache.set(id,value);
    return value;
  };
  for (const row of rows) {
    const node=row.node;
    const branch=statusOf(row.parent)?.page;
    const children=node && branch && isProjectList(node,branch.parent);
    // Descriptions are page metadata. Inline widgets distort wrapping and caret positions.
    const caption=!row.pageBody && node && branch && projectWithoutVisibleChildren(node,branch) ? '表示できる子ページなし' : '';
    const attrs={'data-outline-block':row.id,'data-outline-line':row.id,'data-outline-parent':row.parent,
      'data-kind':String(node?.body_json?.block_type??'paragraph'),'data-readonly':String(!row.writable),
      style:'padding-left:'+(4.6+row.depth*1.4)+'em'};
    ranges.push(Decoration.line({attributes:attrs}).range(from));
    const isExpanded=expanded.has(row.id);
    if (node) ranges.push(Decoration.widget({widget:new Margin(row,isExpanded,actions),side:-1}).range(from));
    if (children) ranges.push(Decoration.mark({tagName:'a',attributes:{href:'#/projects','data-project-list':'true'}}).range(from,from+row.text.length));
    else if (row.content) {
      for (const m of row.text.matchAll(/\n/g)) ranges.push(Decoration.line({attributes:attrs}).range(from+m.index+1));
    } else if (!active.has(row.id)) {
      const bookmark=bookmarkWidget(row);
      if(bookmark)ranges.push(Decoration.replace({widget:bookmark}).range(from,from+row.text.length));
      else rich(ranges,row.text,from);
    }
    if (caption) ranges.push(Decoration.widget({widget:new Caption(caption),side:1}).range(from+row.text.length));
    const items=row.id ? attachments.get(row.id) : undefined;
    if (items?.length) ranges.push(Decoration.widget({
      widget:new Attachments(row.id,items,row.depth,row.writable&&online,actions),side:1,
    }).range(from+row.text.length));
    if (row.children && isExpanded) {
      const childState=statusOf(row.id);
      if (childState?.loading && !childState.page) {
        ranges.push(Decoration.widget({
          widget:new InlineLoading(row.id,row.depth+1),block:true,side:1,
        }).range(from+row.text.length));
      }
    }
    from+=row.text.length+1;
  }
  return Decoration.set(ranges,true);
}

export function contextRow(event:MouseEvent,view:EditorView) {
  const line=event.target instanceof Element && event.target.closest<HTMLElement>('[data-outline-block]');
  if (line) return line.dataset.outlineBlock;
  return view.dom.contains(event.target as Node) ? '' : undefined;
}
