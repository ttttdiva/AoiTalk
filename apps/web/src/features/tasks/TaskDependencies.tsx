import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { api, json } from '../../platform';
import { FetchState } from './Controls';
import { useCommand, useLoad, type Load } from './data';
import { pathId, writable, type Task, type TaskDetail, type Workspace } from './model';
import { AddRow, IconButton } from './TaskParts';
import s from './tasks.module.css';
import css from './TaskDetail.module.css';

export type DependencyEdge = {
  id: string;
  task_id: string;
  depends_on_task_id: string;
  task_title: string;
  depends_on_task_title: string;
  task_project_id?: string | null;
  task_project_name?: string | null;
  depends_on_task_project_id?: string | null;
  depends_on_task_project_name?: string | null;
};

type Direction = 'before' | 'after';

export function TaskDependencies(props: {
  ctx: Workspace;
  task: TaskDetail;
  links: Load<DependencyEdge[]>;
  reload: () => void;
  onDirtyChange?: ((dirty: boolean) => void) | undefined;
  onBusyChange?: ((busy: boolean) => void) | undefined;
}) {
  const [addingDir, setAddingDir] = createSignal<Direction | undefined>();
  const [rawQuery, setRawQuery] = createSignal('');
  const [debouncedQuery, setDebouncedQuery] = createSignal('');
  const path = '/api/task-dependencies';
  const command = useCommand(() => props.ctx);
  const write = () => writable(props.ctx, props.task.project_id);
  const disabled = () => !props.ctx.online || !write() || command.busy();
  const space = () => props.ctx.projects.find(p => p.id === props.task.project_id)?.space_id;

  createEffect(() => !!addingDir() && !!rawQuery().trim(), dirty => { props.onDirtyChange?.(dirty); });
  createEffect(() => command.busy(), busy => { props.onBusyChange?.(busy); });
  onSettled(() => () => {
    props.onDirtyChange?.(false);
    props.onBusyChange?.(false);
  });

  createEffect(() => rawQuery(), value => {
    const trimmed = value.trim();
    if (!trimmed) {
      setDebouncedQuery('');
      return;
    }
    const timer = window.setTimeout(() => setDebouncedQuery(trimmed), 250);
    return () => window.clearTimeout(timer);
  });

  // Another project of the same space can be a prerequisite. The waiting side must be writable.
  const reachable = (item: Task, dir: Direction) => item.project_id === props.task.project_id ||
    !!space() && props.ctx.projects.some(p => p.id === item.project_id && p.space_id === space() && (dir === 'before' || writable(props.ctx, p.id)));

  const candidates = useLoad<Task[]>(() => {
    const dir = addingDir();
    if (!dir || !write()) return '';
    const params = new URLSearchParams({
      ...(space() ? { space_id: space()! } : { project_id: props.task.project_id }),
      projection: 'compact',
      limit: '30',
    });
    if (debouncedQuery()) params.set('search', debouncedQuery());
    return '/api/tasks?' + params;
  });

  const choices = createMemo(() => {
    const dir = addingDir();
    if (!dir) return [];
    return (candidates.data() ?? []).filter(item =>
      reachable(item, dir) && item.id !== props.task.id && !props.links.data()?.some(edge =>
        edge.task_id === item.id || edge.depends_on_task_id === item.id));
  });

  const beforeLinks = createMemo(() => (props.links.data() ?? []).filter(row => row.task_id === props.task.id));
  const afterLinks = createMemo(() => (props.links.data() ?? []).filter(row => row.depends_on_task_id === props.task.id));

  let beforeTrigger: HTMLButtonElement | undefined;
  let afterTrigger: HTMLButtonElement | undefined;

  function openSearch(dir: Direction) {
    setRawQuery('');
    setDebouncedQuery('');
    setAddingDir(dir);
  }

  function closeSearch() {
    const dir = addingDir();
    setAddingDir(undefined);
    setRawQuery('');
    setDebouncedQuery('');
    onSettled(() => {
      const btn = dir === 'before' ? beforeTrigger : afterTrigger;
      if (btn?.isConnected) btn.focus({ preventScroll: true });
    });
  }

  function refresh() {
    setAddingDir(undefined);
    setRawQuery('');
    setDebouncedQuery('');
    props.links.reload();
    props.reload();
  }

  function add(candidate: Task) {
    const dir = addingDir();
    if (!dir || disabled()) return;
    const forward = dir === 'after';
    const target = forward ? candidate : props.task;
    const required = forward ? props.task : candidate;
    void command.createRequest(() => api(path, json('POST', {
      task_id: target.id,
      depends_on_task_id: required.id,
      expected_updated_at: target.updated_at,
    })), refresh);
  }

  function remove(row: DependencyEdge) {
    if (disabled() || !window.confirm('この依存関係を解除しますか？ タスク本体は残ります。')) return;
    void command.createRequest(() => api(path + '/' + pathId(row.id), { method: 'DELETE' }), refresh);
  }

  function SearchBox(boxProps: { dir: Direction }) {
    let input!: HTMLInputElement;
    onSettled(() => input?.focus({ preventScroll: true }));
    return <div class={css.depSearchBox}>
      <div class={css.depSearchRow}>
        <input ref={input} type="search" maxlength="200"
          aria-label={boxProps.dir === 'before' ? '前提タスクを検索' : '後続タスクを検索'}
          placeholder="同じスペースのタスクを検索…"
          value={rawQuery()}
          onInput={e => setRawQuery(e.currentTarget.value)}
          onKeyDown={e => {
            if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) {
              e.preventDefault();
              e.stopPropagation();
              closeSearch();
            }
          }}/>
        <button type="button" class={css.iconBtn} data-cancel-form
          aria-label="依存関係の追加を閉じる" title="閉じる（Esc）" onClick={closeSearch}>
          <Icon name="close"/>
        </button>
      </div>
      <FetchState query={candidates}/>
      <Show when={candidates.data()}>
        <div class={css.depCandidates}>
          <For each={choices()} fallback={<p class={css.emptyHint}>候補なし</p>}>{candidate =>
            <button type="button" class={css.depCandidate} disabled={disabled()} onClick={() => add(candidate)}>
              <Icon name="add"/>
              <span>{candidate.title}{candidate.project_id === props.task.project_id ? '' : '（' + candidate.project_name + '）'}</span>
            </button>
          }</For>
        </div>
      </Show>
    </div>;
  }

  function renderGroup(dir: Direction, rows: () => DependencyEdge[]) {
    const isBefore = dir === 'before';
    return <div class={css.depGroup}>
      <div class={css.depGroupTitle}>
        <Icon name={isBefore ? 'depBefore' : 'depAfter'}/>
        <span>{isBefore ? '前提' : '後続'}</span>
        <Show when={rows().length}><span class={css.sectionCount}>{rows().length}</span></Show>
      </div>
      <Show when={props.links.data()}>
        <For each={rows()} fallback={
          <Show when={!write() && addingDir() !== dir}><p class={css.emptyHint}>なし</p></Show>
        }>{row => {
          const target = () => isBefore ? row.depends_on_task_id : row.task_id;
          const place = () => isBefore
            ? { id: row.depends_on_task_project_id, name: row.depends_on_task_project_name }
            : { id: row.task_project_id, name: row.task_project_name };
          const title = () => (isBefore ? row.depends_on_task_title : row.task_title) || '関連タスクを開く';
          return <div class={css.depRow}>
            <button type="button" class={s.link} disabled={place().id === null}
              onClick={() => props.ctx.navigate('tasks', target(),
                place().id && place().id !== props.task.project_id ? place().id! : props.ctx.route.sub)}>
              {title()}
            </button>
            <Show when={place().id !== props.task.project_id && place().name}>{name =>
              <span class={s.meta}>{name()}</span>
            }</Show>
            <span class={css.sectionSpacer}/>
            <Show when={write()}>
              <IconButton icon="close" danger label={title() + ' の依存関係を解除'} title="依存関係を解除"
                disabled={disabled()} onClick={() => remove(row)}/>
            </Show>
          </div>;
        }}</For>
      </Show>
      <Show when={write()}>
        <Show when={addingDir() === dir} fallback={
          <AddRow ref={el => { if (isBefore) beforeTrigger = el; else afterTrigger = el; }}
            label={isBefore ? '前提タスクを追加' : '後続タスクを追加'}
            disabled={disabled()} onClick={() => openSearch(dir)}/>
        }>
          <SearchBox dir={dir}/>
        </Show>
      </Show>
    </div>;
  }

  return <div class={css.depGroups}>
    <FetchState query={props.links}/>
    <Show when={command.error()}><p role="alert">{command.error()}</p></Show>
    {renderGroup('before', beforeLinks)}
    {renderGroup('after', afterLinks)}
  </div>;
}
