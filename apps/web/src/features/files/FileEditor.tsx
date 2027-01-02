import { createEffect, createSignal, onSettled, Show, useContext } from 'solid-js';
import { EditorState, Prec, Compartment, type Extension } from '@codemirror/state';
import { EditorView, keymap, lineNumbers, highlightActiveLine } from '@codemirror/view';
import { insertNewlineAndIndent, indentWithTab, simplifySelection } from '@codemirror/commands';
import { defaultHighlightStyle, syntaxHighlighting, bracketMatching, indentOnInput, foldGutter, foldKeymap } from '@codemirror/language';
import { searchKeymap, openSearchPanel, searchPanelOpen } from '@codemirror/search';
import { autocompletion, closeBrackets, closeBracketsKeymap, completionKeymap, completionStatus, acceptCompletion, type CompletionContext } from '@codemirror/autocomplete';
import { oneDark } from '@codemirror/theme-one-dark';
import { createTextEditor } from '../../shell/textEditor';
import { Snippets } from '../../shell/Snippets';
import { message } from '../../platform';
import { address, parent, segment, type Source } from './locations';
import { uploadFile } from './mutations';
import { MarkdownPreview, imageWidgets } from './FileMarkdown';
import { FileChat } from './FileChat';
import { fileRef, PointAction } from '../work/side/resourcePoint';
import css from './files.module.css';

async function language(ext:string):Promise<Extension> {
  switch (ext) {
    case 'ts': case 'tsx': case 'js': case 'jsx': case 'mjs': case 'cjs':
      return (await import('@codemirror/lang-javascript')).javascript({typescript:ext.startsWith('ts'),jsx:ext.endsWith('x')});
    case 'md': case 'mdx': case 'markdown': return (await import('@codemirror/lang-markdown')).markdown();
    case 'json': return (await import('@codemirror/lang-json')).json();
    case 'py': return (await import('@codemirror/lang-python')).python();
    case 'html': case 'htm': return (await import('@codemirror/lang-html')).html();
    case 'css': return (await import('@codemirror/lang-css')).css();
    default: return [];
  }
}

function heading(view:EditorView, delta:number) {
  const line = view.state.doc.lineAt(view.state.selection.main.head);
  const prefix = /^(#{0,6})[ \t]*/.exec(line.text);
  const level = prefix?.[1]?.length ?? 0;
  if (level + delta < 0 || level + delta > 6) return true;
  const next = level + delta ? '#'.repeat(level+delta)+' ' : '';
  const to = line.from+(prefix?.[0].length ?? 0);
  view.dispatch({changes:{from:line.from,to,insert:next},selection:{anchor:line.to + next.length - (to-line.from)}});
  return true;
}

const labels = {
  'Find':'検索','Replace':'置換','next':'次へ','previous':'前へ','all':'すべて','match case':'大文字と小文字を区別',
  'regexp':'正規表現','by word':'単語単位','replace':'置換','replace all':'すべて置換','close':'閉じる',
  'Go to line':'行へ移動','go':'移動','Fold line':'折りたたむ','Unfold line':'展開',
};

export default function FileEditor(props:{
  name:string; initial:string; busy:boolean; change:(text:string)=>void; source:Source; path:string;
  escape:(armOnly?:boolean)=>void;
  online:boolean; upload:(value:boolean)=>void; askDirty:(value:boolean)=>void;
}) {
  const snippets = useContext(Snippets);
  const [cursor,setCursor] = createSignal('1 行　1 列');
  const [warning,setWarning] = createSignal('');
  const [preview,setPreview] = createSignal(false);
  const [question,setQuestion] = createSignal<string>();
  const [uploading,setUploading] = createSignal(false);
  const markdown = () => /\.(md|mdx|markdown)$/i.test(props.name);
  let previewEl!:HTMLDivElement;
  let file!:HTMLInputElement;
  const controller = new AbortController();
  let sending = false;
  const mode = new Compartment(), lock = new Compartment();
  let host!:HTMLDivElement;
  let view:EditorView | undefined;
  function restore(editor:EditorView) {
    requestAnimationFrame(() => {
      const active = document.activeElement;
      if (view === editor && !preview() && host.isConnected &&
          (active === document.body || active === file || active?.matches('dialog,button[aria-label="閉じる"],a[download]'))) editor.focus();
    });
  }
  function editable(locked:boolean) {
    return [EditorState.readOnly.of(locked),EditorView.editable.of(!locked)];
  }
  function togglePreview() {
    if (!view || !markdown() || sending) return;
    const next = !preview();
    setPreview(next);
    onSettled(() => {
      if (next) previewEl?.focus({preventScroll:true});
      else { view?.requestMeasure(); view?.focus(); }
    });
  }
  function ask() {
    if (!view) return;
    const range = view.state.selection.main;
    setQuestion(view.state.sliceDoc(range.from,range.to));
  }
  async function insertImages(editor:EditorView, images:File[], pos?:number) {
    if (!images.length || sending || props.busy || !markdown() || preview() || !props.online) return;
    const signal = controller.signal;
    const root = {source:props.source,path:parent(props.path)};
    const {from,to} = editor.state.selection.main;
    const original = editor.state.doc;
    const references:string[] = [];
    sending = true; setUploading(true); props.upload(true); setWarning('');
    try {
      for (const image of images) {
        if (!image.type.startsWith('image/')) continue;
        signal.throwIfAborted();
        const name = segment(image.name);
        await uploadFile(root,{file:image},signal,false);
        const encoded = encodeURIComponent(name).replaceAll('(','%28').replaceAll(')','%29');
        references.push('![' + name.replaceAll('[','').replaceAll(']','') + '](' + encoded + ')');
      }
    } catch (err) {
      if (!signal.aborted) setWarning('画像の保存に失敗しました。' + message(err));
    } finally {
      sending = false;
      if (view === editor && !signal.aborted) {
        setUploading(false); props.upload(false);
        if (references.length && original === editor.state.doc && !props.busy) {
          const insert = references.join(editor.state.lineBreak);
          const start = pos ?? from;
          editor.dispatch({changes:{from:start,to:pos ?? to,insert},selection:{anchor:start + editor.state.toText(insert).length},
            userEvent:'input.paste',scrollIntoView:true});
        } else if (references.length) setWarning('画像を保存しました。本文が変わったため挿入を中止しました。');
        restore(editor);
      }
    }
  }
  function candidates(context:CompletionContext) {
    const word = context.matchBefore(/\S+/);
    if (!word || word.from === word.to) return null;
    const options = (snippets?.read() ?? []).filter(s=>s.prefix.startsWith(word.text))
      .map(s=>({label:s.prefix, detail:s.description ?? '', apply:s.body}));
    return options.length ? {from:word.from,options,filter:false as const} : null;
  }
  createEffect(()=>props.busy || uploading(), busy=>{
    if (!view) return;
    view.dispatch({effects:lock.reconfigure(editable(busy))});
    if (!busy) restore(view);
  });
  onSettled(()=>{
    const change = props.change;
    const ext = props.name.split('.').at(-1)?.toLowerCase() ?? '';
    const theme = document.documentElement.dataset.theme;
    const dark = theme === 'dark' || (theme !== 'light' && window.matchMedia?.('(prefers-color-scheme: dark)').matches);
    const separator = props.initial.includes('\r\n') && !/(?:^|[^\r])\n/.test(props.initial) ? '\r\n' : '\n';
    const editor = createTextEditor(host,props.initial,'ファイルの内容',[
        lock.of(editable(props.busy)), mode.of([]), ...(dark ? [oneDark] : []),
        EditorState.lineSeparator.of(separator), EditorState.phrases.of(labels),
        lineNumbers(),foldGutter(),
        highlightActiveLine(),indentOnInput(),bracketMatching(),closeBrackets(),syntaxHighlighting(defaultHighlightStyle,{fallback:true}),
        EditorState.languageData.of(() => [{autocomplete:candidates}]), autocompletion(),
        ...(markdown() ? [imageWidgets(props.source,props.path)] : []),
        keymap.of([
          {key:'Tab',run:acceptCompletion},
          ...closeBracketsKeymap,...completionKeymap,...searchKeymap,...foldKeymap,
          {key:'Enter',run:insertNewlineAndIndent,shift:insertNewlineAndIndent},indentWithTab,
        ]),
        Prec.highest(EditorView.domEventHandlers({
          paste(event,v) {
            const images = Array.from(event.clipboardData?.files ?? []).filter(item => item.type.startsWith('image/'));
            if (!markdown() || !images.length) return false;
            event.preventDefault();
            void insertImages(v,images);
            return true;
          },
          drop(event,v) {
            const images = Array.from(event.dataTransfer?.files ?? []).filter(item => item.type.startsWith('image/'));
            if (!markdown() || !images.length) return false;
            event.preventDefault();
            event.stopPropagation();
            void insertImages(v,images,v.posAtCoords({x:event.clientX,y:event.clientY}) ?? undefined);
            return true;
          },
          keydown(event,v){
          if (event.key === 'Escape' && !event.isComposing && event.keyCode !== 229 && !event.repeat) {
            if (completionStatus(v.state) || searchPanelOpen(v.state)) {
              // Let CodeMirror close the popup; this press still counts as
              // the first of the two Escapes that close the editor.
              props.escape(true);
              return false;
            }
            event.preventDefault();
            event.stopPropagation();
            simplifySelection(v);
            props.escape();
            return true;
          }
          if (!event.ctrlKey || !event.shiftKey || event.altKey || event.metaKey || event.isComposing || event.keyCode===229 ||
              v.state.readOnly || !['md','mdx','markdown'].includes(ext)) return false;
          if (event.code==='BracketLeft' || event.code==='BracketRight') return heading(v,event.code==='BracketRight'?1:-1);
          return false;
        }})),
        EditorView.updateListener.of(update=>{
          if (update.docChanged) change(update.state.sliceDoc());
          if (update.selectionSet || update.docChanged) {
            const head=update.state.selection.main.head, line=update.state.doc.lineAt(head);
            setCursor(line.number+' 行　'+(head-line.from+1)+' 列');
          }
        }),
    ]);
    view=editor;
    editor.focus();
    restore(editor);
    void language(ext).then(extension=>{
      if(view===editor) editor.dispatch({effects:mode.reconfigure(extension)});
    }).catch(()=>{if(view===editor)setWarning('構文の色分けを読み込めませんでした。');});
    return ()=>{controller.abort();view=undefined;editor.destroy();};
  });
  return <div class={css.editorSplit} onKeyDown={event => {
    if (!event.defaultPrevented && !event.isComposing && event.keyCode !== 229 && !event.altKey && event.shiftKey &&
        (event.ctrlKey || event.metaKey) && event.key.toLowerCase()==='v' && markdown() &&
        !(event.target instanceof HTMLTextAreaElement)) {
      event.preventDefault();
      if (!event.repeat) togglePreview();
    }
  }}>
    <div class={css.editorColumn}>
    <div class={css.codeHost} ref={host} hidden={preview()}/>
    <Show when={preview()}>
      <div class={css.markdown} ref={previewEl} tabindex="-1" aria-label="Markdownプレビュー" role="region">
        <MarkdownPreview text={props.initial} source={props.source} path={props.path}/>
      </div>
    </Show>
    <div class={css.tools}>
      <button class="outline" disabled={preview()} onClick={()=>{if(view)openSearchPanel(view);}}>検索・置換</button>
      <Show when={markdown()}>
        <button aria-pressed={preview()?'true':'false'} title="Markdownプレビュー（Ctrl＋Shift＋V）"
          aria-keyshortcuts="Control+Shift+V Meta+Shift+V" onClick={togglePreview}>{preview()?'編集に戻る':'プレビュー'}</button>
        <input ref={file} type="file" hidden multiple accept="image/*" aria-label="挿入する画像" onChange={event => {
          const files = Array.from(event.currentTarget.files ?? []); event.currentTarget.value='';
          if (view) void insertImages(view,files);
        }}/>
        <button disabled={props.busy || uploading() || preview()} onClick={() => file.click()}>{uploading()?'転送中…':'画像を挿入'}</button>
      </Show>
      <button disabled={preview()} aria-expanded={question() !== undefined ? 'true' : 'false'} onClick={ask}>AIに質問</button>
      <PointAction target={()=>view && fileRef(address(props.source,props.path),view)} disabled={preview()}/>
      <small role="status">{warning()}</small><span class={css.spacer}/><small>{cursor()}</small>
    </div>
    </div>
    <Show when={question() !== undefined}>
      <FileChat selected={question() ?? ''} source={props.source} path={props.path} name={props.name}
        online={props.online} dirty={props.askDirty} close={() => { setQuestion(undefined);view?.focus(); }}/>
    </Show>
  </div>;
}
