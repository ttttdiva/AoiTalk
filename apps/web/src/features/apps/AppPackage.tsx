import { For, Show } from 'solid-js';
import type { ScreenProps } from '../../platform';
import { Read } from '../../shell/Read';
import { Archive } from './Archive';
import styles from './apps.module.css';

export interface AppReleaseSummary {
  id: string;
  version: string;
  status: string;
  changelog?: string | null;
  created_at: string;
}

export interface AppTargetSummary {
  id: string;
  app_id?: string;
  target_key: string;
  display_name?: string | null;
  surface: string;
  runtime: string;
  execution_host?: string | null;
  entrypoint?: string | null;
}

export interface App {
  id: string;
  name: string;
  description?: string | null;
  permission?: string;
  visibility: string;
  archived_at?: string | null;
  updated_at?: string | null;
  owner_user_id?: string | null;
  binding_mode?: string | null;
  selected_release?: AppReleaseSummary | null;
  related_project_ids?: string[];
  releases?: AppReleaseSummary[];
  targets?: AppTargetSummary[];
}

export function embeddedWebTargets(app: App): AppTargetSummary[] {
  return (app.targets ?? []).filter(t => t.surface === 'embedded_web' && t.runtime === 'static_web');
}

const access = new Map(Object.entries({ viewer: '閲覧', runner: '実行', developer: '開発', maintainer: '保守', admin: '管理' }));

export function Access(props: { app: App }) {
  return <span class={styles.access}>権限　{access.get(props.app.permission ?? '') ?? '未確認'}</span>;
}

export function canRun(app: App) {
  return ['runner', 'developer', 'maintainer', 'admin'].includes(app.permission ?? '');
}

export function AppPackage(props: { app: App; projectId?: string | undefined; online: boolean }) {
  return <Show when={canRun(props.app) && !props.app.archived_at}>
    <Archive appName={props.app.name} appId={props.app.id} projectId={props.projectId} online={props.online} />
  </Show>;
}

export function ProjectApps(props: { screen: ScreenProps; projectId: string }) {
  return <section class={styles.related} aria-label="関連アプリ">
    <div class={styles.row}>
      <h3>関連アプリ</h3>
      <button class="outline" onClick={() => props.screen.navigate('apps', undefined, props.projectId)}>Appsで開く</button>
    </div>
    <Read<{ apps: App[] }> path={'/api/apps?project_id=' + encodeURIComponent(props.projectId)}>
      {data => <For each={(data.apps ?? []).filter(a => !a.archived_at && a.related_project_ids?.includes(props.projectId))}
        fallback={<p class="muted">利用できる関連アプリはありません。</p>}>{app =>
        <div class={styles.package}>
          <div class={styles.inline}>
            <button onClick={() => props.screen.navigate('apps', app.id, props.projectId)}>{app.name}を開く</button>
            <Access app={app} />
          </div>
          <AppPackage app={app} projectId={props.projectId} online={props.screen.online} />
        </div>}
      </For>}
    </Read>
  </section>;
}
