import { createMemo, createSignal, For, Show, untrack } from 'solid-js';
import { createDragReorder } from '../operations/DragReorder';
import { api, json, message, type ScreenProps } from '../../platform';
import css from './page.module.css';
import { Row, Source, StatusBadge, Switch } from './Section';
import { usePendingWrite, useSettingChange } from './settingHistory';
import styles from './settings.module.css';

export type DecisionProviderItem = {
  id: string;
  label: string;
  kind: 'cloud' | 'local';
  enabled: boolean;
  default_enabled: boolean;
  cost_label: string;
  status_label: string;
  ready: boolean;
};

export type DecisionRouterSettings = {
  providers: DecisionProviderItem[];
  effective_order: string[];
  privacy_mode: string;
  applied_targets: string[];
  excluded_targets: {
    purpose: string;
    label: string;
    route: string[];
  }[];
  fallback_label: string;
  can_edit: boolean;
};

const DECISION_PATH = '/api/settings/decision-router';

function sameState(a: DecisionProviderItem[], b: DecisionProviderItem[]) {
  return a.length === b.length && a.every((item, index) => {
    const other = b[index];
    return !!other && item.id === other.id && item.enabled === other.enabled;
  });
}

function DecisionModelsEditor(props: {
  initial: DecisionRouterSettings;
  screen: ScreenProps;
  patch: (next: DecisionRouterSettings) => void;
}) {
  const [saved, setSaved] = createSignal<DecisionRouterSettings>(untrack(() => props.initial));
  const [draft, setDraft] = createSignal<DecisionProviderItem[] | null>(null);
  const [saving, setSaving] = createSignal(false);
  const [error, setError] = createSignal('');
  const [feedback, setFeedback] = createSignal('');

  const items = () => draft() ?? saved().providers;
  const dirty = () => !sameState(saved().providers, items());
  const writable = () => saved().can_edit && props.screen.online && !saving();

  const record = useSettingChange();
  const track = usePendingWrite();

  const effectiveChain = createMemo(() => {
    const enabled = items().filter(item => item.enabled).map(item => item.label);
    return enabled.length > 0
      ? [...enabled, saved().fallback_label].join(' → ')
      : `すべて無効 → ${saved().fallback_label}`;
  });

  const enabledRank = createMemo(() => {
    const map = new Map<string, number>();
    let rank = 1;
    for (const item of items()) {
      if (item.enabled) map.set(item.id, rank++);
    }
    return map;
  });

  async function write(nextItems: DecisionProviderItem[], previous: DecisionRouterSettings, replay = false): Promise<boolean> {
    setSaving(true);
    setError('');
    setFeedback('');
    try {
      const updated = await api<DecisionRouterSettings>(
        DECISION_PATH,
        json('PUT', { providers: nextItems.map(({ id, enabled }) => ({ id, enabled })) }),
      );
      setSaved(updated);
      setDraft(null);
      setFeedback('保存しました');
      if (!replay) {
        const display = updated.providers.filter(item => item.enabled).map(item => item.label).join(' → ') || 'すべて無効';
        record('判定モデルの試行順', display,
          forward => write(forward ? nextItems : previous.providers, saved(), true));
      }
      return true;
    } catch (reason) {
      setError(message(reason));
      return false;
    } finally {
      setSaving(false);
    }
  }

  function commit(nextItems: DecisionProviderItem[]) {
    if (!writable()) return;
    const before = saved();
    setDraft(nextItems);
    void track(write(nextItems, before));
  }

  function toggle(id: string, enabled: boolean) {
    const next = items().map(item => item.id === id ? { ...item, enabled } : item);
    commit(next);
  }

  function move(from: number, to: number) {
    if (from === to) return;
    const next = items().slice();
    const [entry] = next.splice(from, 1);
    if (!entry) return;
    next.splice(to, 0, entry);
    commit(next);
  }

  const reorder = createDragReorder({
    count: () => items().length,
    disabled: () => !writable(),
    move,
  });

  return (
    <div class={styles.inUse} data-setting="判定モデル DecisionRouter フォールバック順">
      <div class={css.rows}>
        <Row label="現在の試行順" setting="現在の試行順">
          <span class={css.unit} data-testid="decision-effective-chain">{effectiveChain()}</span>
        </Row>
        <Row label="適用対象" setting="適用対象">
          <div class={styles.badges}>
            <For each={saved().applied_targets}>
              {target => <StatusBadge tone="ok">{target}</StatusBadge>}
            </For>
          </div>
        </Row>
        <Show when={saved().privacy_mode === 'local_only'}>
          <Row label="外部送信" setting="外部送信">
            <StatusBadge tone="warn">ローカルのみ（クラウド候補をスキップ）</StatusBadge>
          </Row>
        </Show>
      </div>

      <div class={styles.priorityList}>
        <Show when={!saved().can_edit}>
          <div><StatusBadge tone="neutral">閲覧のみ</StatusBadge></div>
        </Show>
        <ol class={styles.priorityItems} aria-label="判定モデルの試行順">
          <For each={items()}>
            {(item, index) => {
              const rank = () => enabledRank().get(item.id);
              const localTone = () => item.ready ? 'ok' : 'neutral';
              return (
                <li
                  class={styles.priorityItem}
                  data-provider-id={item.id}
                  data-enabled={item.enabled ? 'true' : 'false'}
                  {...reorder.row(index)}
                >
                  <span class={styles.priorityRank} aria-label={rank() ? `試行順 ${rank()}` : '無効'}>
                    {rank() ?? '—'}
                  </span>
                  <div class={styles.priorityTitle}>
                    <strong>{item.label}</strong>
                    <span class={css.tag}>{item.kind === 'local' ? 'ローカル' : 'クラウド'}</span>
                    <span class={css.tag}>{item.cost_label}</span>
                    <StatusBadge tone={localTone()}>{item.status_label}</StatusBadge>
                  </div>
                  <Switch
                    checked={item.enabled}
                    disabled={!writable()}
                    label={`${item.label}を有効にする`}
                    onChange={checked => toggle(item.id, checked)}
                  />
                </li>
              );
            }}
          </For>
        </ol>
      </div>

      <div class={css.rows} data-setting="固定ルート 対象外">
        <For each={saved().excluded_targets}>
          {target => (
            <Row label={target.label} setting={target.label}>
              <Show
                when={target.route.length > 0}
                fallback={<span class={css.unit}>明示順を維持</span>}
              >
                <span class={css.unit}>{target.route.join(' → ')}（固定）</span>
              </Show>
            </Row>
          )}
        </For>
      </div>

      <Show when={dirty() || error() || feedback()}>
        <div class={styles.toolbar}>
          <Show when={dirty()}>
            <StatusBadge tone="warn">未保存</StatusBadge>
            <Show when={error() && writable()}>
              <button type="button" class="outline" onClick={() => commit(items())}>
                保存を再試行
              </button>
            </Show>
          </Show>
          <Show when={error()}>
            <span role="alert" class={css.errc}>{error()}</span>
          </Show>
          <Show when={feedback()}>
            <span role="status">{feedback()}</span>
          </Show>
        </div>
      </Show>
    </div>
  );
}

export default function DecisionModels(props: { screen: ScreenProps }) {
  return (
    <Source<DecisionRouterSettings> path={DECISION_PATH} label="判定モデル" rows={3}>
      {(data, _refresh, patch) => (
        <DecisionModelsEditor initial={data} screen={props.screen} patch={patch} />
      )}
    </Source>
  );
}
