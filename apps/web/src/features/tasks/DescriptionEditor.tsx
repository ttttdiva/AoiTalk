import { Compartment, EditorState, Prec, StateField, Transaction, type Range, type Text } from '@codemirror/state';
import { Decoration, EditorView, keymap, placeholder, WidgetType } from '@codemirror/view';
import { insertNewline } from '@codemirror/commands';
import { render } from '@solidjs/web';
import { createEffect, onSettled, untrack } from 'solid-js';
import { createTextEditor } from '../../shell/textEditor';
import { closesFence, Copy, MessageBody } from '../chat/MessageBody';
import css from './TaskDetail.module.css';

// Keep the source editable, including the input to diagrams and tables.
class Supplement extends WidgetType {
  private dispose?: () => void;
  constructor(readonly source:string, readonly copy=false) { super(); }
  override eq(other:Supplement) { return other.source===this.source && other.copy===this.copy; }
  toDOM(view:EditorView) {
    const host=document.createElement(this.copy?'span':'div');
    this.dispose=render(()=>this.copy ? <Copy text={this.source} label="コードをコピー"/> :
      <MessageBody text={this.source} onDiagramLoad={()=>view.requestMeasure()}/>,host);
    return host;
  }
  override destroy() { this.dispose?.(); }
}

// Decorations depend only on the document. A selection or focus change must
// never reveal punctuation, change wrapping or replace the editing surface.
function markdown(doc:Text) {
  const marks:Range<Decoration>[]=[];
  const hidden:Range<Decoration>[]=[];
  const hide=(from:number,to:number)=>hidden.push(Decoration.replace({}).range(from,to));
  for(let i=1;i<=doc.lines;i++) {
    const line=doc.line(i);
    const {from,text}=line;
    const fence=text.match(/^\s*(`{3,}|~{3,})(.*)$/u);
    if(fence) {
      const first=i;
      while(i<doc.lines && !closesFence(doc.line(i+1).text,fence[1]!)) i++;
      const code=i>first ? doc.sliceString(line.to+1,doc.line(i).to) : '';
      const closed=i<doc.lines;
      if(closed) i++;
      for(let n=first;n<=i;n++) marks.push(Decoration.line({class:css.fenced!}).range(doc.line(n).from));
      if(closed && /^mermaid$/i.test(fence[2]!.trim())) {
        marks.push(Decoration.widget({widget:new Supplement(doc.sliceString(from,doc.line(i).to)),block:true,side:1}).range(doc.line(i).to));
      } else marks.push(Decoration.widget({widget:new Supplement(code,true),side:1}).range(line.to));
      continue;
    }
    if(text.includes('|') && i<doc.lines && /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/u.test(doc.line(i+1).text)) {
      while(i<doc.lines && doc.line(i+1).text.includes('|')) i++;
      const end=doc.line(i).to;
      marks.push(Decoration.widget({widget:new Supplement(doc.sliceString(from,end)),block:true,side:1}).range(end));
      continue;
    }
    const prefix=text.match(/^(#{1,6}\s+|>\s?|[-*]\s)/u)?.[0];
    if(prefix) {
      const heading=prefix.startsWith('#');
      marks.push(Decoration.line({class:(heading?css.descHeading:prefix.startsWith('>')?css.quote:css.bullet)!,
        attributes:heading?{role:'heading','aria-level':'3'}:{}}).range(from));
      hide(from,from+prefix.length);
    }
    for(const m of text.matchAll(/\x60([^`\n]+)\x60|\*\*([^*\n]+)\*\*|\[([^\]\n]{1,256})\]\((https?:\/\/[^\s)]{1,2048})\)/giu)) {
      const [,code,strong,label,url]=m;
      const start=from+m.index;
      const left=start+(strong?2:1);
      const right=left+(code??strong??label)!.length;
      hide(start,left);
      marks.push(Decoration.mark({tagName:url?'a':strong?'strong':'code',
        attributes:url?{href:url,target:'_blank',rel:'noopener noreferrer nofollow',tabindex:'0'}:{}}).range(left,right));
      hide(right,start+m[0].length);
    }
  }
  return {all:Decoration.set([...marks,...hidden],true),hidden:Decoration.set(hidden,true)};
}

const formatting=StateField.define({
  create:state=>markdown(state.doc),
  update:(value,tr)=>tr.docChanged ? markdown(tr.newDoc) : value,
  provide:field=>[EditorView.decorations.from(field,value=>value.all),
    EditorView.atomicRanges.of(view=>view.state.field(field).hidden)],
});

function openLink(event:MouseEvent|KeyboardEvent) {
  const link=event.target instanceof Element && event.target.closest<HTMLAnchorElement>('a[href]');
  if (!link || !['http:','https:'].includes(link.protocol)) return false;
  event.preventDefault();
  window.open(link.href,'_blank','noopener,noreferrer');
  return true;
}

export function DescriptionEditor(props:{
  label?:string; value:string; locked:boolean; focus:()=>void; change:(value:string)=>void;
  compose:()=>void; composed:(value:string)=>void; key:(event:KeyboardEvent)=>void;
  blur:(event:FocusEvent)=>void; images:(view:EditorView,images:File[])=>void;
}) {
  let host!:HTMLDivElement;
  let view:EditorView|undefined;
  const lock=new Compartment();
  const editable=(locked:boolean)=>[EditorView.editable.of(!locked),EditorState.readOnly.of(locked)];
  let syncing=false;
  createEffect(()=>props.locked,locked=>view?.dispatch({effects:lock.reconfigure(editable(locked))}));
  createEffect(()=>props.value,value=>{
    if(!view || view.state.sliceDoc()===value) return;
    syncing=true;
    try { view.dispatch({changes:{from:0,to:view.state.doc.length,insert:value},annotations:Transaction.addToHistory.of(false)}); }
    finally { syncing=false; }
  });
  // Mount after Solid commits the dialog so CodeMirror can measure the
  // connected host before paint. A task may close in the same turn.
  onSettled(()=>{
    let disposed=false;
    queueMicrotask(()=>{ if(!disposed) untrack(mount); });
    return ()=>{disposed=true;view?.destroy();view=undefined;};
  });
  function mount() {
    view=createTextEditor(host,props.value,props.label ?? 'タスクの説明',[
      lock.of(editable(props.locked)), formatting, placeholder('説明を追加…'),
      EditorView.contentAttributes.of({'data-edit-field':'description'}),
      Prec.highest(EditorView.domEventHandlers({
        focus() { props.focus(); return false; },
        blur(event) { props.blur(event); return false; },
        compositionstart() { props.compose(); return false; },
        compositionend(_,v) { props.composed(v.state.sliceDoc()); return false; },
        click(event) {
          // Single clicks place the caret, including inside the link label.
          return (event.ctrlKey || event.metaKey) && openLink(event);
        },
        keydown(event) {
          if (event.key==='Enter' && !event.isComposing && !event.repeat && openLink(event)) return true;
          props.key(event);
          return event.defaultPrevented;
        },
        paste(event,v) {
          const images=Array.from(event.clipboardData?.items??[]).filter(item=>item.kind==='file' && item.type.startsWith('image/'))
            .flatMap(item=>item.getAsFile()??[]);
          if(!images.length) return false;
          event.preventDefault();
          if(!v.state.readOnly) props.images(v,images);
          return true;
        },
        drop(event,v) {
          const files=Array.from(event.dataTransfer?.files??[]);
          if(!files.length || !files.every(file=>file.type.startsWith('image/'))) return false;
          event.preventDefault();
          event.stopPropagation();
          if(!v.state.readOnly) props.images(v,files);
          return true;
        },
      })),
      keymap.of([{key:'Enter',run:insertNewline,shift:insertNewline}]),
      EditorView.updateListener.of(update=>{
        if(update.docChanged && !syncing) props.change(update.state.sliceDoc());
      }),
    ]);
  }
  return <div ref={host} class={css.descriptionField}/>;
}
