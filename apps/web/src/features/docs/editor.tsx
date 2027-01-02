import { SingleDateField } from '../../DateField';
import { showDropdown, showModal } from '../../shell/layers';
import { createMemo, createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';
import { ApiError, type ScreenProps } from '../../platform';
import { browse, describe, properties, save, type Change } from './api';
import {
  destinationError, draftFrom, fieldInput, formatTime, label, newNode, patchFor, titleError, typedBlock,
  type Doc, type Field, type FieldValue, type Kind, type Revision, type Tag,
} from './model';
import { Finder, Glyph } from './navigation';
import { createRequest } from './resources';
import s from './docs.module.css';

type TextEdit =
  | { type: 'create'; id: string; parent: Doc | null }
  | { type: 'edit'; node: Doc; revision?: Revision };
export type FieldEdit = { type: 'field'; anchor?:HTMLButtonElement; proposal?: string; node: Doc; field: Field; before: FieldValue | undefined; required: boolean };
export type Editor =
  | TextEdit
  | FieldEdit
  | { type: 'move'; node: Doc; keep?: boolean; anchor?: HTMLElement }
  | { type: 'delete'; node: Doc }
  | { type: 'aliases'; node: Doc; anchor?: HTMLElement }
  | { type: 'add'; node: Doc }
  | { type: 'remove'; node: Doc; tag: Tag };

export type Edit = (editor: Editor) => void;

export function createPage(parent: Doc | null): Editor {
  return { type: 'create', parent, id: crypto.randomUUID() };
}

interface FormProps {
  commit: (change: Change) => void;
}

function titleFor(editor: Editor) {
  switch (editor.type) {
    case 'create': return editor.parent ? '段落を追加' : '新規ページ';
    case 'edit': return editor.revision ? '履歴をもとに編集' : '内容を編集';
    case 'move': return '移動先を選択';
    case 'aliases': return 'エイリアス編集';
    case 'delete': return 'ページを完全に削除';
    case 'add': return 'タグを付ける';
    case 'remove': return 'タグを外す';
    case 'field': return '属性を編集';
  }
}

function TextForm(props: FormProps & { editor: TextEdit }) {
  const original = createMemo(() => {
    const editor = props.editor;
    return editor.type === 'edit' ? draftFrom(editor.node, editor.revision) : draftFrom(null);
  });
  const creatingBlock = () => props.editor.type === 'create' && !!props.editor.parent;
  const [title, setTitle] = createSignal(() => original().title);
  const [content, setContent] = createSignal(() => original().content);
  const [description, setDescription] = createSignal(() => original().description);
  const [kind, setKind] = createSignal<Kind>(() => original().kind);
  const [attempted, setAttempted] = createSignal(false);
  const [includeNote, setIncludeNote] = createSignal(() => !!original().description);
  const typed = () => kind() === 'markdown' || kind() === 'code';

  const validation = createMemo(() => {
    if (kind() === 'blank') return '';
    const problem = titleError(title(), props.editor.type === 'edit' ? props.editor.node.title : undefined);
    if (problem) return problem;
    if (Array.from(description()).length > 200_000) return '説明は200,000文字までです。';
    return '';
  });
  function submit() {
    setAttempted(true);
    if (validation()) return;
    const draft = { kind: kind(), title: title(), content: content(), description: description() };
    const editor = props.editor;
    if (editor.type === 'edit') {
      const data = patchFor(editor.node, draft);
      if (Object.keys(data).length) props.commit({ kind: 'edit', node: editor.node, data });
    } else {
      props.commit({ kind: 'create', data: newNode(editor.id, editor.parent, draft) });
    }
  }
  const changed = () => {
    const e = props.editor;
    return e.type === 'create' || e.node.title !== title() ||
      (e.node.description ?? '') !== description() || (typed() && e.node.body_json?.content !== content());
  };
  return <form class={s.form} onSubmit={(event) => { event.preventDefault(); submit(); }}
    onKeyDown={(event) => {
      if (event.isComposing || !(event.metaKey || event.ctrlKey)) return;
      if (event.key === 'Enter' || event.key.toLowerCase() === 's') {
        event.preventDefault();
        submit();
      }
    }}>
    <Show when={creatingBlock()}>
      <label>形式
        <select name="kind" value={kind()} onChange={(event) => {
          const next = event.currentTarget.value as Kind;
          if ((next === 'blank' && (title() || description())) ||
              ((next !== 'code' && next !== 'markdown') && content())) {
            if (!window.confirm('入力内容の一部を保存できない形式です。形式を変更しますか？')) {
              event.currentTarget.value = kind();
              return;
            }
          }
          setKind(next);
          setAttempted(false);
        }}>
          <option value="paragraph">段落</option>
          <option value="heading_1">見出し 1</option>
          <option value="heading_2">見出し 2</option>
          <option value="heading_3">見出し 3</option>
          <option value="quote">引用</option>
          <option value="markdown">Markdown</option>
          <option value="code">コード</option>
          <option value="blank">空行</option>
        </select>
      </label>
    </Show>
    <Show when={kind() !== 'blank'}>
      <label>{typed() ? 'ラベル' : creatingBlock() ? '段落の内容' : 'タイトル'}
        <textarea autofocus name="title" rows={2} value={title()} autocomplete="off"
          aria-invalid={attempted() && titleError(title()) ? 'true' : 'false'}
          onInput={(event) => setTitle(event.currentTarget.value)} />
      </label>
      <Show when={typed()}>
        <label>{kind() === 'code' ? 'コード' : 'Markdown'}本文
          <textarea class={s.sourceInput} name="content" spellcheck="false" autocomplete="off"
            value={content()} onInput={(event) => setContent(event.currentTarget.value)} />
        </label>
      </Show>
      <Show when={includeNote()} fallback={<button class={s.quiet} type="button" onClick={() => setIncludeNote(true)}>説明を追加</button>}>
        <label>説明
          <textarea name="description" rows={3} autocomplete="off"
            value={description()} onInput={(event) => setDescription(event.currentTarget.value)} />
        </label>
      </Show>
    </Show>
    <Show when={attempted() && validation()}><p role="alert">{validation()}</p></Show>
    <div class={s.submit}>
      <button class="primary" aria-keyshortcuts="Control+Enter Meta+Enter" disabled={!changed()} type="submit">{props.editor.type === 'edit' ? '変更を保存' : '作成'}</button>
    </div>
  </form>;
}

function MoveForm(props: FormProps & { node: Doc; keep: boolean; suggest:boolean }) {
  const selected = createRequest<Awaited<ReturnType<typeof browse>>>();
  const [keep, setKeep] = createSignal(() => props.keep);
  function choose(id: string) {
    void selected.run((signal) => browse(id, null, signal));
  }
  const problem = createMemo(() => {
    const page = selected.state().value;
    return page ? destinationError(props.node, page) : '';
  });
  return <div class={s.form}>
    <Finder choose={choose} fixedScope suggest={props.suggest} project={props.node.project_id} inputLabel="移動先を検索"
      reset={selected.clear} selected={selected.state().value?.parent?.id ?? ''} />
    <Show when={selected.state().loading}><p role="status">移動先を確認中…</p></Show>
    <Show when={selected.state().error || problem()}>
      <p role="alert">{selected.state().error || problem()}</p>
    </Show>
    <Show when={!problem() && selected.state().value?.parent}>{(dest) =>
      <div class={s.selection}>
        <p class={s.location}>{selected.state().value?.ancestors.map((item) => label(item)).join(' / ')}</p>
        <strong>{label(dest())}</strong>
        <label class={s.check}><input type="checkbox" checked={keep()} onChange={(event) => setKeep(event.currentTarget.checked)} />
          元の場所に参照を残す
        </label>
        <button class="primary" ref={el => queueMicrotask(() => {
          if (el.isConnected && el.closest('dialog')?.contains(document.activeElement)) el.focus();
        })} onClick={() => props.commit({
          kind: 'move', node: props.node, data: { new_parent_id: dest().id, leave_reference: keep() },
        })}>このページの下に移動</button>
      </div>
    }</Show>
  </div>;
}

export function FieldForm(props: FormProps & { editor: FieldEdit }) {
  const field = () => props.editor.field;
  const type = () => field().field_type;
  const initial = createMemo(() => fieldInput(props.editor.before));
  const [text, setText] = createSignal(() => props.editor.proposal ?? initial());
  const [issue, setIssue] = createSignal('');
  const [picked, setPicked] = createSignal<string[]>(() => {
    const raw = props.editor.before?.value_json;
    return Array.isArray(raw) ? raw.map(String) : initial() ? [initial()] : [];
  });
  const [choices] = createSignal(() => [...new Set([...(field().options_json?.values ?? []), ...picked()])]);
  function store(value: unknown) {
    if (props.editor.required && (value == null || value === '' || (Array.isArray(value) && !value.length))) {
      setIssue('必須の属性です。');
      return;
    }
    props.commit({ kind: 'field', node: props.editor.node, fieldId: field().id, value, before: props.editor.before });
  }
  function submit() {
    if (type() === 'options') return store(picked().length ? picked() : null);
    if (!text()) return store(null);
    if (type() === 'number' && !Number.isFinite(Number(text()))) {
      setIssue('数値を確認してください。');
      return;
    }
    store(type() === 'number' ? Number(text()) : type() === 'checkbox' ? text() === 'true' : text());
  }

  return <div class={s.form}>
    <strong>{field().name}{props.editor.required && '（必須）'}</strong>
    <Switch fallback={<textarea rows={type() === 'long_text' ? 8 : 3} name="field"
      aria-label={field().name} value={text()} onInput={(event) => setText(event.currentTarget.value)} />}>
      <Match when={type() === 'checkbox'}>
        <select name="checkbox" aria-label={field().name} value={text()} onChange={(event) => setText(event.currentTarget.value)}>
          <option value="">未設定</option><option value="true">はい</option><option value="false">いいえ</option>
        </select>
      </Match>
      <Match when={type() === 'options'}>
        <For each={choices()}>{(choice) => <label class={s.check}>
          <input type="checkbox" checked={picked().includes(choice)}
            onChange={(event) => {
              const checked = event.currentTarget.checked;
              setPicked((old) => checked ? [...old, choice] : old.filter((item) => item !== choice));
            }} />{choice}
        </label>}</For>
      </Match>
      <Match when={type() === 'reference'}>
        <Finder inputLabel="参照先を検索" project={props.editor.node.project_id}
          selected={text()} choose={(id) => setText(id)} />
        <Show when={text()}><div class={s.submit}><span>参照先を選択中</span><button onClick={() => setText('')}>参照を外す</button></div></Show>
      </Match>
      <Match when={type() === 'number'}>
        <input type="number" step="any"
          name="value" aria-label={field().name} value={text()}
          onInput={(event) => setText(event.currentTarget.value)} />
      </Match>
      <Match when={type() === 'date'}>
        <SingleDateField label={field().name} name="value" value={text().slice(0, 10)}
          onChange={setText} />
      </Match>
    </Switch>
    <Show when={issue()}><p role="alert">{issue()}</p></Show>
    <div class={s.submit}>
      <button class="primary" disabled={type() !== 'options' && text() === initial()} onClick={submit}>属性を保存</button>
    </div>
  </div>;
}

function Aliases(props: FormProps & { node:Doc }) {
  const [text,setText] = createSignal(() => (props.node.aliases ?? []).join('\n'));
  const names = createMemo(() => [...new Set(text().split(/[\n,]/).map(item => item.trim()).filter(Boolean))]);
  const unchanged = () => JSON.stringify(names()) === JSON.stringify(props.node.aliases ?? []);
  function submit() {
    if (names().length > 20 || unchanged()) return;
    props.commit({kind:'aliases',node:props.node,aliases:names()});
  }
  return <form class={s.form} onSubmit={event => { event.preventDefault(); submit(); }}>
    <label>検索用の別名
      <textarea autofocus rows={6} value={text()} onInput={event => setText(event.currentTarget.value)}
        onKeyDown={event => {
          if (!event.isComposing && event.keyCode !== 229 && (event.ctrlKey || event.metaKey) && event.key === 'Enter') {
            event.preventDefault(); submit();
          }
        }}/>
    </label>
    <Show when={names().length > 20}><p role="alert">20件以内にしてください。</p></Show>
    <button class="primary" disabled={names().length > 20 || unchanged()}>別名を保存</button>
  </form>;
}

function AddTag(props: FormProps & { node: Doc; tags: Tag[] }) {
  const [name, setName] = createSignal('');
  const selected = createMemo(() => props.tags.find((tag) => tag.name === name().trim()));
  return <form class={s.form} onSubmit={(event) => {
    event.preventDefault();
    const tag = selected();
    if (name().trim()) props.commit({ kind: 'add', node: props.node,
      data: tag ? { supertag_id: tag.id } : { name: name().trim() } });
  }}>
    <label>タグ名
      <input autofocus name="name" autocomplete="off" list="docs-tag-options" value={name()}
        onInput={(event) => setName(event.currentTarget.value)} />
      <datalist id="docs-tag-options">
        <For each={props.tags}>{(tag) => <option value={tag.name} />}</For>
      </datalist>
    </label>
    <div class={s.submit}><button class="primary" disabled={!name().trim()} type="submit">{name().trim() && !selected() ? 'タグを作成して付ける' : 'タグを付ける'}</button></div>
  </form>;
}

interface DialogProps {
  editor: Editor;
  tags: Tag[];
  screen: ScreenProps;
  close: () => void;
  saved: (change: Change, id: string, nextField?:string) => void;
}

export function EditorDialog(props: DialogProps) {
  let panel!: HTMLDialogElement;
  let jump:string|undefined;
  let changed = false;
  let locked = false;
  const controller = new AbortController();
  const [saving, setSaving] = createSignal(false);
  const [error, setError] = createSignal('');
  const [conflict, setConflict] = createSignal(false);
  const comparison = createRequest<Doc>();
  const target = createMemo(() => {
    const editor = props.editor;
    return editor.type === 'create' ? editor.parent : editor.node;
  });

  function close(): boolean {
    if (locked || (changed && !window.confirm('入力中の変更を破棄しますか？'))) return false;
    props.close();
    return true;
  }

  onSettled(() => {
    const anchor='anchor' in props.editor ? props.editor.anchor : undefined;
    const origin=document.activeElement;
    const dropdown=anchor ? showDropdown(panel,anchor) : undefined;
    if(!dropdown)showModal(panel);
    else panel.querySelector<HTMLElement>('fieldset input,fieldset textarea,fieldset select')?.focus({preventScroll:true});
    const unregister = props.screen.registerGuard(close);
    function beforeUnload(event: BeforeUnloadEvent) {
      if (locked || changed) {
        event.preventDefault();
        event.returnValue = true;
      }
    }
    window.addEventListener('beforeunload', beforeUnload);
    return () => {
      unregister();
      window.removeEventListener('beforeunload', beforeUnload);
      controller.abort();
      if(dropdown) {
        const restore=panel.contains(document.activeElement);
        dropdown();
        if(restore && origin instanceof HTMLElement && origin.isConnected)origin.focus({preventScroll:true});
      } else panel.close();
    };
  });

  async function commit(change: Change) {
    if (locked || !props.screen.online) return;
    locked = true;
    setSaving(true);
    setError('');
    setConflict(false);
    try {
      const id = await save(change, controller.signal);
      if (!controller.signal.aborted) {
        changed = false;
        locked = false;
        props.saved(change, id, jump);
      }
    } catch (reason) {
      if (controller.signal.aborted) return;
      jump=undefined;
      if(props.editor.type==='field')onSettled(()=>{
        panel.querySelector<HTMLElement>('fieldset input,fieldset textarea,fieldset select')?.focus({preventScroll:true});
      });
      setConflict(reason instanceof ApiError && reason.status === 409);
      const uncertain = reason instanceof ApiError && (reason.status === 0 || reason.status >= 500);
      setError(uncertain ? '結果を確認できません。' : describe(reason));
    } finally {
      locked = false;
      if (!controller.signal.aborted) setSaving(false);
    }
  }

  function fieldKeys(event:KeyboardEvent) {
    const edit=props.editor;
    const target=event.target;
    if(edit.type!=='field' || !edit.anchor || locked || event.defaultPrevented || event.isComposing || event.keyCode===229 ||
      event.altKey || event.shiftKey || !(target instanceof HTMLElement) || !target.matches('input,textarea,select'))return;
    const modifier=event.ctrlKey || event.metaKey;
    const nativeKeys=['long_text','options','checkbox','reference'].includes(edit.field.field_type);
    if(nativeKeys && !modifier)return;
    const submit=panel.querySelector<HTMLButtonElement>('fieldset button.primary');
    if(!submit)return;
    if(event.key==='Enter') {
      event.preventDefault();event.stopPropagation();
      if(!event.repeat && !submit.disabled)submit.click();
      return;
    }
    if(event.key!=='ArrowUp' && event.key!=='ArrowDown')return;
    event.preventDefault();event.stopPropagation();
    const list=edit.anchor.closest('dl');
    if(!list || event.repeat)return;
    const buttons=Array.from(list.querySelectorAll<HTMLButtonElement>('[data-docs-field]'));
    const next=buttons[buttons.indexOf(edit.anchor)+(event.key==='ArrowDown'?1:-1)];
    if(!next || next.disabled)return;
    if(submit.disabled || (!changed && edit.field.field_type==='options')) {
      next.focus();next.click();
      return;
    }
    // A changed value must pass validation and the versioned write before
    // opening the next control. A failed save keeps this form and its draft.
    jump=next.dataset.docsField;
    submit.click();
    if(!locked)jump=undefined;
  }

  return <dialog ref={panel} class={s.dialog} aria-labelledby="docs-edit-title" onKeyDown={fieldKeys}
    onCancel={(event) => { event.preventDefault(); close(); }}>
    <header class={s.dialogHeader}>
      <h2 id="docs-edit-title">{titleFor(props.editor)}</h2>
      <button class="icon" aria-label="閉じる" disabled={saving()} onClick={close}><Glyph name="close" /></button>
    </header>
    <Show when={target()}>{(node) => <p class={s.location}>{label(node())}</p>}</Show>
    <fieldset class={s.inputs} disabled={saving() || !props.screen.online} onInput={event => {
      if(!(event.target instanceof HTMLInputElement && event.target.type==='search'))changed=true;
    }}>
      <Switch>
        <Match when={props.editor.type === 'create' || props.editor.type === 'edit' ? props.editor : null}>{(editor) =>
          <TextForm editor={editor()} commit={commit} />
        }</Match>
        <Match when={props.editor.type === 'move' ? props.editor.node : null}>{(node) =>
          <MoveForm node={node()} suggest={props.editor.type==='move' && !!props.editor.anchor} keep={props.editor.type === 'move' && props.editor.keep === true} commit={commit} />
        }</Match>
        <Match when={props.editor.type === 'field' ? props.editor : null}>{(editor) =>
          <FieldForm editor={editor()} commit={commit} />
        }</Match>
        <Match when={props.editor.type === 'aliases' ? props.editor.node : null}>{(node) =>
          <Aliases node={node()} commit={commit}/>
        }</Match>
        <Match when={props.editor.type === 'add' ? props.editor.node : null}>{(node) =>
          <AddTag node={node()} tags={props.tags} commit={commit} />
        }</Match>
        <Match when={props.editor.type === 'remove' ? props.editor : null}>{(editor) =>
          <div class={s.form}>
            <div class={s.submit}><button class={s.danger} onClick={() =>
              void commit({ kind: 'remove', node: editor().node, tagId: editor().tag.id })}>「{editor().tag.name}」を外す</button></div>
          </div>
        }</Match>
        <Match when={props.editor.type === 'delete' ? props.editor.node : null}>{(node) =>
          <div class={s.form}>
            <p>このページと、その下のページすべてが完全に削除されます。削除した内容は元に戻せません。</p>
            <div class={s.submit}><button class={s.danger} onClick={() =>
              void commit({ kind: 'delete', node: node() })}>下のページも含めて完全に削除</button></div>
          </div>
        }</Match>
      </Switch>
    </fieldset>
    <Show when={!props.screen.online}><p role="alert">オフラインです。</p></Show>
    <Show when={saving()}><p role="status">保存中…</p></Show>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={conflict() && target()}>{(node) =>
      <div class={s.comparison}>
        <button class="outline" disabled={comparison.state().loading} onClick={() => {
          const id = node().id;
          void comparison.run(async (signal) => (await properties(id, signal)).node);
        }}>現在の保存内容を確認</button>
        <Show when={comparison.state().error}><p role="alert">{comparison.state().error}</p></Show>
        <Show when={comparison.state().value}>{(latest) => <>
          <small>{formatTime(latest().updated_at)}</small><strong>{latest().title}</strong>
          <p>{latest().description}</p>
          <Show when={typedBlock(latest()) && typeof latest().body_json?.content === 'string'}>
            <pre>{String(latest().body_json?.content)}</pre>
          </Show>
        </>}</Show>
      </div>
    }</Show>
    <button class="outline" disabled={saving()} onClick={close}>キャンセル</button>
  </dialog>;
}
