import { EditorSelection, EditorState, Prec, type Extension, type SelectionRange, type Transaction } from '@codemirror/state';
import { EditorView, keymap, rectangularSelection, crosshairCursor, drawSelection, dropCursor } from '@codemirror/view';
import { history, historyKeymap, defaultKeymap } from '@codemirror/commands';
import { selectNextOccurrence } from '@codemirror/search';

const segments = new Intl.Segmenter('ja',{granularity:'grapheme'});
function columns(text:string) {
  const starts = Array.from(segments.segment(text),part=>part.index);
  starts.push(text.length);
  return starts;
}

// A preferred column survives moving across a shorter line. Use graphemes so
// Japanese combining marks and emoji are never split by a vertical move.
function step(view:EditorView,range:SelectionRange,delta:number,extend:boolean) {
  const doc=view.state.doc, line=doc.lineAt(range.head);
  const at=line.number+delta;
  if (at<1 || at>doc.lines) return range;
  const next=doc.line(at);
  const col=range.goalColumn ?? columns(line.text).findIndex(x=>x>=range.head-line.from);
  const p=next.from+(columns(next.text)[col] ?? next.length);
  return EditorSelection.range(extend ? range.anchor : p,p,col);
}

function vertical(view:EditorView,delta:number,extend:boolean,add:boolean) {
  const current=view.state.selection;
  const ranges=current.ranges.map(r=>step(view,r,delta,extend));
  const selection=add ? current.addRange(ranges[current.mainIndex]!,true) :
    EditorSelection.create(ranges,current.mainIndex);
  view.dispatch({selection,scrollIntoView:true,userEvent:'select'});
}

// All text surfaces share a single interaction model. Domain extensions
// decide how to persist edits and how Enter and Tab affect structure.
export function createTextEditor(parent:HTMLElement, doc:string, label:string, extensions:Extension[],
  accept?:(transaction:Transaction)=>boolean) {
  const movement=EditorView.domEventHandlers({
    mousedown(event,view) {
      // Alt starts a rectangle even when the pointer is over selected text.
      // Collapse before the browser can start dragging that text instead.
      if(event.button!==0 || !event.altKey || view.state.selection.main.empty)return false;
      const anchor=view.posAtCoords({x:event.clientX,y:event.clientY});
      if(anchor!==null)view.dispatch({selection:{anchor},userEvent:'select.pointer'});
      return false;
    },
    keydown: move,
  });
  function move(event:KeyboardEvent,view:EditorView) {
      if (event.defaultPrevented || event.isComposing || event.keyCode===229 || view.composing) return false;
      const mod=event.ctrlKey||event.metaKey;
      const key=event.key.toLowerCase();
      const plain=!event.altKey && !mod;
      const dy=key==='arrowdown'?1:key==='arrowup'?-1:0;
      const dx=key==='arrowleft'?-1:key==='arrowright'?1:0;
      if (!mod && event.altKey && !event.shiftKey && (dy||dx)) {
        if (dy) vertical(view,dy,false,true);
        else {
          const current=view.state.selection;
          const next=view.moveByChar(current.main,dx>0);
          view.dispatch({selection:current.addRange(next,true),scrollIntoView:true,userEvent:'select'});
        }
      } else if (plain && dy) {
        vertical(view,dy,event.shiftKey,false);
      } else return false;
      event.preventDefault();
      event.stopPropagation();
      return true;
  }
  return new EditorView({parent,doc,
    dispatchTransactions(transactions,view) {
      if (!accept || transactions.every(accept)) view.update(transactions);
    },
    extensions:[
    EditorState.allowMultipleSelections.of(true), EditorView.lineWrapping,
    EditorView.contentAttributes.of({'aria-label':label,'aria-multiline':'true',spellcheck:'false'}),
    drawSelection(),dropCursor(),rectangularSelection({eventFilter:event=>event.button===0 && event.altKey}),
    crosshairCursor({key:'Alt'}),history(),
    ...extensions,
    // Claim Alt+arrows before CodeMirror's move-line and syntax bindings.
    // Ordinary arrows still belong to open completion menus and domain handlers.
    Prec.highest(EditorView.domEventHandlers({
      keydown(event,view) {
        if (!event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return false;
        return move(event,view);
      },
    })),
    movement,
    keymap.of([
      {key:'Ctrl-l',run(view){
        const line=view.state.doc.lineAt(view.state.selection.main.head);
        view.dispatch({selection:{anchor:line.from,head:Math.min(line.to+1,view.state.doc.length)}});
        return true;
      }},
      {key:'Ctrl-d',run:selectNextOccurrence},
      ...historyKeymap,...defaultKeymap.filter(entry=>!entry.key?.endsWith('Enter')),
    ]),
  ]});
}
