import { createDragReorder } from '../operations/DragReorder';
import { createLocalStartup } from '../localModels';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import type { JSX } from '@solidjs/web';
import type { components } from '../../openapi';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { ProviderLogo } from '../chat/RouteIdentity';
import css from './page.module.css';
import { usePendingWrite, useSettingChange } from './settingHistory';
import { createLeaveNotice } from './autosave';
import { useSources } from './source';
import { ServiceState, Source, StatusBadge } from './Section';
import { ModelPicker, choiceName, prices, sameTarget, type Choice } from './ModelPicker';
import { providerGroup } from './providerOptions';
import { poolLabel } from './selection';
import styles from './settings.module.css';
import { persona } from '../../shell/persona';

type Roles = components['schemas']['ModelRolesViewSchema'];
type Route = components['schemas']['ModelRoleRoutesSchema']['routes'][number];
type Selection = components['schemas']['ModelSelectionView'];

const purposes = {
  summarize: '要約',
  code: 'コード',
  review: 'レビュー',
  research: '調査',
  title: 'タイトル',
} as const;
type Purpose = keyof typeof purposes;

const secondaryKeys: Purpose[] = ['code', 'review', 'research', 'title'];
/** モデルを1つだけ選ぶ用途。値は model_routing.classes に入る。 */
const single = {
  vision: { name: '画像認識' },
  clip_ingest: { name: 'クリップ取り込み' },
  clip_ingest_strong: { name: 'クリップ取り込み（高精度）' },
};
type Single = keyof typeof single;
type Target = { provider?: string; model?: string; reasoning_effort?: string; inherit?: boolean };
type Routing = { settings: { model_routing?: { classes?: Partial<Record<Single, Target>> } } };
type SingleStatus = { saving: boolean; feedback: string; error: string };
const routingPath = '/api/settings?section=preferences';
const policy = '/api/settings/model-selection';
const rolesPath = '/api/model-roles';

function routeKey(route: Route) {
  return route.kind === 'pool'
    ? 'pool/' + route.pool_id
    : route.provider + '/' + route.model + (route.billing === 'paid' ? '#paid' : '');
}

function list(data: Roles, purpose: Purpose): Route[] {
  return data.roles[purpose]?.routes ?? [];
}

function summarizeRank(item: Selection['options'][number]) {
  const billing = { free: 0, local: 1, subscription: 2, paid: 3 }[item.billing] ?? 3;
  const provider = { 'nvidia-nim': 0, openrouter: 1, openai: 2 }[item.provider] ?? 3;
  return billing * 10 + provider;
}

function billingLabel(route: Route, billing: keyof typeof prices | undefined) {
  if (route.kind === 'llm' && route.provider === 'openai') {
    if (billing === 'free') return '日次無料枠';
    if (billing === 'paid') return '月次配布クレジット／従量';
  }
  return (billing && prices[billing]) || '課金区分未確認';
}

function matches(a: Route[], b: Route[]) {
  return a.length === b.length && a.every((route, i) => {
    const other = b[i];
    return other && routeKey(route) === routeKey(other) &&
      (route.kind === 'pool' || (other.kind === 'llm' && route.effort === other.effort &&
        route.campaign === other.campaign && route.billing === other.billing));
  });
}

const routeGroup = (route: Route) => providerGroup(
  route.kind === 'pool' ? { provider: 'routing-profile', model: route.pool_id } : route);

/** 用途1つ分の行。用途、モデル、提供元と料金、操作を全部の行で同じ列にそろえる。 */
function RouteRow(props: {
  label: string;
  /** 提供元のアイコン */
  logo?: string | undefined;
  name?: string | undefined;
  effort?: string | null | undefined;
  meta?: string | undefined;
  action?: JSX.Element | undefined;
  children?: JSX.Element | undefined;
}) {
  return (
    <div class={styles.routeRow} data-setting={props.label}>
      <span class={styles.routeLabel}>{props.label}</span>
      <div class={styles.routeMain}>
        <Show when={props.name} fallback={<span class={css.unit}>未設定</span>}>
          <span class={styles.routeModel}>
            <Show when={props.logo}>{id => <ProviderLogo id={id()} />}</Show>
            <strong>{props.name}</strong>
            <Show when={props.effort}>{value => <span class={css.tag}>{value()}</span>}</Show>
          </span>
        </Show>
        {props.children}
      </div>
      <span class={styles.routeMeta}>{props.meta}</span>
      <div class={styles.routeAction}>{props.action}</div>
    </div>
  );
}

/** 画像認識やクリップ取り込みのモデルを1つ選ぶ。 */
function SinglePurposes(props: {
  initial: Routing;
  options: Selection['options'];
  writable: boolean;
  admin: boolean;
  connect: () => void;
  onStatus: (status: SingleStatus) => void;
  patch: (next: Routing) => void;
}) {
  const [targets, setTargets] = createSignal(() => props.initial.settings.model_routing?.classes ?? {});
  const leftWith = createLeaveNotice();
  // 戻った時に古い選択を出さないよう、離れる時に保存済みの値をページの控えへ渡す。
  const { initial, patch } = untrack(() => ({ initial: props.initial, patch: props.patch }));
  let latest: Routing | undefined;
  let gone = false;
  onSettled(() => () => {
    gone = true;
    if (latest) patch(latest);
  });
  const [open, setOpen] = createSignal<Single | null>(null);
  const [saving, setSaving] = createSignal(false);
  const chosen = (key: Single) => {
    const target = targets()[key];
    return target && !target.inherit && target.provider && target.model ? target : undefined;
  };
  const option = (target: Target) => props.options.find(item => item.provider === target.provider && item.model === target.model);
  const choices = createMemo(() => props.options.filter(item => !item.disabled_by && (open() === 'vision' ? item.vision : item.clip)));

  const record = useSettingChange();
  const track = usePendingWrite();
  const save = (key: Single, target: Target) => track(writeTarget(key, target));
  async function writeTarget(key: Single, target: Target, replay = false): Promise<boolean> {
    if (gone || saving() || !props.writable) return false;
    const previous = targets()[key] ?? { inherit: key === 'clip_ingest_strong' };
    const inherit = key === 'clip_ingest_strong' && (target.inherit ?? !target.provider);
    setSaving(true);
    props.onStatus({ saving: true, feedback: '保存中…', error: '' });
    const prefix = 'model_routing.classes.' + key + '.';
    try {
      await api('/api/settings/batch', { ...json('PATCH', { items: [
        { key: prefix + 'provider', value: target.provider ?? '' },
        { key: prefix + 'model', value: target.model ?? '' },
        { key: prefix + 'reasoning_effort', value: target.reasoning_effort ?? '' },
        { key: prefix + 'inherit', value: inherit },
      ] }), keepalive: true });
      const base = latest ?? initial;
      const classes = { ...base.settings.model_routing?.classes, [key]: { ...target, inherit } };
      latest = { ...base, settings: { ...base.settings, model_routing: { ...base.settings.model_routing, classes } } };
      if (gone) patch(latest);
      setTargets(classes);
      if (!replay && (['provider', 'model', 'reasoning_effort', 'inherit'] as const).some(field =>
        (previous[field] ?? '') !== (classes[key]?.[field] ?? ''))) {
        const name = inherit ? 'クリップ取り込みと同じ' : [target.model, target.reasoning_effort].filter(Boolean).join(' ・ ');
        record(single[key].name, name, forward => writeTarget(key, forward ? target : previous, true));
      }
      props.onStatus({ saving: false, feedback: single[key].name + 'のモデルを保存しました。', error: '' });
      return true;
    } catch (reason) {
      if (!leftWith(single[key].name + 'のモデルを保存できませんでした。' + message(reason))) {
        props.onStatus({ saving: false, feedback: '', error: message(reason) });
      }
      return false;
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <For each={Object.keys(single) as Single[]}>{key => {
        const target = () => chosen(key) ?? (key === 'clip_ingest_strong' ? chosen('clip_ingest') : undefined);
        const opt = () => target() && option(target()!);
        const group = () => target() && providerGroup({ provider: target()!.provider!, model: target()!.model! });
        return (
          <RouteRow
            label={single[key].name}
            logo={group()?.id}
            name={opt() ? choiceName(opt()!) : target()?.model}
            effort={target()?.reasoning_effort}
            meta={[group()?.short, opt() && prices[opt()!.billing]].filter(Boolean).join(' ・ ')}
            action={
              <Show when={props.admin}>
                <button
                  type="button"
                  class={styles.textButton}
                  aria-label={`${single[key].name}のモデルを変更`}
                  disabled={!props.writable || saving()}
                  onClick={() => setOpen(key)}
                >
                  変更
                </button>
              </Show>
            }
          >
            <Show when={key === 'clip_ingest_strong'}>
              <Show when={chosen(key)} fallback={<span class={styles.routeNote}>クリップ取り込みと同じ</span>}>
                <Show when={props.admin}>
                  <button
                    type="button"
                    class={[styles.textButton, styles.routeNote]}
                    aria-label="クリップ取り込み（高精度）をクリップ取り込みと同じにする"
                    disabled={!props.writable || saving()}
                    onClick={() => void save(key, {})}
                  >
                    クリップ取り込みと同じにする
                  </button>
                </Show>
              </Show>
            </Show>
          </RouteRow>
        );
      }}</For>
      <Show when={open()}>{key => (
        <ModelPicker
          title={single[key()].name + 'のモデル'}
          purpose={key() === 'vision' ? 'vision' : 'clip'}
          options={choices()}
          all={props.options}
          single={{ ...chosen(key()), effort: chosen(key())?.reasoning_effort }}
          disabled={!props.writable || saving()}
          submitLabel="変更"
          close={() => setOpen(null)}
          connect={() => { setOpen(null); props.connect(); }}
          choose={(target, effort) => {
            const purpose = key();
            setOpen(null);
            void save(purpose, { provider: target.provider, model: target.model, reasoning_effort: effort ?? '' });
          }}
        />
      )}</Show>
    </>
  );
}

export default function ModelRoutes(props: { screen: ScreenProps }) {
  const identity = () => props.screen.user?.id && [props.screen.user.id, props.screen.user.role].join('/');
  return (
    <Show keyed when={identity()}>{_identity =>
      <div class={styles.inUse}>
        <Source<Roles> path={rolesPath} label="モデル" rows={4}>
          {(data, refresh, patch) => <Editor initial={data} screen={props.screen} refresh={refresh} patch={patch} />}
        </Source>
      </div>
    }</Show>
  );
}

function Editor(props: { initial: Roles; screen: ScreenProps; refresh: () => void; patch: (next: Roles) => void }) {
  const lifetime = new AbortController();
  const leftWith = createLeaveNotice();
  // 戻った時に古い順序を出さないよう、離れる時に保存済みの値をページの控えへ渡す。
  let latest: Roles | undefined;
  const patch = untrack(() => props.patch);
  onSettled(() => () => {
    lifetime.abort();
    if (latest) patch(latest);
  });
  const [saved, setSaved] = createSignal(() => props.initial);
  const [selection, setSelection] = createSignal<Selection | null>(null);
  const [selectionError, setSelectionError] = createSignal('');
  const [selectionNonce, setSelectionNonce] = createSignal(0);
  const [purpose, setPurpose] = createSignal<Purpose>('summarize');
  const [draft, setDraft] = createSignal<Route[] | null>(null);
  const [panelOpen, setPanelOpen] = createSignal(false);
  const [saving, setSaving] = createSignal(false);
  const [stale, setStale] = createSignal(false);
  const [feedback, setFeedback] = createSignal('');
  const [singleStatus, setSingleStatus] = createSignal<SingleStatus>({ saving: false, feedback: '', error: '' });
  const startup = createLocalStartup();
  const [error, setError] = createSignal('');

  const actor = () => props.screen.user?.role === 'admin' ? props.screen.user.id : undefined;
  const initial = createMemo(() => list(saved(), purpose()));
  const routes = () => draft() ?? initial();
  const dirty = () => !matches(initial(), routes());
  const writable = () => !!actor() && !!selection() && props.screen.online && !saving() && !stale();
  const optionFor = (route: Route) => selection()?.options.find(item => sameTarget(
    route.kind === 'llm' ? route : { provider: 'routing-profile', model: route.pool_id }, item));
  const firstOption = (items: Route[]) => items[0] && optionFor(items[0]);

  function displayName(route: Route): string {
    const opt = optionFor(route);
    return opt ? choiceName(opt) : route.kind === 'pool' ? poolLabel(route.pool_id) : route.model;
  }

  function routeMeta(route: Route): string {
    const parts = [routeGroup(route).short, billingLabel(route, cost(route))];
    if (route.kind === 'llm' && route.campaign) parts.push(route.campaign);
    return parts.join(' ・ ');
  }

  const choices = createMemo(() => {
    const compact = purpose() === 'summarize';
    return (selection()?.options ?? []).filter(item => {
      if (item.disabled_by || !item.route) return false;
      if (purpose() === 'summarize' && !item.character) return false;
      return compact || !routes().some(route => optionFor(route) === item);
    }).sort((a, b) => compact
      ? summarizeRank(a) - summarizeRank(b) || a.provider.localeCompare(b.provider) || a.model.localeCompare(b.model)
      : 0);
  });

  const queue = useSources();
  createEffect(() => [actor(), selectionNonce()] as const, ([owner]) => {
    const controller = new AbortController();
    setSelection(null);
    setSelectionError('');
    setPanelOpen(false);
    if (owner) {
      queue.enqueue(() => api<Selection>(policy, { signal: controller.signal }).then(value => {
        if (controller.signal.aborted || lifetime.signal.aborted) return;
        if (!value.revision || !value.project_automation || !Array.isArray(value.options)) throw new Error();
        setSelection(value);
      }).catch(reason => {
        if (controller.signal.aborted || lifetime.signal.aborted) return;
        if (reason instanceof ApiError && [401, 403].includes(reason.status)) {
          setStale(true);
        }
        setSelectionError(message(reason));
      }), 0);
    }
    return () => controller.abort();
  });

  function itemsFor(key: Purpose): Route[] {
    return key === purpose() ? routes() : list(saved(), key);
  }

  function cost(item: Route) {
    return saved().billing_classes[routeKey(item)] ?? optionFor(item)?.billing;
  }

  function edit(key: Purpose, index: number, move: 'remove' | number) {
    if (!writable()) return;
    const items = itemsFor(key).slice();
    setPurpose(key);
    const [entry] = items.splice(index, 1);
    if (!entry) return;
    if (move !== 'remove') items.splice(index + move, 0, entry);
    setDraft(items);
    setFeedback('');
    void Promise.resolve().then(() => saveOrder());
  }

  function problem(reason: unknown) {
    const status = reason instanceof ApiError ? reason.status : 0;
    const denied = status === 401 || status === 403;
    if (status === 409 || denied || !status || status >= 500) {
      setStale(true);
      if (denied) setSelection(null);
    }
    setError(message(reason));
  }

  const record = useSettingChange();
  const track = usePendingWrite();
  const saveOrder = () => track(writeOrder(purpose(), routes()));
  async function writeOrder(key: Purpose, items: Route[], replay = false): Promise<boolean> {
    if (!writable() || (replay ? dirty() : !dirty())) return false;
    const before = saved();
    const previous = list(before, key);
    if (items.some(row => cost(row) === 'paid' && !previous.some(old => routeKey(old) === routeKey(row))) &&
      !window.confirm('従量課金の候補が含まれます。現在の課金許可を維持して保存しますか？')) {
      setDraft(null);
      return false;
    }
    const roles = { ...before.roles, [key]: { routes: items } };
    setSaving(true);
    setError('');
    setFeedback('');
    try {
      const result = await api<Roles>(rolesPath, { ...json('PUT', { expected_version: before.version, roles }), keepalive: true });
      if (result.version !== before.version + 1 || !matches(list(result, key), items)) throw new Error();
      latest = result;
      if (lifetime.signal.aborted) {
        patch(result);
        return false;
      }
      setSaved(result);
      if (!replay) {
        const display = items.map(item => [displayName(item), item.kind === 'llm' && item.effort].filter(Boolean).join(' ・ ')).join(' → ');
        record(purposes[key], display || '未設定', forward => writeOrder(key, forward ? items : previous, true));
      }
      setDraft(null);
      setFeedback(key === 'summarize' ? '要約モデルを保存しました。' : purposes[key] + 'の候補と順序を保存しました。');
      return true;
    } catch (reason) {
      if (!leftWith('モデルを保存できませんでした。' + message(reason))) problem(reason);
      return false;
    } finally {
      if (!lifetime.signal.aborted) setSaving(false);
    }
  }

  function choose(target: Choice, effort: string | null) {
    if (!writable() || !panelOpen() || !choices().includes(target)) return;
    startup.select(target.provider, { ...target, id: target.model });
    const row: Route = target.provider === 'routing-profile' && target.model !== 'free-team'
      ? { kind: 'pool', pool_id: target.model }
      : { kind: 'llm', provider: target.provider, model: target.model, effort };
    const first = routes()[0];
    const replacement = first?.kind === 'llm' && sameTarget(first, target) ? { ...first, effort } : row;
    setDraft(purpose() === 'summarize' ? [replacement] : [...routes(), row]);
    if (purpose() === 'summarize') setPanelOpen(false);
    setFeedback('');
    void Promise.resolve().then(() => saveOrder());
  }

  function openPanel(key: Purpose) {
    if (purpose() !== key) setDraft(null);
    setPurpose(key);
    // 前の保存の完了表示を、これから開く選択画面へ持ち込まない。失敗の表示は残す。
    setFeedback('');
    setSingleStatus(status => status.saving ? status : { ...status, feedback: '' });
    setPanelOpen(true);
  }

  function purposeHint(key: Purpose, items: Route[]): string {
    if (key === 'summarize') {
      if (selection()) {
        if (firstOption(items)?.disabled_by) return '';
        if (!firstOption(items)?.character) {
          return items.length ? '状態分析に使えるか確認できません' : '状態分析に使うモデルが未設定';
        }
        if (persona.available) return `${persona.noun}の状態分析に使用`;
      }
      return '';
    }
    return items.length>1 ? '予備 '+(items.length-1)+'件' : '';
  }

  function renderPurposeRow(key: Purpose) {
    const items = createMemo(() => itemsFor(key));
    const head = () => list(saved(), key)[0];

    const effort = () => {
      const item = head();
      return item?.kind === 'llm' ? item.effort : undefined;
    };

    return (
      <RouteRow
        label={purposes[key]}
        logo={head() && routeGroup(head()!).id}
        name={head() && displayName(head()!)}
        effort={effort()}
        meta={head() && routeMeta(head()!)}
        action={
          <Show when={!!actor() || items().length > 1}>
            <button
              type="button"
              class={styles.textButton}
              aria-label={purposes[key] + (actor() ? 'のモデルを変更' : 'の優先順位を見る')}
              disabled={!!actor() && !writable()}
              onClick={() => openPanel(key)}
            >
              {actor() ? '変更' : '優先順位'}
            </button>
          </Show>
        }
      >
        <Show when={purposeHint(key, items())}>{status => <span class={styles.routeNote}>{status()}</span>}</Show>
      </RouteRow>
    );
  }

  const statusBar = () => (
    <Show when={dirty() || error() || feedback() || startup.status() || singleStatus().error || singleStatus().feedback}>
      <div class={styles.toolbar}>
        <Show when={dirty()}>
          <StatusBadge tone="warn">未保存</StatusBadge>
          <Show when={error() && writable()}>
            <button type="button" class="outline" onClick={() => void saveOrder()}>保存を再試行</button>
          </Show>
        </Show>
        <Show when={stale()}>
          <button type="button" class="outline" disabled={saving()} onClick={() => { setDraft(null); setStale(false); props.refresh(); }}>
            最新の設定で編集を再開
          </button>
        </Show>
        <Show when={startup.status()}><span role="status">{startup.status()}</span></Show>
        <Show when={error()}><span role="alert" class={css.errc}>{error()}</span></Show>
        <Show when={feedback()}><span role="status">{feedback()}</span></Show>
        <Show when={singleStatus().error}><span role="alert" class={css.errc}>{singleStatus().error}</span></Show>
        <Show when={singleStatus().feedback}><span role="status">{singleStatus().feedback}</span></Show>
      </div>
    </Show>
  );
  const image = () => saved().roles.image_generation.primary;
  const connect = () => { setPanelOpen(false); props.screen.navigate('settings', 'connection'); };

  const panelItems = createMemo(() => itemsFor(purpose()));
  const reorder = createDragReorder({ count: () => panelItems().length, disabled: () => !writable(), move: (from,to) => edit(purpose(),from,to-from) });
  const summaryTarget = () => {
    const first = panelItems()[0];
    return first?.kind === 'llm' ? first : {};
  };

  return (
    <>
      <div class={styles.routes}>
        <Show when={actor() && selectionError()}>
          {text => (
            <ServiceState
              name="モデル候補"
              status="取得不可"
              tone="error"
              error={text()}
              actionLabel="モデル候補を再試行"
              onAction={() => {
                setStale(false);
                setSelectionNonce(n => n + 1);
              }}
            />
          )}
        </Show>

        {renderPurposeRow('summarize')}
        <Source<Routing> path={routingPath} label="画像認識とクリップ取り込みのモデル" rows={2}>
          {(data, _refresh, patch) => (
            <SinglePurposes
              patch={patch}
              initial={data}
              options={selection()?.options ?? []}
              writable={writable()}
              admin={!!actor()}
              connect={connect}
              onStatus={setSingleStatus}
            />
          )}
        </Source>
        <div class={styles.routeGroup} data-setting="その他の用途 コード レビュー 調査 タイトル 画像生成">
          <For each={secondaryKeys}>{key => renderPurposeRow(key)}</For>
          <RouteRow
            label="画像生成"
            logo={image()?.provider}
            name={image()?.model}
            effort={image()?.effort}
            meta={image() ? providerGroup(image()!).short : undefined}
          />
        </div>
      </div>

      {/* 選択画面を開いている間は、保存の結果もその中に出す。後ろのページは操作できない。 */}
      <Show when={!panelOpen()}>{statusBar()}</Show>

      <Show when={panelOpen()}>
        <ModelPicker
          title={purposes[purpose()] + (actor() ? 'のモデル' : 'の優先順位')}
          purpose={purpose() === 'summarize' ? 'summarize' : 'route'}
          options={choices()}
          all={selection()?.options ?? []}
          single={purpose() === 'summarize' ? summaryTarget() : undefined}
          disabled={!writable()}
          readOnly={!actor() || !selection()}
          submitLabel={purpose() === 'summarize' ? '変更' : '追加'}
          close={() => setPanelOpen(false)}
          connect={connect}
          choose={choose}
        >
          <Show when={purpose() !== 'summarize' || panelItems().length > 0}>
            <div class={styles.priorityList}>
              <Show when={purpose() !== 'summarize'}>
                <strong class={styles.priorityHead}>優先順位</strong>
              </Show>
              <Show
                when={panelItems().length > 0}
                fallback={<p class="muted">未設定</p>}
              >
                <ol class={styles.priorityItems} aria-label={purpose() === 'summarize' ? '今のモデル' : '優先順位'}>
                  <For each={panelItems()}>{(item, index) => {
                    const effort = item.kind === 'llm' ? item.effort : null;
                    return (
                      <li class={styles.priorityItem} {...reorder.row(index)}>
                        <span class={styles.priorityRank}>{panelItems().length > 1 ? index() + 1 : ''}</span>
                        <div class={styles.priorityTitle}>
                          <ProviderLogo id={routeGroup(item).id} />
                          <strong>{displayName(item)}</strong>
                          <Show when={effort}>
                            {eff => <span class={css.tag}>{eff()}</span>}
                          </Show>
                          <small>{routeMeta(item)}</small>
                          <Show when={selection() && item.kind === 'llm' && !optionFor(item)?.route && !optionFor(item)?.disabled_by}>
                            <span class={[css.unit, css.warnc]}>現在は追加候補にありません</span>
                          </Show>
                          <Show when={purpose() === 'summarize' && index() === 0 && selection() && !optionFor(item)?.disabled_by && !optionFor(item)?.character}>
                            <span class={[css.unit, css.warnc]}>状態分析に使えるか確認できません</span>
                          </Show>
                        </div>
                        <Show when={actor()}>
                          <button
                            type="button"
                            class={styles.textButton}
                            aria-label={displayName(item) + 'を外す'}
                            disabled={!writable()}
                            onClick={() => edit(purpose(), index(), 'remove')}
                          >
                            外す
                          </button>
                        </Show>
                      </li>
                    );
                  }}</For>
                </ol>
              </Show>
            </div>
          </Show>
          {statusBar()}
        </ModelPicker>
      </Show>
    </>
  );
}
