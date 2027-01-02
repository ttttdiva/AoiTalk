import { onSettled, Show } from 'solid-js';
import type { components } from '../../openapi';
import type { ScreenProps } from '../../platform';
import { dateTime } from '../../shell/Read';
import { createQuery } from '../operations/async';
import { AppDevelopment } from './AppDevelopment';
import { stripLeadingCommitUuid } from './commitSubject';
import d from './AppDetail.module.css';

type Work = components['schemas']['RepositoryWork'];

export function RepositoryDetail(props: {
  screen: ScreenProps;
  path: string;
  open: (id: string, page?: string) => void;
}) {
  const workQuery = createQuery<Work>(() => props.path + '/work-items');

  onSettled(() => {
    const onVisible = () => {
      if (document.visibilityState === 'visible' && props.screen.online) void workQuery.reload();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  });

  return (
    <Show
      when={!workQuery.error() || workQuery.data()}
      fallback={
        <div class="read-error">
          <p role="alert">{workQuery.error()}</p>
          <button type="button" class="outline" onClick={() => void workQuery.reload()}>再試行</button>
        </div>
      }
    >
      <Show
        when={workQuery.data()}
        fallback={<p role="status" class="muted">読み込み中…</p>}
      >
        {work => {
          const dirtyCount = () => work().status.files?.length ?? 0;
          const changeLabel = () => {
            if (!work().status.available || work().status.clean == null) return '未取得';
            if (work().status.clean) return '変更なし';
            return dirtyCount() > 0 ? `未コミット ${dirtyCount()}件` : '変更あり';
          };

          return (
            <div class={d.container}>
              <header class={d.header}>
                <div class={d.headerTop}>
                  <h2 class={d.titleHeading}>{work().name}</h2>
                  <Show when={work().app_id}>
                    {appId => (
                      <div class={d.headerActions}>
                        <button type="button" class="outline" onClick={() => props.open(appId())}>
                          アプリを開く
                        </button>
                      </div>
                    )}
                  </Show>
                </div>
                <div class={d.metaRow}>
                  <Show when={work().status.branch || work().default_branch}>
                    {branch => <span class={d.badge}>{branch()}</span>}
                  </Show>
                  <span class={[d.badge, work().status.available && work().status.clean === false ? d.badgeWarn : work().status.clean ? d.badgeOk : undefined]}>
                    {changeLabel()}
                  </span>
                  <Show when={work().status.revision}>
                    {rev => <span class={d.historySha}>{rev().slice(0, 7)}</span>}
                  </Show>
                  <Show when={work().latest_commit}>
                    {commit => (
                      <span title={commit().subject}>
                        {dateTime(commit().date)} · {stripLeadingCommitUuid(commit().subject)}
                      </span>
                    )}
                  </Show>
                </div>
                <div class={d.monoPath}>{work().path}</div>
                <Show when={work().scan_error}><p role="alert">{work().scan_error}</p></Show>
                <Show when={workQuery.error()}><p role="alert">{workQuery.error()}</p></Show>
              </header>

              <AppDevelopment
                screen={props.screen}
                targetName={work().name}
                appId={work().app_id}
                folder={work().path}
                canDevelop={true}
                archived={false}
                items={work().items}
                itemsLoading={workQuery.busy()}
                onSubmitted={() => void workQuery.reload()}
              />
            </div>
          );
        }}
      </Show>
    </Show>
  );
}
