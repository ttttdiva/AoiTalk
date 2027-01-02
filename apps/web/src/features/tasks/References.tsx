import { createEffect, createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';
import { Icon, type IconName } from '../../Icon';
import { api, ApiError, json } from '../../platform';
import { FetchState, FormDialog } from './Controls';
import { useCommand, useLoad, type Load } from './data';
import { field, pathId, writable, type Task, type Workspace } from './model';
import { AddRow, IconButton } from './TaskParts';
import s from './tasks.module.css';
import css from './TaskDetail.module.css';

export type Reference = {
  id: string;
  relation_type: string;
  display_name: string;
  subtitle?: string;
  reference_type: string;
  exists: boolean;
  can_remove: boolean;
  metadata?: { message_id?: string };
  open: { id?: string; path?: string; url?: string };
};

const refKinds: { key: string; label: string; icon: IconName }[] = [
  { key: 'task', label: 'タスク', icon: 'tasks' },
  { key: 'docs_node', label: 'Docs', icon: 'docs' },
  { key: 'conversation_session', label: 'チャット', icon: 'conversations' },
  { key: 'workspace_file', label: 'ファイル', icon: 'file' },
  { key: 'url', label: 'URL', icon: 'globe' },
];

function referenceIcon(type: string): IconName {
  if (type === 'task') return 'tasks';
  if (type === 'docs_node') return 'docs';
  if (type.startsWith('conversation_')) return 'conversations';
  if (type === 'workspace_file') return 'file';
  if (type === 'url') return 'globe';
  return 'link';
}

function referenceKindLabel(type: string): string {
  if (type === 'task') return 'タスク';
  if (type === 'docs_node') return 'Docs';
  if (type.startsWith('conversation_')) return 'チャット';
  if (type === 'workspace_file') return 'ファイル';
  if (type === 'url') return 'URL';
  return '参照';
}

type Target = { id: string; title: string; project_name?: string; session_id?: string; parent_title?: string };
function safeUrl(raw?: string) {
  if (!raw || !URL.canParse(raw)) return '';
  const url = new URL(raw);
  return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password ? url.href : '';
}

function Jump(props: { ctx: Workspace; row: Reference; projectId: string }) {
  const row = () => props.row;
  function jump() {
    const ref = row();
    const id = ref.open.id;
    if (!ref.exists) return;
    if (ref.reference_type === 'workspace_file' && ref.open.path)
      props.ctx.navigate('files', '_projects/project_' + props.projectId + '/' + ref.open.path, 'open');
    else if (id && ref.reference_type === 'task') props.ctx.navigate('tasks', id);
    else if (id && ref.reference_type === 'docs_node') props.ctx.navigate('docs', id);
    else if (id && ref.reference_type.startsWith('conversation_'))
      props.ctx.navigate('chat', id, ref.metadata?.message_id);
  }
  return <Switch fallback={
    <span class={css.refUnavailable} title="参照先を表示できません">
      <Icon name="unlink"/>
      <span>{referenceKindLabel(row().reference_type)}</span>
    </span>
  }>
    <Match when={row().exists && row().reference_type === 'url' && safeUrl(row().open.url)}>
      <a href={safeUrl(row().open.url)} target="_blank" rel="noopener noreferrer">{row().display_name || row().open.url}</a>
    </Match>
    <Match when={row().exists && row().reference_type !== 'url' && (row().open.id || row().open.path)}>
      <button type="button" class={s.link} onClick={jump}>{row().display_name || row().open.path}</button>
    </Match>
  </Switch>;
}

async function lookup(url: string, signal: AbortSignal): Promise<Target[]> {
  if (url.startsWith('/api/tasks?')) return api<Target[]>(url, { signal });
  const data = await api<{ results: Target[] }>(url, { signal });
  const seen = new Set<string>();
  return data.results.flatMap(result => {
    const id = result.session_id ?? result.id;
    if (seen.has(id)) return [];
    seen.add(id);
    return [{ ...result, id }];
  });
}

function AddReference(props: {
  ctx: Workspace; path: string; task: Task; close: () => void; saved: () => void;
  onDirtyChange?: ((dirty: boolean) => void) | undefined;
  onBusyChange?: ((busy: boolean) => void) | undefined;
}) {
  const [type, setType] = createSignal('task');
  const [query, setQuery] = createSignal('');
  const targets = useLoad(() => {
    if (!query()) return '';
    const params = new URLSearchParams({ limit: '20' });
    if (type() === 'task') {
      params.set('search', query());
      params.set('projection', 'compact');
      return '/api/tasks?' + params;
    }
    params.set('q', query());
    if (type() === 'docs_node') return '/api/docs/search?' + params;
    if (type() === 'conversation_session') {
      params.set('project_id', props.task.project_id);
      return '/api/conversations/search?' + params;
    }
    return '';
  }, lookup);
  const save = useCommand(() => props.ctx);
  function submit(data: FormData, done: () => void) {
    void save.createRequest(async () => {
      const target = field(data, 'target');
      if (!target || (type() === 'url' && !safeUrl(target))) throw new ApiError(400, '参照先を確認してください。');
      const key = type() === 'url' ? 'target_url' : type() === 'workspace_file' ? 'target_path' : 'target_id';
      await api(props.path, json('POST', { reference_type: type(), [key]: target, display_name: field(data, 'label') || null }));
    }, () => {
      done();
      props.close();
      props.saved();
    });
  }
  function search(form: HTMLFormElement) {
    setQuery(field(new FormData(form), 'search'));
  }
  return <FormDialog inline ctx={props.ctx} title="参照を追加" busy={save.busy()} error={save.error()} close={props.close}
    onDirtyChange={props.onDirtyChange} onBusyChange={props.onBusyChange}
    save={submit} submit="参照を追加">
    <div class={css.refTypeGroup} role="group" aria-label="参照の種類">
      <For each={refKinds}>{kind =>
        <button type="button" class={css.refTypeBtn}
          aria-pressed={type() === kind.key ? 'true' : 'false'}
          onClick={() => { setType(kind.key); setQuery(''); }}>
          <Icon name={kind.icon}/><span>{kind.label}</span>
        </button>
      }</For>
    </div>
    <Switch fallback={<>
      <div class={s.search}>
        <input name="search" type="search" aria-label="参照先を検索" placeholder="参照先を検索"
          onKeyDown={e => {
            if (e.key === 'Enter' && !(e.isComposing || e.keyCode === 229) && e.currentTarget.form) {
              e.preventDefault();
              search(e.currentTarget.form);
            }
          }} />
        <button class="outline" type="button" onClick={e => { if (e.currentTarget.form) search(e.currentTarget.form); }}>検索</button>
      </div>
      <FetchState query={targets} />
      <Show when={targets.data()}>
        <div class={s.options}>
          <For each={targets.data()?.filter(t => t.id !== props.task.id)} fallback={<p class={css.emptyHint}>候補なし</p>}>{target =>
            <label class={s.inline}><input type="radio" required name="target" value={target.id} />
              {target.title}<small>{target.project_name || target.parent_title}</small>
            </label>
          }</For>
        </div>
      </Show>
    </>}>
      <Match when={type() === 'url'}>
        <label>URL<input type="url" name="target" required placeholder="https://" /></label>
        <label>表示名<input name="label" /></label>
      </Match>
      <Match when={type() === 'workspace_file'}>
        <label>ワークスペース内のパス<input name="target" required /></label>
      </Match>
    </Switch>
  </FormDialog>;
}

export function References(props: {
  ctx: Workspace; task: Task; refs?: Load<Reference[]>;
  onDirtyChange?: ((dirty: boolean) => void) | undefined;
  onBusyChange?: ((busy: boolean) => void) | undefined;
}) {
  const path = () => '/api/tasks/' + pathId(props.task.id) + '/references';
  const ownRefs = useLoad<Reference[]>(() => props.refs ? '' : path());
  const refs = () => props.refs ?? ownRefs;
  const command = useCommand(() => props.ctx);
  const [adding, setAdding] = createSignal(false);
  const [addBusy, setAddBusy] = createSignal(false);
  const edit = () => writable(props.ctx, props.task.project_id);
  createEffect(() => command.busy() || addBusy(), busy => { props.onBusyChange?.(busy); });
  onSettled(() => () => {
    props.onDirtyChange?.(false);
    props.onBusyChange?.(false);
  });
  function remove(ref: Reference) {
    if (window.confirm('参照のリンクを解除しますか？　参照先は残ります。'))
      void command.createRequest(() => api(path() + '/' + pathId(ref.id), { method: 'DELETE' }), () => refs().reload());
  }
  return <div class={css.refList}>
    <FetchState query={refs()} />
    <Show when={command.error()}><p role="alert">{command.error()}</p></Show>
    <Show when={refs().data()}>
      <For each={refs().data()} fallback={
        <Show when={!edit() && !adding()}><p class={css.emptyHint}>なし</p></Show>
      }>{row =>
        <div class={css.refRow}>
          <span class={css.refIcon} aria-hidden="true"><Icon name={referenceIcon(row.reference_type)}/></span>
          <div class={css.refContent}>
            <Jump row={row} ctx={props.ctx} projectId={props.task.project_id} />
            <Show when={row.exists && row.subtitle}><p class={s.meta}>{row.subtitle}</p></Show>
          </div>
          <Show when={edit() && row.can_remove}>
            <IconButton icon="close" danger
              label={(row.exists ? (row.display_name || row.open.url || row.open.path || '参照') : referenceKindLabel(row.reference_type) + 'の参照') + ' を解除'}
              title="参照を解除"
              disabled={!props.ctx.online || command.busy()}
              onClick={() => remove(row)}/>
          </Show>
        </div>
      }</For>
    </Show>
    <Show when={adding()} fallback={
      <Show when={edit()}>
        <AddRow label="参照を追加" disabled={!props.ctx.online} onClick={() => setAdding(true)}/>
      </Show>
    }>
      <AddReference ctx={props.ctx} path={path()} task={props.task}
        onDirtyChange={props.onDirtyChange} onBusyChange={setAddBusy}
        close={() => setAdding(false)} saved={() => refs().reload()} />
    </Show>
  </div>;
}
