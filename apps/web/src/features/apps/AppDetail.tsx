import { createMemo, createSignal, For, Match, onSettled, Show, Switch, untrack } from 'solid-js';
import type { components } from '../../openapi';
import { Icon } from '../../Icon';
import { api, ApiError, apiUrl, json, message, type ScreenProps } from '../../platform';
import { dateTime } from '../../shell/Read';
import { createQuery, createTabGuard } from '../operations/async';
import { AppDevelopment } from './AppDevelopment';
import { AppDistribution } from './AppDistribution';
import {
  AppDescriptionField,
  AppNameField,
  AppVisibilityControl,
  canDevelop,
  canManage,
} from './AppFields';
import { AppMenu, type MenuItem } from './AppMenu';
import { Access, canRun, embeddedWebTargets, type App } from './AppPackage';
import { AppSource } from './AppSource';
import { ArchiveStatus, useArchiveDownload } from './Archive';
import Runtime from './Runtime';
import styles from './apps.module.css';
import d from './AppDetail.module.css';

type Repository = components['schemas']['RepositoryResponse'];
type Work = components['schemas']['RepositoryWork'];
type TabId = 'develop' | 'run' | 'distribute';

const base = '/api/apps';
const tabOrder: readonly TabId[] = ['develop', 'run', 'distribute'];

function resolveInitialTab(page: string | undefined, app: App): TabId {
  if (page === '利用') return 'run';
  if (page === 'リリース') return 'distribute';
  if (page === '設定') return 'develop';
  if (embeddedWebTargets(app).length > 0) return 'run';
  return canDevelop(app) ? 'develop' : 'run';
}

export function AppDetailView(props: {
  appId: string;
  projectId?: string | undefined;
  screen: ScreenProps;
  changed: () => void;
  page?: string | undefined;
  takePage?: (id: string) => string | undefined;
}) {
  const detailPath = createMemo(() =>
    base + '/' + encodeURIComponent(props.appId) + (props.projectId ? '?project_id=' + encodeURIComponent(props.projectId) : ''),
  );
  const query = createQuery<{ app: App }>(detailPath);
  const app = () => query.data()?.app;
  const instanceKey = createMemo(() => (app() ? `${props.appId}\0${props.projectId ?? ''}` : undefined));

  return (
    <Show
      when={!query.error() || app()}
      fallback={
        <div class="read-error">
          <p role="alert">{query.error()}</p>
          <button type="button" class="outline" onClick={() => void query.reload()}>再試行</button>
        </div>
      }
    >
      <Show when={instanceKey()} keyed fallback={<p role="status" class="muted">読み込み中…</p>}>
        {_key => {
          const page = untrack(() => (props.takePage ? props.takePage(props.appId) : props.page));
          return (
            <AppDetail
              screen={props.screen}
              app={app()!}
              refresh={() => void query.reload()}
              changed={props.changed}
              page={page}
              reloadError={query.error()}
            />
          );
        }}
      </Show>
    </Show>
  );
}

export function AppDetail(props: {
  page?: string | undefined;
  app: App;
  screen: ScreenProps;
  refresh: () => void;
  changed: () => void;
  reloadError?: string | undefined;
}) {
  const appId = createMemo(() => props.app.id);
  const [tab, setTab] = createSignal<TabId>(() => {
    void appId();
    return resolveInitialTab(untrack(() => props.page), untrack(() => props.app));
  });
  const [selectedTargetKey, setSelectedTargetKey] = createSignal<string | undefined>(undefined);
  const [archiveBusy, setArchiveBusy] = createSignal(false);
  const [archiveError, setArchiveError] = createSignal('');
  const [sourceTick, setSourceTick] = createSignal(0);
  const tabRefs: Partial<Record<TabId, HTMLButtonElement>> = {};

  const tabGuard = createTabGuard(() => props.screen);

  const editable = () => canManage(props.app, props.screen);
  const developable = () => canDevelop(props.app);
  const notOwner = () => Boolean(props.app.owner_user_id && props.app.owner_user_id !== props.screen.user?.id);
  const downloadable = () => canRun(props.app) && !props.app.archived_at;
  const releaseCount = () => props.app.releases?.length ?? 0;

  const webTargets = createMemo(() => embeddedWebTargets(props.app));
  const activeWebTarget = createMemo(() => {
    const list = webTargets();
    if (!list.length) return undefined;
    const key = selectedTargetKey();
    return (key ? list.find(t => t.target_key === key) : undefined) ?? list[0];
  });
  const embedSrc = createMemo(() => {
    const target = activeWebTarget();
    if (!target) return '';
    const projectId = props.screen.route.sub;
    const query = projectId ? '?project_id=' + encodeURIComponent(projectId) : '';
    return apiUrl(
      base + '/' + encodeURIComponent(props.app.id) + '/targets/' + encodeURIComponent(target.target_key) + '/embed' + query,
    );
  });

  const archiveProps = createMemo(() => ({
    appId: props.app.id,
    appName: props.app.name,
    projectId: props.screen.route.sub,
    online: props.screen.online,
  }));
  const archive = useArchiveDownload(archiveProps);

  // Related projects for small inline link(s) in meta row
  const projectsQuery = createQuery<{ projects: { id: string; name: string }[] }>(() =>
    props.app.related_project_ids?.length ? '/api/projects' : undefined,
  );
  const relatedProjects = createMemo(() => {
    const ids = props.app.related_project_ids ?? [];
    if (!ids.length) return [];
    const list = projectsQuery.data()?.projects ?? [];
    return ids
      .map(id => list.find(p => p.id === id))
      .filter((p): p is { id: string; name: string } => Boolean(p));
  });

  // Repository lookup for folder path & work-items (only loaded when on 開発 tab and owned)
  const reposQuery = createQuery<Repository[]>(() =>
    tab() === 'develop' && !notOwner() ? base + '/repositories' : undefined,
  );
  const matchedRepo = createMemo(() =>
    (reposQuery.data() ?? []).find(repo => repo.app_id === props.app.id),
  );
  const workQuery = createQuery<Work>(() =>
    tab() === 'develop' && !notOwner() && matchedRepo()?.id
      ? base + '/repositories/' + encodeURIComponent(matchedRepo()!.id) + '/work-items'
      : undefined,
  );

  // Auto-refresh when returning to the browser tab
  onSettled(() => {
    const onVisible = () => {
      if (document.visibilityState === 'visible' && props.screen.online) {
        props.refresh();
        if (tab() === 'develop') {
          if (!notOwner()) void workQuery.reload();
          setSourceTick(v => v + 1);
        }
      }
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  });

  function onFieldSaved() {
    props.refresh();
    props.changed();
  }

  function selectTab(next: TabId) {
    if (next === tab()) return;
    if (!tabGuard.allowed()) return;
    setTab(next);
  }

  function onTabKeyDown(e: KeyboardEvent) {
    if (e.isComposing || e.keyCode === 229) return;
    const idx = tabOrder.indexOf(tab());
    let nextIdx = -1;
    if (e.key === 'ArrowRight') nextIdx = (idx + 1) % tabOrder.length;
    else if (e.key === 'ArrowLeft') nextIdx = (idx + tabOrder.length - 1) % tabOrder.length;
    else if (e.key === 'Home') nextIdx = 0;
    else if (e.key === 'End') nextIdx = tabOrder.length - 1;
    else return;
    e.preventDefault();
    const next = tabOrder[nextIdx]!;
    if (next !== tab() && !tabGuard.allowed()) return;
    setTab(next);
    tabRefs[next]?.focus();
  }

  async function toggleArchive() {
    if (archiveBusy() || !props.screen.online || !editable()) return;
    const next = !props.app.archived_at;
    if (next && !window.confirm('「' + props.app.name + '」をアーカイブしますか？')) return;
    const projectId = props.screen.route.sub;
    setArchiveBusy(true);
    setArchiveError('');
    try {
      const path = base + '/' + encodeURIComponent(props.app.id) + (projectId ? '?project_id=' + encodeURIComponent(projectId) : '');
      const result = await api<{ app: App }>(path, json('PATCH', { archived: next }));
      if (!result.app?.id || result.app.id !== props.app.id) {
        throw new ApiError(502, 'アーカイブの結果を確認できませんでした。');
      }
      props.changed();
      if (next) props.screen.navigate('apps', undefined, projectId);
      else props.refresh();
    } catch (reason) {
      setArchiveError(message(reason));
    } finally {
      setArchiveBusy(false);
    }
  }

  const menuItems = createMemo<MenuItem[]>(() => {
    const items: MenuItem[] = [];
    if (downloadable()) {
      items.push({
        label: 'ダウンロード設定',
        disabled: archive.busy() || !props.screen.online,
        run: () => archive.openSettings(),
      });
    }
    if (editable()) {
      items.push({
        label: props.app.archived_at ? 'アーカイブ解除' : 'アーカイブ',
        key: props.app.archived_at ? 'R' : 'A',
        disabled: archiveBusy() || !props.screen.online,
        run: () => void toggleArchive(),
      });
    }
    return items;
  });

  const targetProjectId = createMemo(() =>
    props.screen.route.sub || props.app.related_project_ids?.[0] || undefined,
  );

  return (
    <div class={d.container}>
      <header class={d.header}>
        <div class={d.headerTop}>
          <AppNameField app={props.app} screen={props.screen} editable={editable()} onSaved={onFieldSaved} />
          <div class={d.headerActions}>
            <Show when={downloadable()}>
              <button
                type="button"
                class="outline"
                disabled={archive.disabled()}
                onClick={() => void archive.download()}
              >
                {archive.busy() ? 'ダウンロード中…' : 'ZIPをダウンロード'}
              </button>
            </Show>
            <Show when={menuItems().length > 0}>
              <AppMenu
                title={props.app.name + ' の操作'}
                ariaLabel="その他の操作"
                class={['outline', d.moreBtn]}
                disabled={!props.screen.online && !downloadable()}
                items={menuItems()}
              >
                <Icon name="more" />
              </AppMenu>
            </Show>
          </div>
        </div>

        <div class={d.metaRow}>
          <AppVisibilityControl app={props.app} screen={props.screen} editable={editable()} onSaved={onFieldSaved} />
          <For each={relatedProjects()}>
            {project => (
              <button
                type="button"
                class={d.projectLink}
                onClick={() => props.screen.navigate('projects', project.id)}
              >
                <Icon name="projects" />
                <span>{project.name}</span>
              </button>
            )}
          </For>
          <Show when={props.app.updated_at}>
            <span>更新 {dateTime(props.app.updated_at)}</span>
          </Show>
          <Show when={props.app.permission && props.app.permission !== 'admin'}>
            <Access app={props.app} />
          </Show>
          <Show when={props.app.archived_at}>
            <span class={styles.statusBadge} data-status="archived">アーカイブ済み</span>
          </Show>
        </div>

        <AppDescriptionField app={props.app} screen={props.screen} editable={editable()} onSaved={onFieldSaved} />
        <Show when={props.reloadError}><p role="alert">{props.reloadError}</p></Show>
      </header>

      <Show when={downloadable()}>
        <ArchiveStatus controller={archive} appProps={archiveProps()} />
      </Show>

      <Show when={archiveError()}><p role="alert">{archiveError()}</p></Show>

      <div class={d.tabBar} role="tablist" aria-label="アプリ詳細の表示" onKeyDown={onTabKeyDown}>
        <button
          ref={el => { tabRefs.develop = el; }}
          type="button"
          role="tab"
          aria-selected={tab() === 'develop' ? 'true' : 'false'}
          tabindex={tab() === 'develop' ? 0 : -1}
          class={d.tabBtn}
          onClick={() => selectTab('develop')}
        >
          開発
        </button>
        <button
          ref={el => { tabRefs.run = el; }}
          type="button"
          role="tab"
          aria-selected={tab() === 'run' ? 'true' : 'false'}
          tabindex={tab() === 'run' ? 0 : -1}
          class={d.tabBtn}
          onClick={() => selectTab('run')}
        >
          実行
        </button>
        <button
          ref={el => { tabRefs.distribute = el; }}
          type="button"
          role="tab"
          aria-selected={tab() === 'distribute' ? 'true' : 'false'}
          tabindex={tab() === 'distribute' ? 0 : -1}
          class={d.tabBtn}
          onClick={() => selectTab('distribute')}
        >
          配布
          <Show when={releaseCount() > 0}>
            <span class={d.tabBadge}>{releaseCount()}</span>
          </Show>
        </button>
      </div>

      <Switch>
        <Match when={tab() === 'develop'}>
          <div class={d.devLayout}>
            <AppDevelopment
              screen={tabGuard.screen()}
              targetName={props.app.name}
              appId={props.app.id}
              projectId={targetProjectId()}
              notOwner={notOwner()}
              folder={matchedRepo()?.path}
              folderLoading={reposQuery.busy()}
              folderUnavailableReason={
                reposQuery.error()
                  ? '作業フォルダの取得に失敗したため依頼を送れません。'
                  : 'このアプリの作業フォルダを確認できないため、ここからは依頼できません。'
              }
              onRetryFolder={() => void reposQuery.reload()}
              canDevelop={developable()}
              archived={!!props.app.archived_at}
              items={workQuery.data()?.items}
              itemsLoading={reposQuery.busy() || workQuery.busy()}
              itemsError={workQuery.error()}
              onRetryItems={() => void workQuery.reload()}
              onSubmitted={() => {
                void workQuery.reload();
                setSourceTick(v => v + 1);
              }}
            />
            <AppSource
              appId={props.app.id}
              projectId={props.screen.route.sub}
              screen={props.screen}
              canDevelop={developable()}
              archived={!!props.app.archived_at}
              reloadTick={sourceTick()}
              onImported={() => {
                props.refresh();
                props.changed();
              }}
            />
          </div>
        </Match>

        <Match when={tab() === 'run'}>
          <div class={d.runPanel}>
            <Show when={activeWebTarget()}>
              <div class={d.embedSection}>
                <Show when={webTargets().length > 1}>
                  <div class={d.segment} role="group" aria-label="画面の切り替え">
                    <For each={webTargets()}>
                      {item => (
                        <button
                          type="button"
                          aria-pressed={activeWebTarget()?.target_key === item.target_key ? 'true' : 'false'}
                          onClick={() => setSelectedTargetKey(item.target_key)}
                        >
                          {item.display_name || item.target_key}
                        </button>
                      )}
                    </For>
                  </div>
                </Show>
                <iframe
                  title={activeWebTarget()?.display_name || props.app.name}
                  src={embedSrc()}
                  class={d.embedFrame}
                  sandbox="allow-scripts allow-forms allow-downloads"
                  referrerpolicy="no-referrer"
                />
              </div>
            </Show>
            <Show
              when={releaseCount() > 0}
              fallback={
                <Show when={webTargets().length === 0}>
                  <div class={d.emptyRun}>
                    <p class="muted">まだ配布版がありません。</p>
                    <Show when={!props.app.archived_at}>
                      <button type="button" class="primary" onClick={() => selectTab('distribute')}>
                        配布する
                      </button>
                    </Show>
                  </div>
                </Show>
              }
            >
              <Runtime appId={props.app.id} screen={props.screen} canRun={canRun(props.app)} />
            </Show>
          </div>
        </Match>

        <Match when={tab() === 'distribute'}>
          <AppDistribution
            app={props.app}
            screen={props.screen}
            projectId={props.screen.route.sub}
            refresh={props.refresh}
            changed={props.changed}
          />
        </Match>
      </Switch>
    </div>
  );
}
