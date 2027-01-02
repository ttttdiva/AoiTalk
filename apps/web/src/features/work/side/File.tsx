import { EditorState } from '@codemirror/state';
import { EditorView, highlightActiveLine, lineNumbers } from '@codemirror/view';
import { createSignal, onSettled, Show } from 'solid-js';
import { ApiError } from '../../../platform';
import { createTextEditor } from '../../../shell/textEditor';
import { access, group, locationFromRoute, mediaRequest, mediaUrl } from '../../files/locations';
import { readText, type TextFile } from '../../files/mutations';
import { Empty } from '../Empty';
import { Failed } from '../Failed';
import { pointAt } from '../point';
import type { SideProps } from '../Side';
import { Resource } from './resource';
import { clip, fileRef } from './resourcePoint';
import { Visual } from './visual';
import css from './resource.module.css';

function Text(props:{path:string; file:TextFile; panel:SideProps}) {
  let host!:HTMLDivElement;
  const [selection,setSelection]=createSignal('');
  let view:EditorView;
  function point(anchor:Element|{x:number;y:number}) {
    pointAt(fileRef(props.path,view),{anchor});
  }
  function update(editor:EditorView) {
    const {line,end}=fileRef(props.path,editor);
    setSelection(line===end ? line+'行目' : line+'〜'+end+'行目');
  }
  onSettled(()=>{
    view=createTextEditor(host,props.file.content,'ファイルの内容',[
      EditorState.readOnly.of(true),EditorView.editable.of(false),
      EditorView.contentAttributes.of({tabindex:'0','aria-readonly':'true'}),
      lineNumbers({domEventHandlers:{mousedown:(editor,line,event)=>{
        if (!(event instanceof MouseEvent) || event.button!==0) return false;
        const base=editor.state.doc.lineAt(editor.state.selection.main.anchor);
        const anchor=event.shiftKey ? (base.from<=line.from ? base.from : base.to) : line.from;
        editor.dispatch({selection:{anchor,head:anchor<=line.from ? line.to : line.from}});
        editor.focus();
        point({x:event.clientX,y:event.clientY});
        return true;
      }}}),highlightActiveLine(),
      EditorView.updateListener.of(change=>{if (change.selectionSet) update(change.view);}),
      EditorView.domEventHandlers({keydown:event=>{
        if (event.isComposing || event.keyCode===229 || event.key!=='Enter') return false;
        const rect=view.coordsAtPos(view.state.selection.main.head);
        if (!event.repeat) point(rect ? {x:rect.left,y:rect.bottom} : host);
        return true;
      }}),
    ]);
    const target=props.panel.target;
    const {doc}=view.state;
    if (target?.kind==='file' && target.line && target.line<=doc.lines) {
      const anchor=doc.line(target.line).from;
      const head=doc.line(Math.min(target.end??target.line,doc.lines)).to;
      view.dispatch({selection:{anchor,head},effects:EditorView.scrollIntoView(anchor,{y:'center'})});
    }
    update(view);
    return ()=>view.destroy();
  });
  return <>
    <div class={css.tools}>
      <span>{props.file.truncated?'先頭のみ表示中　':''}{selection()}</span>
      <button onClick={event=>point(event.currentTarget)}>指す</button>
    </div>
    <div class={css.editor} ref={host}/>
  </>;
}

type Asset={url:string;kind:'image'|'video'|'audio'};
export default function File(props:SideProps) {
  // A made file is addressed by revision id. Never resolve it as a workspace path.
  const revision=()=>{
    if (!props.target) return props.id;
    const {work,route}=props.screen;
    return route.section==='work' && route.id && work?.chat(route.id).detail()?.made?.find(
      item=>item.kind==='file' && item.path===props.id)?.id;
  };
  return <Show when={revision()} keyed fallback={<WorkspaceFile {...props}/>}>{revisionId=>
    <Visual {...props} id={revisionId}>{view=>{
      const path=view.made.path||view.made.title;
      async function load(id:string,signal:AbortSignal) {
        const response=await view.api.content(id);
        const content=await response.text();
        signal.throwIfAborted();
        if (content.includes('\0')) throw new ApiError(422,'本文を文字で表示できません。');
        view.seen();
        return {content};
      }
      return <>
        <div class={css.tools}><strong>{path}</strong>{view.versions}</div>
        <Resource screen={props.screen} id={view.made.id} load={load}>{file=>
          file.content ? <Text path={path} panel={props} file={file}/> : <Empty>空のファイルです。</Empty>}
        </Resource>
      </>;
    }}</Visual>
  }</Show>;
}

function WorkspaceFile(props:SideProps) {
  const [failed,setFailed]=createSignal(false);
  async function load(id:string,signal:AbortSignal):Promise<(TextFile & {path:string})|Asset> {
    setFailed(false);
    const sub=id.startsWith('storage://')?'storage':id.startsWith('remote://')?'remote':undefined;
    const {source,path}=locationFromRoute({section:'files',id,...(sub && {sub})},props.screen.user);
    await access(source,signal,path);
    const entry={name:path.split('/').pop()!,path,directory:false,shortcut:false};
    const kind=group(entry);
    if (kind==='image' || kind==='audio' || kind==='video') {
      const request=mediaRequest(source,entry);
      if (request) return {url:await mediaUrl(request,signal),kind};
    }
    return {...await readText(source,entry,signal),path:id};
  }
  const [refresh,reload]=createSignal(0);
  return <Show when={refresh()+1} keyed>{_revision=>
    <Resource screen={props.screen} id={props.id} quote={props.target?.quote} load={load}>{file=>{
      if ('content' in file) return file.content ? <Text path={file.path} panel={props} file={file}/> : <Empty>空のファイルです。</Empty>;
      const fail=()=>setFailed(true);
      const name=props.id.split('/').pop()!;
      return <div class={css.panel}>
        <Show when={!failed()} fallback={<Failed reason="再生できませんでした。" retry={()=>reload(n=>n+1)}/>}>
          {file.kind==='image' ? <img alt={name} src={file.url} onError={fail}/> :
            file.kind==='video' ? <video controls playsinline aria-label={name} src={file.url} onError={fail}/> :
            <audio controls aria-label={name} src={file.url} onError={fail}/>}
          <button onClick={event=>pointAt({kind:'file',path:props.id,label:clip(name,300),quote:clip(props.id)},{anchor:event.currentTarget})}>指す</button>
        </Show>
      </div>;
    }}</Resource>}
  </Show>;
}
