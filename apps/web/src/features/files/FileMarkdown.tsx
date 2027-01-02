import { Decoration, type EditorView, ViewPlugin, WidgetType } from '@codemirror/view';
import { syntaxTree } from '@codemirror/language';
import { createMemo, For, Match, Switch } from 'solid-js';
import { closesFence, MessageBody } from '../chat/MessageBody';
import { createMediaUrl, group, join, mediaRequest, mediaUrl, parent, segment, type MediaRequest, type Source } from './locations';

// File content cannot turn a relative picture into an external request or a
// path in a different storage root. Non-image links remain editable as text.
export function picture(source:Source, file:string, value:string) {
  try {
    const parts = decodeURIComponent(value).replace(/^\.\//,'').split('/').map(segment);
    const name = parts.at(-1);
    if (!name || group({name,directory:false}) !== 'image') return;
    return mediaRequest(source,{name,path:join(parent(file),parts.join('/')),directory:false,shortcut:false});
  } catch { return; }
}
const pattern = /!\[([^\]\n]*)\]\(([^)\n]+)\)/g;

class Picture extends WidgetType {
  private static loading = new WeakMap<HTMLElement,AbortController>();
  constructor(readonly request:MediaRequest,readonly alt:string) { super(); }
  override eq(other:Picture) {
    return this.request.endpoint === other.request.endpoint && this.request.params === other.request.params && this.alt === other.alt;
  }
  toDOM() {
    const img = document.createElement('img');
    img.alt = this.alt;
    const controller = new AbortController();
    Picture.loading.set(img,controller);
    void mediaUrl(this.request,controller.signal).then(url => { img.src = url; }, () => { /* retain alt text */ });
    img.draggable = false;
    img.loading = 'lazy';
    return img;
  }
  override destroy(dom:HTMLElement) { Picture.loading.get(dom)?.abort(); }
  override ignoreEvent() { return false; }
}

export function imageWidgets(source:Source,file:string) {
  function visible(view:EditorView) {
    const ranges = [];
    for (const {from,to} of view.visibleRanges) {
      for (const match of view.state.doc.sliceString(from,to).matchAll(pattern)) {
        const start = from + match.index, end = start + match[0].length;
        if (view.state.selection.ranges.some(range => range.from < end && range.to > start)) continue;
        if (!syntaxTree(view.state).resolveInner(start + 1,1).node.parent?.name.includes('Image')) continue;
        const url = picture(source,file,match[2]!);
        if (url) ranges.push(Decoration.replace({widget:new Picture(url,match[1]!)}).range(start,end));
      }
    }
    return Decoration.set(ranges);
  }
  return ViewPlugin.define(view => ({
    decorations:visible(view),
    update(update) {
      if (update.docChanged || update.selectionSet || update.viewportChanged ||
          syntaxTree(update.state) !== syntaxTree(update.startState)) this.decorations = visible(update.view);
    },
  }),{decorations:plugin => plugin.decorations});
}

function PreviewImage(props:{request:MediaRequest; alt:string}) {
  const {url} = createMediaUrl(() => props.request);
  return <img src={url()} alt={props.alt} loading="lazy"/>;
}

export function MarkdownPreview(props:{text:string;source:Source;path:string}) {
  const blocks = createMemo(() => {
    const results:{text:string;image?:MediaRequest;level?:number}[] = [];
    let buffer = '', fence = '';
    function flush() {
      if (buffer.trim()) results.push({text:buffer});
      buffer = '';
    }
    for (const line of props.text.split(/\r?\n/)) {
      const marker = line.trim().match(/^(`{3,}|~{3,})/)?.[1];
      if (marker && (!fence || closesFence(line, fence))) fence = fence ? '' : marker;
      const heading = !fence && /^(#{1,6})\s+(.+)/.exec(line);
      if (heading) { flush(); results.push({text:heading[2]!,level:heading[1]!.length}); continue; }
      let start = 0;
      if (!fence) for (const match of line.matchAll(pattern)) {
        const url = picture(props.source,props.path,match[2]!);
        if (!url) continue;
        buffer += line.slice(start,match.index);
        flush(); results.push({image:url,text:match[1]!});
        start = match.index + match[0].length;
      }
      buffer += line.slice(start) + '\n';
    }
    flush();
    return results;
  });
  return <For each={blocks()} fallback={<p>空のファイルです。</p>}>{block =>
    <Switch fallback={<MessageBody text={block.text}/>}>
      <Match when={block.image}>{request => <PreviewImage request={request()} alt={block.text}/>}</Match>
      <Match when={block.level}><div role="heading" aria-level={block.level}>{block.text}</div></Match>
    </Switch>}
  </For>;
}
