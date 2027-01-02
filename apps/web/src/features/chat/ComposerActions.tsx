import { showDropdown, showModal } from '../../shell/layers';
import { createSignal, createUniqueId, For, onSettled, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { api, ApiError, json, message } from '../../platform';
import { profiles, type Profile } from './conversation';
import { Glyph, type GlyphName } from './MessageBody';
import style from './chat.module.css';

const profileIcons: Record<Profile, GlyphName> = {
  chat: 'chat',
  assisted_work: 'assist',
  autonomous_work: 'auto',
  review: 'review',
};

// Display text only: the backend profiles and permissions stay unchanged.
const profileDescriptions: Record<Profile, string> = {
  chat: '通常の会話です。作成や編集もでき、削除など取り返しのつかない操作だけ確認します。',
  assisted_work: '作業を手伝います。作成や編集ができ、削除などは確認します。',
  autonomous_work: '自律的に作業を進めます。確認の既定は自動承認ですが、権限の範囲は変わりません。',
  review: '読み取り専用です。調べて確認できますが、変更はできません。',
};

export function storedProfile(actor:string): Profile {
  try {
    const stored = localStorage.getItem('aoitalk-generation-profile:' + actor);
    if (stored && Object.hasOwn(profiles,stored)) return stored as Profile;
  } catch { /* Storage can be disabled. */ }
  return 'chat';
}

export function ComposerDialog(props:{anchor?:()=>HTMLElement|undefined;title:string;close:()=>void;children:JSX.Element;shortcut?:(key:string)=>void}) {
  let dialog!: HTMLDialogElement;
  onSettled(() => {
    const anchor=props.anchor?.();
    const cleanup=anchor?showDropdown(dialog,anchor):undefined;
    if(!anchor)showModal(dialog);
    dialog.querySelector<HTMLElement>('[aria-checked="true"],[data-first]')?.focus();
    return cleanup ?? (()=>dialog.close());
  });
  return <dialog ref={dialog} class={[style.dialog, style.composerDialog]} aria-label={props.title}
    onCancel={e => { e.preventDefault(); props.close(); }}
    onKeyDown={e => {
      if (!props.shortcut || e.defaultPrevented || e.isComposing || e.keyCode === 229 || e.altKey || e.ctrlKey || e.metaKey) return;
      const buttons = Array.from(dialog.querySelectorAll<HTMLButtonElement>('button[data-choice]:enabled'));
      const current = buttons.indexOf(document.activeElement as HTMLButtonElement);
      if (['ArrowDown','ArrowUp','Home','End'].includes(e.key) && buttons.length) {
        e.preventDefault();
        const index = e.key === 'Home' ? 0 : e.key === 'End' ? buttons.length - 1 :
          (current + (e.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length;
        buttons[index]?.focus();
      } else if (!e.repeat && e.key.length === 1 && /^[a-z]$/i.test(e.key)) {
        e.preventDefault();
        props.shortcut(e.key.toUpperCase());
      }
    }}>
    <header><h2>{props.title}</h2><button type="button" onClick={() => props.close()}>閉じる</button></header>
    {props.children}
  </dialog>;
}

export function ProfileMenu(props:{anchor:()=>HTMLElement;value:Profile;choose:(profile:Profile)=>void;close:()=>void}) {
  const keys = Object.keys(profiles) as Profile[];
  const descriptionId = createUniqueId();
  return <ComposerDialog anchor={props.anchor} title="動作モード" close={props.close} shortcut={key => {
    const match = keys.find(id => profiles[id][1] === key);
    if (match) props.choose(match);
  }}>
    <div role="radiogroup" aria-label="応答の動作">
      <For each={keys}>{id =>
        <button type="button" data-choice role="radio" aria-checked={props.value === id ? 'true':'false'}
          aria-describedby={`${descriptionId}-${id}`}
          onClick={() => props.choose(id)}>
          <Glyph icon={profileIcons[id]} />
          <span class={style.choiceText}>
            <span class={style.choiceLabel}>{profiles[id][0]}
              {id === 'review' && <span class={style.readonlyBadge}>読み取り専用</span>}
            </span>
            <span id={`${descriptionId}-${id}`} class={style.profileHint}>{profileDescriptions[id]}</span>
          </span>
          <kbd>{profiles[id][1]}</kbd>
        </button>}
      </For>
    </div>
  </ComposerDialog>;
}

export interface Candidate {id:string;label:string;score:number}
export function validateIntent(data:{model:string;candidates:Candidate[]}) {
  const rows = data?.candidates;
  if (typeof data?.model !== 'string' || !Array.isArray(rows) || rows.length < 2 || rows.length > 32 ||
      rows.some(c => !c || typeof c.id !== 'string' || !/^[a-z_]{1,40}$/.test(c.id) ||
        typeof c.label !== 'string' || !c.label.trim() || c.label.length > 80 || /[[\]\r\n]/.test(c.label) ||
        !Number.isFinite(c.score) || c.score < 0 || c.score > 1) || new Set(rows.map(c => c.id)).size !== rows.length)
    throw new ApiError(502,'意図候補を確認できませんでした。');
  return rows.toSorted((a,b) => b.score-a.score);
}
export function IntentDialog(props:{
  text:string; session:string; project:string|undefined; close:()=>void; choose:(candidate:Candidate)=>void;
}) {
  const [rows,setRows] = createSignal<Candidate[]>([]);
  const [selected,setSelected] = createSignal<Candidate>();
  const [error,setError] = createSignal('');
  const abort = new AbortController();
  async function load() {
    setError('');
    try {
      const result = await api<{model:string;candidates:Candidate[]}>('/api/chat/intent-candidates',{
        ...json('POST',{text:props.text,session_id:props.session || null,project_id:props.project ?? null}),
        signal:abort.signal,
      });
      if (!abort.signal.aborted) setRows(validateIntent(result));
    } catch (reason) { if (!abort.signal.aborted) setError(message(reason)); }
  }
  onSettled(() => { void load(); return () => abort.abort(); });
  return <ComposerDialog title="意図確認" close={props.close}>
    <Show when={error()}><p role="alert">{error()}</p><button onClick={() => void load()}>再試行</button></Show>
    <Show when={!error() && !rows().length}><p role="status">候補を取得中…</p></Show>
    <For each={rows()}>{candidate =>
      <label><input type="radio" name="chat-intent" checked={selected()?.id === candidate.id}
        onChange={() => setSelected(candidate)} />{candidate.label}<small>{Math.round(candidate.score*100)}%</small></label>}
    </For>
    <div class={style.dialogActions}>
      <button type="button" onClick={() => props.close()}>キャンセル</button>
      <button class="primary" type="button" disabled={!selected()} onClick={() => {
        const choice = selected();
        if (choice) props.choose(choice);
      }}>この意図で送信</button>
    </div>
  </ComposerDialog>;
}

export function AttachmentPreview(props:{file:File;close:()=>void}) {
  const [url,setUrl] = createSignal('');
  const [text,setText] = createSignal('');
  const [error,setError] = createSignal('');
  const image = () => /^image\/(png|jpe?g|gif|webp|avif|bmp)$/i.test(props.file.type);
  const video = () => /^video\/(mp4|webm|ogg)$/i.test(props.file.type);
  const audio = () => /^audio\//i.test(props.file.type);
  onSettled(() => {
    const file = props.file;
    let closed = false;
    if (image() || video() || audio()) {
      const src = URL.createObjectURL(file);
      setUrl(src);
      return () => URL.revokeObjectURL(src);
    }
    if (/^text\//i.test(file.type) || /\.(md|txt|json|csv|log)$/i.test(file.name)) {
      const max = 128 * 1024;
      void file.slice(0,max).text().then(value => { if (!closed) setText(value + (file.size>max ? '\n…' : '')); })
        .catch(() => { if (!closed) setError('ファイルを読み込めませんでした。'); });
    } else setError('この形式のプレビューはありません。');
    return () => { closed = true; };
  });
  return <ComposerDialog title="添付のプレビュー" close={props.close}>
    <p>{props.file.name}　{props.file.size.toLocaleString()} バイト</p>
    <Show when={url()}>{src => <>
      <Show when={image()}><img alt={props.file.name} src={src()}/></Show>
      <Show when={video()}><video controls src={src()}/></Show>
      <Show when={audio()}><audio controls src={src()}/></Show>
    </>}</Show>
    <Show when={text()}><pre>{text()}</pre></Show>
    <Show when={error()}><p role="status">{error()}</p></Show>
  </ComposerDialog>;
}
