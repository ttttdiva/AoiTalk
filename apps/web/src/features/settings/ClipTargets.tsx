import { createSignal, For, Show } from 'solid-js';
import {
  formatClipIngestBreadcrumb, isAllowedClipIngestTarget, normalizeClipIngestTargets,
  parseClipIngestTargets, removeClipIngestTarget, setClipIngestTargetEnabled,
  type ClipIngestTarget,
} from '../../../../../shared/clip-ingest-settings';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { createAutosave } from './autosave';
import { Disclosure, Empty, Row, Source, Switch, Table } from './Section';
import s from './page.module.css';

type Page = { id: string; title: string; system_key?: string; breadcrumb: string[] };
type Settings = { settings: { clip_ingest?: { targets: ClipIngestTarget[] } } };
const path = '/api/users/me/settings';

export default function ClipTargets(props: { screen: ScreenProps }) {
  return (
    <Source<Settings> path={path} label="クリップ取り込み先" rows={3}>
      {result => <Editor screen={props.screen} initial={parseClipIngestTargets(result.settings)} />}
    </Source>
  );
}

function Editor(props: { screen: ScreenProps; initial: ClipIngestTarget[] }) {
  const [rows, setRows] = createSignal(() => props.initial);
  const [query, setQuery] = createSignal('');
  const save = createAutosave(async () => {
    const targets = normalizeClipIngestTargets(rows());
    try {
      const response = await api<Settings>(path, json('PATCH', { clip_ingest: { targets } }));
      if (!Array.isArray(response.settings?.clip_ingest?.targets)) {
        throw new ApiError(502, 'クリップ取り込み先の保存結果を確認できませんでした。');
      }
    } catch (reason) {
      const detail = message(reason);
      const status = reason instanceof ApiError ? reason.status : 0;
      throw new ApiError(status, detail.includes('クリップ取り込み先') ? detail : `クリップ取り込み先を保存できませんでした。${detail}`);
    }
  }, undefined, () => {
    const staticValue = rows();
    return {
      label: 'クリップ取り込み先', value: staticValue,
      display: `登録 ${staticValue.length}件（有効 ${staticValue.filter(row => row.enabled).length}件）`,
      restore() { setRows(staticValue); },
    };
  });
  const disabled = () => !props.screen.online || save.blocked();
  const enabledCount = () => rows().filter(row => row.enabled).length;
  const addSummary = () =>
    rows().length ? `登録済み ${rows().length}件（有効 ${enabledCount()}件）` : '未登録';

  function change(next: ClipIngestTarget[], immediate = true) {
    if (disabled()) return;
    setRows(next);
    if (immediate) queueMicrotask(() => save.change(true));
    else save.change();
  }

  function add(page: Page) {
    if (disabled() || !isAllowedClipIngestTarget(page) || rows().some(row => row.node_id === page.id)) return;
    change([
      ...rows(),
      {
        node_id: page.id,
        label: page.title,
        enabled: true,
        fallback: false,
        routing_hint: '',
        breadcrumb: page.breadcrumb ?? [],
        ...(page.system_key && { node_system_key: page.system_key }),
      },
    ]);
    setQuery('');
  }

  return (
    <>
      <Show when={save.error()}>
        <p role="alert" class={s.sourceError}>
          <span>{save.error()}</span>
          <button type="button" class="outline" disabled={!props.screen.online} onClick={() => save.retry()}>
            保存を再試行
          </button>
        </p>
      </Show>
      <Show
        when={rows().length > 0}
        fallback={<Empty title="取り込み先がありません" />}
      >
        <Table headings={['名前・保存先', '説明', '使う', '']} columns="minmax(0,15rem) minmax(0,1fr) 3.5rem 32px">
          <For each={rows()} keyed={row => row.node_id}>{row => {
            const fullPath = () => formatClipIngestBreadcrumb(row());
            const showPath = () => fullPath() !== row().label;
            return (
              <div class={s.tr}>
                <span>
                  <strong>{row().label}</strong>
                  <Show when={showPath()}>
                    <small class={s.mute} style={{ display: 'block' }}>{fullPath()}</small>
                  </Show>
                </span>
                <span class={s.f} data-l="説明">
                  <textarea
                    rows={2}
                    aria-label={row().label + 'の説明'}
                    placeholder="振り分け条件"
                    disabled={disabled()}
                    value={row().routing_hint}
                    onCompositionStart={save.onCompositionStart}
                    onCompositionEnd={save.onCompositionEnd}
                    onBlur={save.onBlur}
                    onInput={e => change(rows().map(item => item === row() ? { ...item, routing_hint: e.currentTarget.value } : item), false)}
                  />
                </span>
                <Switch
                  label={row().label + 'を有効にする'}
                  checked={row().enabled}
                  disabled={disabled()}
                  onChange={checked => change(setClipIngestTargetEnabled(rows(), row().node_id, checked))}
                />
                  <button
                    type="button"
                    disabled={disabled()}
                    onClick={() => {
                      if (window.confirm(`「${row().label}」を取り込み先から削除しますか？`)) {
                        change(removeClipIngestTarget(rows(), row().node_id));
                      }
                    }}
                  >
                    削除
                  </button>
              </div>
            );
          }}</For>
        </Table>
      </Show>

      <Disclosure
        title="取り込み先を追加"
        summary={addSummary()}
        setting="取り込み先を追加"
      >
        <div class={s.rows}>
          <Row label="ページを検索" save={save} wide>
            <input
              type="search"
              aria-label="取り込み先を検索"
              placeholder="Docsページ名"
              disabled={disabled()}
              value={query()}
              onInput={e => setQuery(e.currentTarget.value)}
            />
            <Show when={query().trim()}>
              <Source<{ pages: Page[] }>
                path={'/api/docs/pages?q=' + encodeURIComponent(query()) + '&limit=30&writable=true'}
                label="取り込み先候補"
                rows={2}
              >
                {result => {
                  const candidates = () => result.pages.filter(isAllowedClipIngestTarget);
                  return (
                    <Show
                      when={candidates().length > 0}
                      fallback={<Empty title="候補がありません" />}
                    >
                      <div class={s.inl}>
                        <For each={candidates()}>{page => (
                          <button
                            type="button"
                            class="outline"
                            disabled={disabled() || rows().some(row => row.node_id === page.id)}
                            onClick={() => add(page)}
                          >
                            {formatClipIngestBreadcrumb({ label: page.title, breadcrumb: page.breadcrumb ?? [] })}
                          </button>
                        )}</For>
                      </div>
                    </Show>
                  );
                }}
              </Source>
            </Show>
          </Row>
        </div>
      </Disclosure>
    </>
  );
}
