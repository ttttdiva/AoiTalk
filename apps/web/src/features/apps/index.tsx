import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, Match, Show, Switch } from 'solid-js';
// edition:personal begin personal
import { Shelf } from './Shelf';
// edition:personal end personal
import type { components } from '../../openapi';
import { Icon } from '../../Icon';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { PanelSplit } from '../../shell/PanelSplit';
import { dateTime, Read } from '../../shell/Read';
import { rowActivation } from '../../shell/rowActivation';
import { AppDetailView } from './AppDetail';
import { canManage, visibilityLabel } from './AppFields';
import { AppMenu } from './AppMenu';
import { Access, type App } from './AppPackage';
import { stripLeadingCommitUuid } from './commitSubject';
import { NewAppDialog } from './NewAppDialog';
import { RegisterAppDialog, type RegisterSource } from './RegisterAppDialog';
import { RepositoryDetail } from './RepositoryDetail';
import styles from './apps.module.css';
import registerStyles from './register.module.css';

type Work = components['schemas']['RepositoryWork'];

const base = '/api/apps';

export default function Apps(props: ScreenProps) {
  return <Switch>
    {/* edition:personal begin personal */}
    <Match when={props.capabilities?.profile === 'personal' && !props.route.id && !props.route.sub}>
      <Shelf {...props}/>
    </Match>
    {/* edition:personal end personal */}
    <Match when={true}><Library {...props}/></Match>
  </Switch>;
}

function Library(props: ScreenProps) {
  let destination: { id: string; page?: string } | undefined;
  function openApp(id: string, page?: string) {
    destination = page ? { id, page } : undefined;
    props.navigate('apps', id, repository() ? undefined : props.route.sub);
  }
  function takePage(id: string) {
    const page = destination?.id === id ? destination.page : undefined;
    if (destination?.id === id) destination = undefined;
    return page;
  }
  const [query, setQuery] = createSignal('');
  const [archived, setArchived] = createSignal(false);
  const [revision, setRevision] = createSignal(0);
  const [newDialog, setNewDialog] = createSignal<{ opener?: HTMLElement | null | undefined }>();
  const [registerDialog, setRegisterDialog] = createSignal<{ source?: RegisterSource | undefined; opener?: HTMLElement | null | undefined }>();
  const [registerNotice, setRegisterNotice] = createSignal<{ appId: string; text: string }>();
  function changed() { setRevision(value => value + 1); }
  const repository = () => props.route.id === 'repositories';
  const isNewRoute = () => props.route.id === 'new';
  const project = createMemo(() => !repository() && props.route.sub ? '?project_id=' + encodeURIComponent(props.route.sub) : '');
  const listQuery = createMemo(() => project() + (!archived() ? '' : (project() ? '&' : '?') + 'include_archived=true'));
  const apps = () => props.navigate('apps', 'library', repository() ? undefined : props.route.sub);
  const showDetail = () => !!(repository() ? props.route.sub : props.route.id && props.route.id !== 'library' && !isNewRoute());
  const scope = () => repository() ? undefined : props.route.sub;
  const filtered = (items: App[]) => items.filter(item =>
    (!scope() || item.related_project_ids?.includes(scope()!)) &&
    [item.name, item.description].some(value => value?.toLocaleLowerCase().includes(query().trim().toLocaleLowerCase())));

  function openNew(opener?: HTMLElement | null) {
    setRegisterDialog(undefined);
    setNewDialog({ opener: opener ?? null });
  }

  function openRegister(source?: RegisterSource, opener?: HTMLElement | null) {
    setNewDialog(undefined);
    setRegisterDialog({ source, opener: opener ?? null });
  }

  return (
    <main class={styles.layout}>
      <header class={styles.heading}>
        <h1>Apps</h1>
        <div class={styles.tabs} role="group" aria-label="Appsの表示">
          <button type="button" aria-pressed={!repository() ? 'true' : 'false'} onClick={apps}>アプリ</button>
          <button type="button" aria-pressed={repository() ? 'true' : 'false'} onClick={() => props.navigate('apps', 'repositories')}>リポジトリ</button>
        </div>
        <Show when={scope()}>{id =>
          <div class={styles.inline}>
            <Read<{ projects: { id: string; name: string }[] }> path="/api/projects">
              {data => {
                const name = () => data.projects.find(p => p.id === id())?.name ?? 'プロジェクト';
                return <button type="button" class={styles.returnProject} title={name()} onClick={() => props.navigate('projects', id())}>
                  <Icon name="projects" /><span>{name()}</span>に戻る
                </button>;
              }}
            </Read>
            <button type="button" class="outline" onClick={() => props.navigate('apps', 'library')}>全アプリを表示</button>
          </div>}
        </Show>
        <div class={registerStyles.headingActions}>
          <button
            type="button"
            class="outline"
            disabled={!props.online}
            onClick={e => openRegister(repository() ? 'folder' : undefined, e.currentTarget)}
          >
            既存のアプリを登録
          </button>
          <button
            type="button"
            class={showDetail() ? 'outline' : 'primary'}
            disabled={!props.online}
            onClick={e => openNew(e.currentTarget)}
          >
            <Icon name="add" />新しいアプリ
          </button>
        </div>
      </header>
      <div class={styles.body} data-split={!repository() && showDetail() ? 'yes' : 'no'}>
        <Show when={!repository()}>
          <section class={styles.list} aria-label="アプリ一覧">
            <div class={styles.filters}>
              <input
                type="search"
                aria-label="アプリを検索"
                placeholder="アプリ名・説明を検索"
                autocomplete="off"
                value={query()}
                onInput={e => setQuery(e.currentTarget.value)}
              />
              <label class={styles.inline}>
                <input
                  type="checkbox"
                  checked={archived()}
                  onChange={event => setArchived(event.currentTarget.checked)}
                />
                アーカイブも表示
              </label>
              <RefreshOnReturn blocked={showDetail()} run={changed}/>
            </div>
            <Read<{ apps: App[] }> path={base + listQuery()} reload={revision()}>
              {(data, refresh) => {
                const list = () => filtered(data.apps);
                return <>
                  <div class={styles.caption}>{scope() ? '関連アプリ' : 'アプリ'}　{list().length}件</div>
                  <For
                    each={list()}
                    fallback={
                      <div class={styles.emptyState}>
                        <Show
                          when={!query().trim()}
                          fallback={<p class="muted">見つかりません</p>}
                        >
                          <p class="muted">まだアプリがありません</p>
                        </Show>
                      </div>
                    }
                  >
                    {item => <AppRow app={item} screen={props} open={() => openApp(item.id)} refresh={refresh} compact={showDetail()} />}
                  </For>
                </>;
              }}
            </Read>
          </section>
          <Show when={showDetail()}>
            <PanelSplit
              class={styles.splitHandle}
              storageKey="aoitalk:panel-width:apps-list"
              label="アプリ一覧の幅を調整"
              variable="--apps-list-width"
              min={220}
              max={420}
              initial={280}
              reserve={400}
              edge="end"
            />
          </Show>
        </Show>
        <Show when={repository() || showDetail()}>
          <section class={showDetail() ? styles.detail : styles.dashboard}>
            <Show when={showDetail()}>
              <div class={styles.backRow}>
                <button type="button" class={styles.back} onClick={() => repository() ? props.navigate('apps', 'repositories') : apps()}>
                  <Icon name="back" />{repository() ? 'リポジトリ' : 'アプリ'}一覧
                </button>
              </div>
            </Show>
            <Show when={!repository() && registerNotice()?.appId === props.route.id}>
              <div class={registerStyles.partialNotice} role="status">
                <p>{registerNotice()!.text}</p>
              </div>
            </Show>
            <Switch fallback={<RepositoryOverview screen={props} revision={revision()} />}>
              <Match when={repository() && props.route.sub}>
                {id => <RepositoryDetail path={base + '/repositories/' + encodeURIComponent(id())} screen={props} open={openApp} />}
              </Match>
              <Match when={!repository() && showDetail() && props.route.id}>
                {id => (
                  <AppDetailView
                    appId={id()}
                    projectId={scope()}
                    screen={props}
                    changed={changed}
                    takePage={takePage}
                  />
                )}
              </Match>
            </Switch>
          </section>
        </Show>
      </div>
      <Show when={newDialog() || isNewRoute()}>
        <NewAppDialog
          screen={props}
          defaultProjectId={scope()}
          opener={newDialog()?.opener}
          onDone={changed}
          onClose={() => {
            setNewDialog(undefined);
            if (isNewRoute()) props.navigate('apps', 'library', scope());
          }}
        />
      </Show>
      <Show when={registerDialog()}>
        {dialog => (
          <RegisterAppDialog
            screen={props}
            initialSource={dialog().source}
            defaultProjectId={scope()}
            opener={dialog().opener}
            onDone={changed}
            onNotice={(appId, text) => setRegisterNotice({ appId, text })}
            onClose={() => setRegisterDialog(undefined)}
          />
        )}
      </Show>
    </main>
  );
}

const workStates = [
  ['working', '作業中'], ['awaiting_integration', '反映待ち'], ['awaiting_cleanup', '片付け待ち'],
] as const;

function sourceOf(repo: Work) {
  if (repo.kind === 'app') return 'AoiTalk の App';
  return repo.parent_id && repo.source !== 'manual' ? '親フォルダから' : '外のリポジトリ';
}

function agentsOf(repo: Work) {
  return [...new Set(repo.items.flatMap(item => [...item.cards, ...item.external_work]
    .map(work => work.agent_name).filter(Boolean)))].join('、');
}

function RepositoryOverview(props: { screen: ScreenProps; revision: number }) {
  const row = rowActivation();
  const [search, setSearch] = createSignal('');
  const [kind, setKind] = createSignal('');
  const [state, setState] = createSignal('');
  return (
    <Read<components['schemas']['Dashboard']> path={base + '/repositories/dashboard'} reload={props.revision}>
      {(data, refresh) => {
        const rows = createMemo(() => {
          const term = search().trim().toLocaleLowerCase();
          return data.repos.filter(repo =>
            (!kind() || kind() === sourceOf(repo)) &&
            (!state() || (repo.counts.states[state()] ?? 0) > 0) &&
            (!term || [repo.name, repo.path].some(value => value.toLocaleLowerCase().includes(term))));
        });
        return <>
          <header class={styles.row}>
            <h2>リポジトリ <small>{rows().length}件</small></h2>
            <RefreshOnReturn run={refresh}/>
          </header>
          <div class={styles.tools}>
            <select aria-label="登録元" value={kind()} onChange={e => setKind(e.currentTarget.value)}>
              <option value="">すべての登録元</option>
              <option>AoiTalk の App</option><option>外のリポジトリ</option><option>親フォルダから</option>
            </select>
            <div role="group" aria-label="作業の状態" class={styles.states}>
              <For each={workStates}>{([key, title]) =>
                <button type="button" aria-pressed={state() === key ? 'true' : 'false'} onClick={() => setState(state() === key ? '' : key)}>
                  {title} <strong>{data.counts.states[key] ?? 0}</strong>
                </button>}
              </For>
            </div>
            <input type="search" aria-label="リポジトリ名・パスで検索" placeholder="リポジトリ名・パスで検索…"
              value={search()} onInput={e => setSearch(e.currentTarget.value)} />
          </div>
          <div class={styles.repoTable}>
            <table aria-label="リポジトリの作業状況">
              <thead><tr>
                <th>リポジトリ</th><th>登録元</th>
                <For each={workStates}>{([, title]) => <th>{title}</th>}</For>
                <th>未コミット</th><th>担当</th><th>最後の変更</th>
              </tr></thead>
              <tbody><For each={rows()} fallback={<tr><td colspan={8}>該当するリポジトリはありません。</td></tr>}>{repo => {
                const people = agentsOf(repo);
                return <tr>
                  <td><button type="button" onPointerDown={row.down} onClick={e => { if (row.activate(e)) props.screen.navigate('apps', 'repositories', repo.id); }} title={repo.path}>
                    <strong>{repo.name}</strong><small>{repo.path}</small>
                  </button></td>
                  <td>{sourceOf(repo)}<small>{repo.status.branch || repo.default_branch}</small></td>
                  <For each={workStates}>{([key]) =>
                    <td class={(repo.counts.states[key] ?? 0) > 0 ? styles.count : undefined}>{repo.counts.states[key] ?? 0}</td>}
                  </For>
                  <td title={repo.scan_error ?? undefined}>{!repo.status.available || repo.status.clean == null ? '未取得' :
                    repo.status.clean ? 'なし' : repo.status.files?.length ? repo.status.files.length + '件' : 'あり'}</td>
                  <td title={people}>{people || '—'}</td>
                  <td title={repo.latest_commit?.subject ?? undefined}>{dateTime(repo.latest_commit?.date)}
                    <small title={repo.latest_commit?.subject ?? undefined}>{stripLeadingCommitUuid(repo.latest_commit?.subject)}</small></td>
                </tr>;
              }}</For></tbody>
            </table>
          </div>
        </>;
      }}
    </Read>
  );
}

export function latestReleaseLabel(app: App): string | undefined {
  const releases = app.releases;
  if (releases === undefined) return undefined;
  if (releases.length === 0) return '未配布';
  const active = releases.find(r => r.status === 'active' || r.status === 'published');
  return (active ?? releases[0])?.version ?? '未配布';
}

function AppRow(props: { compact: boolean; app: App; screen: ScreenProps; refresh: () => void; open: () => void }) {
  const [error, setError] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const row = rowActivation();
  const archived = () => !!props.app.archived_at;
  const disabled = () => busy() || !props.screen.online;

  async function toggle() {
    if (disabled() || !canManage(props.app, props.screen)) return;
    const next = !archived();
    if (next && !window.confirm('「' + props.app.name + '」をアーカイブしますか？')) return;
    const project = props.screen.route.sub;
    setBusy(true); setError('');
    try {
      const url = base + '/' + encodeURIComponent(props.app.id) + (project ? '?project_id=' + encodeURIComponent(project) : '');
      const reply = await api<{ app: App }>(url, json('PATCH', { archived: next }));
      if (reply.app?.id !== props.app.id || !Object.hasOwn(reply.app, 'archived_at') || !!reply.app.archived_at !== next)
        throw new ApiError(502, 'アーカイブの結果を確認できません。');
      if (next && props.screen.route.id === props.app.id) props.screen.navigate('apps', undefined, project);
      props.refresh();
    } catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }

  return <div class={styles.appRow}>
    <Show when={archived()} fallback={
      <button
        type="button"
        class={styles.option}
        aria-current={props.app.id === props.screen.route.id ? 'page' : undefined}
        onPointerDown={row.down}
        onClick={e => { if (row.activate(e)) props.open(); }}
      >
        <span class={styles.optionTitle}>
          <strong>{props.app.name}</strong>
          <Show when={!props.compact && props.app.visibility === 'public'}>
            <span class={styles.metaBadge}>{visibilityLabel(props.app.visibility)}</span>
          </Show>
        </span>
        <Show when={props.app.description}>
          <span class={props.compact ? registerStyles.summaryCompact : styles.summary}>{props.app.description}</span>
        </Show>
        <Show when={!props.compact}>
          <span class={styles.optionMeta}>
            <Show when={props.app.permission && props.app.permission !== 'admin'}>
              <Access app={props.app} />
            </Show>
            <Show when={latestReleaseLabel(props.app)}>
              {label => <small>{label()}</small>}
            </Show>
            <Show when={props.app.updated_at}>
              <small>更新　{dateTime(props.app.updated_at)}</small>
            </Show>
          </span>
        </Show>
      </button>
    }>
      <div class={styles.option}>
        <span class={styles.optionTitle}>
          <strong>{props.app.name}</strong>
          <span class={styles.statusBadge} data-status="archived">アーカイブ</span>
        </span>
      </div>
    </Show>
    <Show when={canManage(props.app, props.screen)}>
      <AppMenu
        context
        title={props.app.name + 'の操作'}
        ariaLabel={props.app.name + 'の操作'}
        class={styles.rowMenuBtn}
        disabled={disabled()}
        items={[
          { label: archived() ? 'アーカイブ解除' : 'アーカイブ', key: archived() ? 'R' : 'A', run: () => void toggle() },
        ]}
      >
        <Icon name="more" />
      </AppMenu>
    </Show>
    <Show when={error()}><p role="alert">{error()}</p></Show>
  </div>;
}
