import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import type { ScreenProps } from '../../platform';
import { hashFor } from '../../shell/routes';
import { history, properties } from './api';
import type { Edit } from './editor';
import {
  allowed, fieldInput, formatTime, typedBlock,
  type Crumb, type Doc, type Field, type FieldValue, type Properties, type Revision,
} from './model';
import { follow, Glyph, type OpenPage } from './navigation';
import { createRequest } from './resources';
import s from './docs.module.css';

interface PanelProps {
  node: Doc;
  ancestors: Crumb[];
  screen: ScreenProps;
  edit: Edit;
  open: OpenPage;
}

function Feedback(props: { state: { loading: boolean; error: string }; retry: () => void }) {
  return <>
    <Show when={props.state.loading}><p role="status" class={s.small}>読み込み中…</p></Show>
    <Show when={props.state.error}><div class={s.retry}>
      <p role="alert">{props.state.error}</p><button class="outline" onClick={() => props.retry()}>再試行</button>
    </div></Show>
  </>;
}

function valueLabel(field: Field, row?: FieldValue): string {
  const text = fieldInput(row);
  if (field.field_type === 'checkbox' && text) return text === 'true' ? 'はい' : 'いいえ';
  if (field.field_type === 'date' && text) return text.slice(0, 10);
  if (field.field_type === 'options' && Array.isArray(row?.value_json)) return row.value_json.join('、');
  return text;
}

function hasValue(field: Field, row?: FieldValue): boolean {
  if (!row) return false;
  if (row.target_node_id || row.value_number != null || row.value_datetime) return true;
  if (Array.isArray(row.value_json)) return row.value_json.length > 0;
  return valueLabel(field, row).trim() !== '';
}

function requiredOf(details: Properties, field: Field): boolean {
  return field.required === true || details.supertag_fields.some(
    (link) => link.field_id === field.id && link.required);
}

function editable(field: Field) {
  if (field.field_type === 'options') return !!field.options_json?.values?.length;
  return ['text', 'long_text', 'date', 'email', 'url', 'checkbox', 'number', 'reference'].includes(field.field_type);
}

function FieldRow(props: PanelProps & { field: Field; details: Properties }) {
  const required = () => requiredOf(props.details, props.field);
  const before = createMemo(() => props.details.field_values.find((row) =>
    row.field_id === props.field.id && row.node_id === props.node.id));
  const text = createMemo(() => valueLabel(props.field, before()));
  return <div class={s.field}>
    <dt>{props.field.name}{required() && '（必須）'}</dt>
    <dd>
      <Show when={before()?.target_node_id} fallback={<span>{text() || '未設定'}</span>}>{(id) =>
        <a href={hashFor('docs', id())} onClick={(event) => follow(event, id(), props.open)}>参照先を開く</a>
      }</Show>
      <Show when={allowed(props.node, 'field', props.ancestors) && editable(props.field)}>
        <button class="icon" title="属性を編集" data-docs-field={props.field.id} aria-label={props.field.name + 'を編集'} disabled={!props.screen.online}
          onKeyDown={e=>{
            if(e.isComposing || e.keyCode===229 || !['ArrowUp','ArrowDown'].includes(e.key))return;
            const buttons=Array.from(e.currentTarget.closest('dl')!.querySelectorAll<HTMLButtonElement>('[data-docs-field]'));
            e.preventDefault();buttons[buttons.indexOf(e.currentTarget)+(e.key==='ArrowDown'?1:-1)]?.focus();
          }}
          onClick={event => props.edit({ type: 'field', node: props.node, field: props.field, before: before(),
            required: required(),anchor:event.currentTarget })}>
          <Glyph name="edit" />
        </button>
      </Show>
    </dd>
  </div>;
}

export function Attributes(props: PanelProps & {jump:string;handled:()=>void;embedded?:boolean}) {
  let list!:HTMLDListElement;
  const details = createRequest<Properties>();
  function reload() {
    const id = props.node.id;
    void details.run((signal) => properties(id, signal));
  }
  onSettled(reload);
  const canTag = () => allowed(props.node, 'tag', props.ancestors);
  const canField = () => allowed(props.node, 'field', props.ancestors);
  const fields = createMemo(() => details.state().value?.fields.slice().sort(
    (a, b) => (a.sort_order ?? 0) - (b.sort_order ?? 0)));
  // 未設定の属性は既定で隠す。値のあるものと必須だけを表示し、
  // 未設定は編集できる場合に限りトグルで展開する。
  const [showUnset, setShowUnset] = createSignal(false);
  const split = createMemo(() => {
    const info = details.state().value;
    const visible: Field[] = [];
    const unset: Field[] = [];
    for (const field of fields() ?? []) {
      const row = info?.field_values.find((value) =>
        value.field_id === field.id && value.node_id === props.node.id);
      if (info && (hasValue(field, row) || requiredOf(info, field))) visible.push(field);
      else if (editable(field)) unset.push(field);
    }
    return { visible, unset };
  });
  const displayed = createMemo(() => {
    const shown = new Set(split().visible.map(field => field.id));
    if (showUnset() && canField()) for (const field of split().unset) shown.add(field.id);
    return (fields() ?? []).filter(field => shown.has(field.id));
  });
  createEffect(()=>({jump:props.jump,ready:!!details.state().value}),state=>{
    if(!state.jump || !state.ready)return;
    onSettled(()=>{
      const find=()=>list ? Array.from(list.querySelectorAll<HTMLButtonElement>('[data-docs-field]'))
        .find(button=>button.dataset.docsField===state.jump) : undefined;
      const next=find();
      if(next?.isConnected){props.handled();next.focus();next.click();return;}
      if(split().unset.some(field=>field.id===state.jump)){
        setShowUnset(true);
        onSettled(()=>{
          const expanded=find();
          props.handled();
          if(expanded?.isConnected){expanded.focus();expanded.click();}
        });
        return;
      }
      props.handled();
    });
  });
  const empty = () => {
    const info = details.state().value;
    return !!info && !info.supertags.length && !displayed().length
      && !(canField() && split().unset.length) && !info.edges.length;
  };
  return <Show when={!props.embedded || !empty()}>
  <section class={s.inspector} aria-label="ページの属性">
    <Show when={!props.embedded || details.state().error}>
      <Feedback state={details.state()} retry={reload} />
    </Show>
    <Show when={details.state().value}>{(info) => <>
      <div class={s.inline}>
        <h3>タグ</h3>
        <Show when={canTag()}>
          <button class="outline" disabled={!props.screen.online} onClick={() => props.edit({ type: 'add', node: props.node })}>
            <Glyph name="add" />タグを付ける
          </button>
        </Show>
      </div>
      <div class={s.tags}>
        <For each={info().supertags} fallback={<p class="muted">タグはありません。</p>}>{(tag) =>
          <span class={s.tag}>
            {tag.name}
            <Show when={tag.system_key === 'album'}>
              <button onClick={() => props.screen.navigate('files', props.node.id, 'photos')}>写真を見る</button>
            </Show>
            <Show when={canTag()}>
              <button aria-label={tag.name + 'を外す'} title="タグを外す" disabled={!props.screen.online}
                onClick={() => props.edit({ type: 'remove', node: props.node, tag })}>
                <Glyph name="close" />
              </button>
            </Show>
          </span>
        }</For>
      </div>
      <Show when={displayed().length > 0 || (canField() && split().unset.length > 0)}>
        <div class={s.inline}>
          <h3>属性</h3>
          <Show when={canField() && split().unset.length > 0}>
            <button class="outline" aria-expanded={showUnset() ? 'true' : 'false'}
              onClick={() => setShowUnset(!showUnset())}>
              {showUnset() ? '未設定の属性を隠す' : '未設定の属性を表示（' + split().unset.length + '）'}
            </button>
          </Show>
        </div>
        <dl ref={list} class={s.fields}>
          <For each={displayed()}>{(field) =>
            <FieldRow node={props.node} ancestors={props.ancestors} screen={props.screen} edit={props.edit}
              open={props.open} details={info()} field={field} />
          }</For>
        </dl>
      </Show>
      <Show when={info().edges.length > 0}>
        <h3>関連ページ</h3>
        <ul class={s.related}>
          <For each={info().edges}>{(edge, index) => {
            const outgoing = () => edge.source_node_id === props.node.id;
            const id = () => outgoing() ? edge.target_node_id : edge.source_node_id;
            return <li>
              <a href={hashFor('docs', id())} onClick={(event) => follow(event, id(), props.open)}>
                {outgoing() ? '参照先' : '参照元'} {index() + 1}
              </a>
              <span class="muted">{edge.relation_type}</span>
            </li>;
          }}</For>
        </ul>
      </Show>
    </>}</Show>
  </section>
  </Show>;
}

export function Past(props: PanelProps) {
  const versions = createRequest<Revision[]>();
  function reload() {
    const id = props.node.id;
    void versions.run((signal) => history(id, signal));
  }
  onSettled(reload);
  return <section class={s.inspector} aria-label="編集履歴">
    <div class={s.inline}>
      <h3>編集履歴</h3>
      <span class="muted">最新30件まで</span>
    </div>
    <Feedback state={versions.state()} retry={reload} />
    <Show when={versions.state().value}>{(items) =>
      <ol class={s.history}>
        <For each={items()} fallback={<li class="muted">表示できる履歴はありません。</li>}>{(version) =>
          <li>
            <div class={s.inline}>
              <time datetime={version.created_at}>{formatTime(version.created_at)}</time>
              <span class="muted">{version.action}</span>
            </div>
            <Show when={typeof version.title === 'string'}><strong>{version.title}</strong></Show>
            <Show when={typeof version.content === 'string'}><pre>{version.content}</pre></Show>
            <Show when={allowed(props.node, 'title', props.ancestors) && version.title &&
              (!typedBlock(props.node) || typeof version.content === 'string')}>
              <button class="outline" disabled={!props.screen.online}
                onClick={() => props.edit({ type: 'edit', node: props.node, revision: version })}>
                この版をもとに編集
              </button>
            </Show>
          </li>
        }</For>
      </ol>
    }</Show>
  </section>;
}
