import { EditorSelection } from '@codemirror/state';
import { EditorView } from '@codemirror/view';
import { indentWithTab, insertNewline } from '@codemirror/commands';
import type { Direction } from './outlineActions';

function mark(view:EditorView,token:string) {
  view.dispatch(view.state.changeByRange(range=>{
    const value=view.state.sliceDoc(range.from,range.to);
    const start=range.from+token.length;
    return {changes:{from:range.from,to:range.to,insert:token+value+token},
      range:EditorSelection.range(start,start+value.length)};
  }));
}

interface Controls {
  deferEnter:()=>boolean;
  save:()=>void;
  move:(direction:Direction)=>void;
  expand:(open:boolean)=>void;
  open:()=>void;
  typed:()=>boolean;
  reference:()=>void;
}

export function editingKeys(control:Controls) {
  return [
    EditorView.domEventHandlers({keydown(event,view) {
      if (event.defaultPrevented || event.isComposing || event.keyCode===229 || view.composing) return false;
      const mod=event.ctrlKey||event.metaKey;
      const key=event.key.toLowerCase();
      const plain=!event.altKey && !mod;
      const dy=key==='arrowdown'?1:key==='arrowup'?-1:0;
      const dx=key==='arrowleft'?-1:key==='arrowright'?1:0;
      if (plain && key==='enter') {
        if (!event.repeat && !control.deferEnter()) insertNewline(view);
      } else if (mod && !event.altKey && !event.shiftKey && key==='s') control.save();
      else if (mod && !event.altKey && !event.shiftKey && key==='enter' && control.typed()) control.save();
      else if (mod && !event.altKey && !event.shiftKey && (key==='enter'||key==='.')) control.open();
      else if (mod && event.shiftKey && !event.altKey && key==='k') control.reference();
      else if (mod && !event.shiftKey && !event.altKey && ['b','i'].includes(key))
        mark(view,key==='b'?'**':'*');
      else if (plain && key==='tab') {
        if (control.typed()) (event.shiftKey?indentWithTab.shift:indentWithTab.run)?.(view);
        else control.move(event.shiftKey?'outdent':'indent');
      }
      else if (mod && event.altKey && !event.shiftKey && dy) control.move(dy>0?'down':'up');
      else if (mod && !event.altKey && !event.shiftKey && dx) control.expand(dx>0);
      else return false;
      event.preventDefault();
      event.stopPropagation();
      return true;
    }}),
  ];
}
