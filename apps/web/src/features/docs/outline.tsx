import { createMemo, For } from 'solid-js';
import { hashFor } from '../../shell/routes';
import type { Lines } from './inline';
import type { Edit } from './editor';
import type { Branch, Doc } from './model';
import { follow, type OpenPage } from './navigation';
export {default as Outline} from './DocumentEditor';
import type { Tree } from './resources';
import { linkTarget, linkUrl } from './urlText';

// Resolve stored wiki links and inline styling as DOM nodes, never HTML.
const tokens = new RegExp(String.raw`(\[\[(?:node|task|user):[a-zA-Z0-9_-]+(?:\|[^\]\r\n]*)?]]|\[[^[\]\r\n]*\]\(${linkUrl}\)|\*\*[^*\n]+\*\*|\*[^*\n]+\*|\x60[^\x60\n]+\x60)`,'g');
const linkToken = new RegExp(String.raw`^\[([^\]\r\n]*)\]\((${linkUrl})\)$`);
export function Title(props: { value: string; open: OpenPage }) {
  const pieces = createMemo(() => props.value.split(tokens));
  return <For each={pieces()}>{(piece) => {
    const match = /^\[\[(node|task|user):([a-zA-Z0-9_-]+)(?:\|([^\]\r\n]*))?]]$/.exec(piece);
    const id = match?.[2];
    if (id && match?.[1]==='user')return <span class="doc-user">{match[3]||'ユーザー'}</span>;
    if (id && match?.[1]==='task')return <a href={hashFor('tasks',id)}>{match[3]||'タスク'}</a>;
    if (id) return <a href={hashFor('docs', id)} onClick={(event) => follow(event, id, props.open)}>{match?.[3] || '参照先'}</a>;
    const link = linkToken.exec(piece);
    if (link?.[2]) {
      try {
        const url = new URL(linkTarget(link[2]));
        if (!url.username && !url.password && ['https:','http:'].includes(url.protocol)) {
          return <a href={url.href} target="_blank" rel="noreferrer noopener">{link[1] || url.hostname}</a>;
        }
      } catch { /* A malformed URL remains selectable plain text. */ }
    }
    if (/^\*\*[^*\n]+\*\*$/.test(piece)) return <strong>{piece.slice(2,-2)}</strong>;
    if (/^\*[^*\n]+\*$/.test(piece)) return <em>{piece.slice(1,-1)}</em>;
    if (/^\x60[^\x60\n]+\x60$/.test(piece)) return <code>{piece.slice(1,-1)}</code>;
    return piece;
  }}</For>;
}

export interface OutlineProps {
  page: Branch;
  hiddenIds?: ReadonlySet<string>;
  tree: Tree;
  open: OpenPage;
  edit: Edit;
  online: boolean;
  projects: () => void;
  lines: Lines;
  cleaned: (node:Doc,ids:string[],warning?:string)=>void;
}
