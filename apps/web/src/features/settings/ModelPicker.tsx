import { modelName } from '../localModels';
import { ProviderLogo } from '../chat/RouteIdentity';
import { Choice } from '../../Choice';
import { Icon } from '../../Icon';
import { showModal } from '../../shell/layers';
import { createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import type { JSX } from '@solidjs/web';
import type { components } from '../../openapi';
import { effortOptions } from './selection';
import { blockedProviders, providerGroup, type PickerPurpose, type ProviderGroup } from './providerOptions';
import type { CatalogData } from './Models';
import { useSource } from './source';
import css from './page.module.css';
import styles from './settings.module.css';

export type Choice = components['schemas']['ModelSelectionOption'];
export function choiceName(item: Choice) {
  return modelName(item.provider, { ...item, id: item.model });
}
export const prices = { free: '無料', subscription: '定額', local: 'ローカル', paid: '従量課金' };

export function sameTarget(a: Pick<Choice, 'provider' | 'model'>, b: Pick<Choice, 'provider' | 'model'>) {
  return a.provider === b.provider && a.model === b.model;
}

type Privacy = { settings: { external_model_privacy?: { mode?: string } } };

export function ModelPicker(props: {
  title: string;
  purpose: PickerPurpose;
  options: Choice[];
  /** サーバーが返した候補の全部。この用途で選べない提供元の理由を出すために使う。 */
  all: Choice[];
  /** 単一選択では現在のモデルを選択済みにして、強さだけでも変更できるようにする。 */
  single?: { provider?: string; model?: string; effort?: string | null | undefined } | undefined;
  disabled: boolean;
  readOnly?: boolean | undefined;
  submitLabel: string;
  choose: (value: Choice, effort: string | null) => void;
  close: () => void;
  connect: () => void;
  children?: JSX.Element | undefined;
}) {
  let dialog!: HTMLDialogElement;
  let search: HTMLInputElement | undefined;
  let choices: HTMLDivElement | undefined;
  let providerBox: HTMLDivElement | undefined;
  const opener = document.activeElement instanceof HTMLElement ? document.activeElement : undefined;
  const [provider, setProvider] = createSignal('');
  const [input, setInput] = createSignal('');
  const [filter, setFilter] = createSignal('');
  const current = untrack(() => props.single);
  const editable = !untrack(() => props.readOnly);
  const catalog = editable ? useSource<CatalogData>('/api/llm/models') : undefined;
  const privacy = editable ? useSource<Privacy>('/api/settings?section=preferences') : undefined;
  const initial = untrack(() => props.options.find(item => item.provider === current?.provider && item.model === current?.model));
  const [draftEffort, setEffort] = createSignal(current?.effort ?? '');
  const [take, setTake] = createSignal(40);
  const [focusIndex, setFocusIndex] = createSignal(0);
  const [picked, setPicked] = createSignal<Choice | null>(initial ?? null);
  const efforts = createMemo<readonly string[]>(() => {
    if (!current) return effortOptions;
    const item = picked();
    if (!item) return [];
    const entry = catalog?.data()?.providers?.find(row => row.id === item.provider);
    if (!entry) return [];
    for (const models of [entry.chat_models, entry.available_models, entry.models]) {
      const options = models?.find(model => model.id === item.model)?.reasoning_effort_options;
      if (options) return options;
    }
    return [];
  });
  const effort = () => efforts().includes(draftEffort()) ? draftEffort() : '';

  const providers = createMemo(() => {
    const seen = new Map<string, ProviderGroup & { count: number }>();
    for (const item of props.options) {
      const group = providerGroup(item);
      const entry = seen.get(group.id);
      if (entry) entry.count++;
      else seen.set(group.id, { ...group, count: 1 });
    }
    const list = [...seen.values()];
    return list.length > 1
      ? [{ id: '', label: 'すべて', short: 'すべて', count: props.options.length }, ...list]
      : [];
  });
  const blocked = createMemo(() => blockedProviders({
    all: props.all,
    selectable: props.options,
    purpose: props.purpose,
    catalog: catalog?.data(),
    localOnly: privacy?.data()?.settings.external_model_privacy?.mode === 'local_only',
  }));
  const billings = createMemo(() =>
    Object.entries(prices).filter(([value]) => props.options.some(item => item.billing === value)));

  const matches = createMemo(() => {
    const terms = input().toLowerCase().trim().split(/\s+/).filter(Boolean);
    const items = props.options.filter(item => {
      const group = providerGroup(item);
      if (provider() && group.id !== provider()) return false;
      if (filter() && item.billing !== filter()) return false;
      if (!terms.length) return true;
      const text = [item.provider, group.label, item.model, choiceName(item)].join(' ').toLowerCase();
      return terms.every(term => text.includes(term));
    });
    if (initial && items.includes(initial)) return [initial, ...items.filter(item => item !== initial)];
    return items;
  });

  const shown = createMemo(() => matches().slice(0, take()));

  function reset() {
    setPicked(null);
    setTake(40);
    setFocusIndex(0);
    if (choices) choices.scrollTop = 0;
  }

  function focus(index: number) {
    setFocusIndex(index);
    choices?.querySelectorAll<HTMLButtonElement>('button')[index]?.focus();
  }

  const plainKey = (event: KeyboardEvent) =>
    !event.altKey && !event.metaKey && !event.ctrlKey && !event.isComposing && event.keyCode !== 229;

  function move(event: KeyboardEvent, index: number) {
    if (!plainKey(event)) return;
    const last = shown().length - 1;
    const next = event.key === 'ArrowDown' ? Math.min(index + 1, last) :
      event.key === 'ArrowUp' ? Math.max(index - 1, 0) :
      event.key === 'Home' ? 0 : event.key === 'End' ? last : -1;
    if (next === -1) return;
    event.preventDefault();
    focus(next);
  }

  function chooseProvider(id: string) {
    if (id === provider()) return;
    setProvider(id);
    reset();
  }

  function moveProvider(event: KeyboardEvent, index: number) {
    if (!plainKey(event)) return;
    const count = providers().length;
    const next = event.key === 'ArrowDown' || event.key === 'ArrowRight' ? (index + 1) % count :
      event.key === 'ArrowUp' || event.key === 'ArrowLeft' ? (index - 1 + count) % count :
      event.key === 'Home' ? 0 : event.key === 'End' ? count - 1 : -1;
    if (next === -1) return;
    event.preventDefault();
    chooseProvider(providers()[next]!.id);
    providerBox?.querySelectorAll<HTMLButtonElement>('[role=radio]')[next]?.focus();
  }

  const valid = () => {
    const value = picked();
    const settling = !!current && (catalog?.refreshing() || (catalog?.failure() && value === initial && current.effort));
    return !settling && !props.disabled && !props.readOnly && value != null && shown().includes(value);
  };

  onSettled(() => {
    if (!dialog.open) showModal(dialog);
    // 指で触る端末では、開いた直後に文字入力のキーボードを出さない。
    if (!window.matchMedia?.('(pointer: coarse)').matches) search?.focus({ preventScroll: true });
    return () => {
      if (dialog.open) dialog.close();
      queueMicrotask(() => {
        const active = document.activeElement;
        if (opener?.isConnected && (!active || active === document.body || dialog.contains(active))) {
          opener.focus({ preventScroll: true });
        }
      });
    };
  });

  return (
    <dialog
      ref={dialog}
      class={[styles.picker, !props.readOnly && styles.pickerTall]}
      aria-label={props.title}
      onCancel={event => { event.preventDefault(); props.close(); }}
    >
      <header>
        <h3>{props.title}</h3>
        <button type="button" class={styles.pickerClose} aria-label="閉じる" onClick={() => props.close()}>
          <Icon name="close" />
        </button>
      </header>

      <div class={styles.pickerSection}>{props.children}</div>

      <Show when={!props.readOnly}>
        <div class={styles.pickerBody}>
          <div class={styles.pickerSide}>
            <Show when={providers().length > 0}>
              <div class={styles.providers} role="radiogroup" aria-label="提供元" ref={providerBox}>
                <For each={providers()}>{(item, index) => (
                  <button
                    type="button"
                    role="radio"
                    class={styles.provider}
                    aria-checked={provider() === item.id ? 'true' : 'false'}
                    tabindex={provider() === item.id ? 0 : -1}
                    disabled={props.disabled}
                    onKeyDown={event => moveProvider(event, index())}
                    onClick={() => chooseProvider(item.id)}
                  >
                    <Show when={item.id}>{id => <ProviderLogo id={id()} />}</Show>
                    <span>{item.label}</span>
                    <small>{item.count}</small>
                  </button>
                )}</For>
              </div>
            </Show>
            <Show when={blocked().length > 0}>
              <details class={styles.blocked} open={!window.matchMedia?.('(max-width: 760px)').matches}>
                <summary>選べない提供元<small>{blocked().length}</small></summary>
                <ul aria-label="選べない提供元">
                  <For each={blocked()}>{item => (
                    <li>
                      <ProviderLogo id={item.id} />
                      <span>{item.label}</span>
                      <small>{item.reason}</small>
                    </li>
                  )}</For>
                </ul>
                <button type="button" class={styles.textButton} onClick={() => props.connect()}>提供元の設定</button>
              </details>
            </Show>
          </div>

          <div class={styles.pickerMain}>
            <div class={styles.filters}>
              <input
                ref={search}
                type="search"
                autocomplete="off"
                aria-label="候補を検索"
                placeholder="モデルを検索…"
                value={input()}
                onInput={event => { setInput(event.currentTarget.value); reset(); }}
                onKeyDown={event => {
                  // 入力が残っている間の Escape は、画面を閉じずに検索だけを消す。
                  if (event.key !== 'Escape' || event.isComposing || !input()) return;
                  event.preventDefault();
                  event.stopPropagation();
                  setInput('');
                  reset();
                }}
              />
              <Show when={billings().length > 1}>
                <Choice
                  label="料金で絞り込む"
                  value={filter()}
                  onChange={value => { setFilter(value); reset(); }}
                  options={[
                    { value: '', label: 'すべての料金' },
                    ...billings().map(([value, label]) => ({ value, label })),
                  ]}
                />
              </Show>
              <span class={styles.count} role="status">{matches().length}件</span>
            </div>

            <div class={styles.choices} ref={choices}>
              <div role="toolbar" aria-label="モデル候補" aria-orientation="vertical">
                <For
                  each={shown()}
                  fallback={<p class="muted">{props.options.length ? '一致するモデルはありません。' : '選べるモデルはありません。'}</p>}
                >{(item, index) => {
                  const group = providerGroup(item);
                  return (
                    <button
                      type="button"
                      class={styles.pick}
                      aria-pressed={picked() === item ? 'true' : 'false'}
                      aria-label={[
                        choiceName(item),
                        group.label,
                        item.model !== item.label ? item.model : '',
                        prices[item.billing],
                        item === initial ? '使用中' : '',
                      ].filter(Boolean).join(' ')}
                      tabindex={focusIndex() === index() ? 0 : -1}
                      onFocus={() => setFocusIndex(index())}
                      onKeyDown={event => move(event, index())}
                      onClick={() => {
                        if (current && item !== picked()) setEffort(item === initial ? current.effort ?? '' : '');
                        setPicked(item);
                      }}
                    >
                      <ProviderLogo id={group.id} />
                      <span class={styles.pickName}>
                        <strong>{choiceName(item)}</strong>
                        <Show when={item === initial}><span class={css.tag}>使用中</span></Show>
                        <small>{[
                          providers().length && !provider() ? group.short : '',
                          item.label && item.label !== item.model ? item.model : '',
                        ].filter(Boolean).join(' ・ ')}</small>
                      </span>
                      <span class={styles.pickPrice} data-billing={item.billing}>{prices[item.billing]}</span>
                    </button>
                  );
                }}</For>
              </div>
              <Show when={take() < matches().length}>
                <button
                  type="button"
                  class="outline"
                  onClick={() => {
                    const index = shown().length;
                    setTake(n => n + 40);
                    onSettled(() => { if (dialog.open && index < shown().length) focus(index); });
                  }}
                >
                  続きを表示
                </button>
              </Show>
            </div>
          </div>
        </div>

        <footer>
          <div class={styles.picked}>
            <Show when={picked()} fallback={<span class="muted">モデルを選択</span>}>
              {item => (
                <>
                  <ProviderLogo id={providerGroup(item()).id} />
                  <strong>{choiceName(item())}</strong>
                  <small>{prices[item().billing]}</small>
                </>
              )}
            </Show>
            <Show when={current && catalog?.refreshing()}>
              <small role="status">推論の強さを確認中…</small>
            </Show>
            <Show when={catalog?.error()}>
              <span role="alert">
                {current ? '推論の強さ' : '提供元の状態'}を取得できませんでした。
                <button type="button" class={styles.textButton} onClick={() => catalog?.refresh()}>再試行</button>
              </span>
            </Show>
          </div>
          <Show when={efforts().length > 0}>
            <label class={styles.pickerField}>
              <span>強さ</span>
              <select
                aria-label="推論の強さ"
                value={effort()}
                disabled={props.disabled}
                onChange={e => setEffort(e.currentTarget.value)}
              >
                <option value="">モデルの既定値</option>
                <For each={efforts()}>
                  {value => <option value={value}>{value}</option>}
                </For>
              </select>
            </label>
          </Show>
          <button
            type="button"
            class="primary"
            disabled={!valid()}
            onClick={() => {
              const value = picked();
              if (value && valid()) {
                props.choose(value, effort() || null);
                setPicked(null);
                setEffort('');
              }
            }}
          >
            {props.submitLabel}
          </button>
        </footer>
      </Show>
    </dialog>
  );
}
