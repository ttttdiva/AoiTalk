import { createMemo, createSignal, For, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { api, json, message, type ScreenProps } from '../../platform';
import { dateTime } from '../../shell/Read';
import { createQuery } from '../operations/async';
import type { Declaration } from './action';
import { canRelease } from './AppFields';
import type { App } from './AppPackage';
import styles from './apps.module.css';
import d from './AppDetail.module.css';

const base = '/api/apps';

function releaseStatusLabel(status: string) {
  switch (status) {
    case 'published': return '公開済み';
    case 'active': return '配信中';
    case 'draft': return '下書き';
    case 'deprecated': return '非推奨';
    case 'archived': return '過去版';
    default: return status;
  }
}

export function AppDistribution(props: {
  app: App;
  screen: ScreenProps;
  projectId?: string | undefined;
  refresh: () => void;
  changed: () => void;
}) {
  const [releaseVersion, setReleaseVersion] = createSignal('');
  const [releaseChangelog, setReleaseChangelog] = createSignal('');
  const [releaseBusy, setReleaseBusy] = createSignal(false);
  const [activatingId, setActivatingId] = createSignal('');
  const [releaseError, setReleaseError] = createSignal('');
  const [releaseNotice, setReleaseNotice] = createSignal('');
  const [showCreateRelease, setShowCreateRelease] = createSignal(false);
  const [activatedOverride, setActivatedOverride] = createSignal<{ appId: string; projectId: string; releaseId: string }>();

  const releasable = () => canRelease(props.app) && !props.app.archived_at;
  const releases = () => props.app.releases ?? [];
  const projectQuery = () => props.projectId ? '?project_id=' + encodeURIComponent(props.projectId) : '';
  const runtimePath = createMemo(() =>
    releases().length > 0
      ? base + '/' + encodeURIComponent(props.app.id) + '/runtime' + projectQuery()
      : undefined,
  );
  const runtimeQuery = createQuery<Declaration>(runtimePath);
  const activeReleaseId = createMemo(() => {
    const override = activatedOverride();
    if (override && override.appId === props.app.id && override.projectId === (props.projectId ?? '')) {
      return override.releaseId;
    }
    const data = runtimeQuery.data();
    return data?.release?.id ?? data?.activation?.release_id ?? undefined;
  });

  async function createRelease(e: Event) {
    e.preventDefault();
    if (releaseBusy() || !props.screen.online || !releaseVersion().trim()) return;
    setReleaseBusy(true);
    setReleaseError('');
    setReleaseNotice('');
    try {
      const path = base + '/' + encodeURIComponent(props.app.id) + '/releases' + projectQuery();
      await api(path, json('POST', {
        version: releaseVersion().trim(),
        changelog: releaseChangelog().trim(),
      }));
      setReleaseVersion('');
      setReleaseChangelog('');
      setShowCreateRelease(false);
      setReleaseNotice('新しい版を公開しました。');
      props.refresh();
      props.changed();
    } catch (reason) {
      setReleaseError(message(reason));
    } finally {
      setReleaseBusy(false);
    }
  }

  async function activateRelease(releaseId: string) {
    if (activatingId() || !props.screen.online) return;
    setActivatingId(releaseId);
    setReleaseError('');
    setReleaseNotice('');
    try {
      const path = base + '/' + encodeURIComponent(props.app.id) + '/releases/' + encodeURIComponent(releaseId) + '/activate';
      const reply = await api<Partial<Declaration> | undefined>(path, json('POST', {}));
      const resolvedId = reply?.release?.id ?? reply?.activation?.release_id ?? releaseId;
      if (!props.projectId) {
        setActivatedOverride({ appId: props.app.id, projectId: '', releaseId: resolvedId });
      }
      setReleaseNotice('実行に使う配布版を切り替えました。');
      await runtimeQuery.reload();
      if (runtimeQuery.data()) {
        setActivatedOverride(undefined);
      }
      props.refresh();
      props.changed();
    } catch (reason) {
      setReleaseError(message(reason));
    } finally {
      setActivatingId('');
    }
  }

  return (
    <div class={d.distPanel}>
      <div class={d.sectionBar}>
        <h3 class={d.sectionTitle}>
          配布版 <span class={d.sectionCount}>{releases().length}件</span>
        </h3>
        <Show when={releasable() && !showCreateRelease()}>
          <button
            type="button"
            class="primary"
            disabled={!props.screen.online}
            onClick={() => {
              setShowCreateRelease(true);
              setReleaseError('');
            }}
          >
            <Icon name="add" />新しい版を配布
          </button>
        </Show>
      </div>

      <Show when={showCreateRelease() && releasable()}>
        <form class={d.releaseForm} onSubmit={createRelease}>
          <label>
            バージョン
            <input
              name="version"
              required
              autocomplete="off"
              disabled={releaseBusy()}
              value={releaseVersion()}
              onInput={e => setReleaseVersion(e.currentTarget.value)}
            />
          </label>
          <label>
            変更内容（任意）
            <textarea
              name="changelog"
              rows={2}
              placeholder="この版の変更点"
              disabled={releaseBusy()}
              value={releaseChangelog()}
              onInput={e => setReleaseChangelog(e.currentTarget.value)}
            />
          </label>
          <div class={styles.formActions}>
            <button type="submit" class="primary" disabled={releaseBusy() || !releaseVersion().trim() || !props.screen.online}>
              {releaseBusy() ? '配布版を作成中…' : '新しい版を配布'}
            </button>
            <button type="button" class="outline" disabled={releaseBusy()} onClick={() => setShowCreateRelease(false)}>
              キャンセル
            </button>
          </div>
        </form>
      </Show>

      <Show when={releaseError()}><p role="alert">{releaseError()}</p></Show>
      <Show when={releaseNotice()}><p role="status" class={d.composerNotice}>{releaseNotice()}</p></Show>

      <Show
        when={releases().length > 0}
        fallback={<p class="muted">まだ配布版がありません。</p>}
      >
        <ul class={d.releaseList}>
          <For each={releases()}>
            {release => {
              const isActive = () => activeReleaseId() === release.id;
              return (
                <li class={d.releaseRow}>
                  <div class={d.releaseInfo}>
                    <div class={d.releaseTop}>
                      <strong>{release.version}</strong>
                      <Show when={isActive()}>
                        <span class={styles.statusBadge} data-status="active">実行に使用中</span>
                      </Show>
                      <Show when={release.status !== 'published'}>
                        <span class={styles.statusBadge} data-status={release.status}>
                          {releaseStatusLabel(release.status)}
                        </span>
                      </Show>
                      <span class="muted">{dateTime(release.created_at)}</span>
                    </div>
                    <Show when={release.changelog}>
                      <span class={d.releaseChangelog}>{release.changelog}</span>
                    </Show>
                  </div>
                  <Show when={releasable() && !isActive()}>
                    <button
                      type="button"
                      class="outline"
                      disabled={!!activatingId() || !props.screen.online}
                      onClick={() => void activateRelease(release.id)}
                    >
                      {activatingId() === release.id ? '切り替え中…' : 'この版を使う'}
                    </button>
                  </Show>
                </li>
              );
            }}
          </For>
        </ul>
      </Show>
    </div>
  );
}
