import { For, Match, Show, Switch } from 'solid-js';
import type { Node, Run } from './action';
import styles from './apps.module.css';

type ActionId = string | null | undefined;
export interface Control {
  reason: (id:ActionId) => string;
  start: (id:ActionId,input:Record<string,unknown>) => void;
  title: (id:ActionId) => string;
  busy: () => boolean;
  current: () => Run | undefined;
  inspect: (mode:'logs'|'files') => void;
}

function property(value:unknown,key:string):unknown {
  if (value && typeof value === 'object' && Object.hasOwn(value,key)) return (value as Record<string,unknown>)[key];
}

function shownValue(node:Node, current:Run | undefined) {
  if (!node.value_path) return node.value ?? node.data;
  if (!/^run\.(?:result|status)(?:\.[A-Za-z][A-Za-z0-9_-]*)*$/.test(node.value_path)) return undefined;
  return node.value_path.split('.').slice(1).reduce<unknown>(property,current);
}

function display(value:unknown) {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? 'はい' : 'いいえ';
  if (typeof value === 'object') return JSON.stringify(value,null,2);
  return String(value);
}

function ActionForm(props:{ node:Node; control:Control }) {
  const reason = () => props.control.reason(props.node.action_id);
  const fields = () => {
    const node = props.node;
    if (node.kind === 'select' || node.kind === 'switch') return [
      {kind:node.kind, name:'value', label:node.label || props.control.title(node.action_id), options:node.options, required:false},
    ];
    return node.fields ?? [];
  };
  function submit(data:FormData) {
    if (props.control.busy() || reason()) return;
    const input:Record<string, unknown> = Object.create(null);
    for (const field of fields()) {
      const value = data.get(field.name);
      if (field.kind === 'file' && (!(value instanceof File) || !value.name)) continue;
      if (field.kind === 'number' && value === '') continue;
      input[field.name] = field.kind === 'switch' ? value !== null :
        field.kind === 'number' ? Number(value) : value;
    }
    props.control.start(props.node.action_id,input);
  }
  return (
    <form class={styles.form} onSubmit={event => { event.preventDefault(); submit(new FormData(event.currentTarget)); }}>
      <For each={fields()}>{field => (
        <label>
          {field.label}{field.required ? '（必須）' : ''}
          <Switch fallback={<input name={field.name} required={field.required} autocomplete="off" />}>
            <Match when={field.kind === 'switch'}>
              <input name={field.name} type="checkbox" defaultChecked={props.node.kind === 'switch' && props.node.value === true} />
            </Match>
            <Match when={field.kind === 'file'}>
              <input name={field.name} type="file" required={field.required} />
            </Match>
            <Match when={field.kind === 'number'}>
              <input name={field.name} type="number" step="any" required={field.required} />
            </Match>
            <Match when={field.kind === 'select'}>
              <select name={field.name} required={field.required}>
                <option value="">選択してください</option>
                <For each={field.options}>{option => <option value={option.value}
                  defaultSelected={props.node.kind === 'select' && option.value === props.node.value}>{option.label}</option>}</For>
              </select>
            </Match>
          </Switch>
        </label>
      )}</For>
      <div class={styles.row}>
        <button class="primary" disabled={props.control.busy() || !!reason()}>
          {props.node.label || props.control.title(props.node.action_id)}
        </button>
        <Show when={reason()}><span class="muted">{reason()}</span></Show>
      </div>
    </form>
  );
}

export function RuntimeNode(props:{node:Node;control:Control}) {
  const kind = () => props.node.kind;
  const value = () => shownValue(props.node,props.control.current());
  const rows = () => { const data = value(); return Array.isArray(data) ? data : []; };
  return (
    <Switch fallback={<p class="muted">この配布版の表示形式は利用できません。</p>}>
      <Match when={kind() === 'stack' || kind() === 'card'}>
        <section class={styles.stack}>
          <Show when={props.node.label}><h3>{props.node.label}</h3></Show>
          <Show when={props.node.text}><p class={styles.text}>{props.node.text}</p></Show>
          <For each={props.node.children}>{child => <RuntimeNode node={child} control={props.control} />}</For>
        </section>
      </Match>
      <Match when={kind() === 'text'}><p class={styles.text}>{props.node.text ?? props.node.label ?? display(value())}</p></Match>
      <Match when={['button','form','select','switch'].includes(kind())}>
        <ActionForm node={props.node} control={props.control} />
      </Match>
      <Match when={kind() === 'progress'}>
        <label class={styles.inline}>{props.node.label || '進捗'}
          <progress value={typeof value() === 'number' ? Number(value()) : undefined}
            max={Number(property(props.node.data,'max')) || 100} />
          {display(value())}
        </label>
      </Match>
      <Match when={kind() === 'list'}>
        <ul><For each={rows()}>{row => <li>{display(property(row,'label') ?? property(row,'text') ?? row)}</li>}</For></ul>
      </Match>
      <Match when={kind() === 'table'}>
        <div class={styles.scroll}>
          <table><caption>{props.node.label}</caption>
            <thead><tr><For each={props.node.columns}>{column => <th>{column.label}</th>}</For></tr></thead>
            <tbody><For each={rows()}>{row => (
              <tr><For each={props.node.columns}>{column => <td>{display(property(row,column.name))}</td>}</For></tr>
            )}</For></tbody>
          </table>
        </div>
      </Match>
      <Match when={kind() === 'result' || kind() === 'detail'}>
        <section>
          <Show when={props.node.label}><h3>{props.node.label}</h3></Show>
          <pre>{display(value() ?? props.control.current()?.result)}</pre>
        </section>
      </Match>
      <Match when={kind() === 'file' || kind() === 'log'}>
        <button class="outline" disabled={!props.control.current()}
          onClick={() => props.control.inspect(kind() === 'file' ? 'files' : 'logs')}>
          {props.node.label || (kind() === 'file' ? '出力ファイルを確認' : 'ログを確認')}
        </button>
      </Match>
    </Switch>
  );
}
