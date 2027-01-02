import { createContext, untrack, createEffect, createMemo, createSignal, Errored, For, Loading, Show, useContext } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { Icon } from '../../Icon';
import { ApiError } from '../../platform';
import { SectionSaves, type Save } from './autosave';
import { Priority, Sources, useSources } from './source';
import css from './page.module.css';

type Children = { children: JSX.Element };
export type IconName = Parameters<typeof Icon>[0]['name'];

type SectionInfo = {
  title: string;
  reload: () => void;
};
const SectionMeta = createContext<SectionInfo | null>(null);

export function SkeletonRows(props: { rows?: number }) {
  const count = () => Math.max(1, Math.min(8, props.rows ?? 3));
  return (
    <div class={css.skeletonList} aria-busy="true" aria-label="読み込み中">
      <For each={Array.from({ length: count() }, (_, i) => i)}>{() => (
        <div class={css.skeletonRow}>
          <div class={css.skeletonBar} data-motion="pulse" />
          <div class={css.skeletonBarWide} data-motion="pulse" />
          <span class={css.st} aria-hidden="true" />
        </div>
      )}</For>
    </div>
  );
}

export function Source<T>(props: {
  path: string;
  label?: string | undefined;
  reload?: number | undefined;
  rows?: number | undefined;
  serviceMessage?: ((reason: ApiError) => string | undefined) | undefined;
  retryLabel?: string | undefined;
  children: (data: T, refresh: () => void, patch: (next: T) => void) => JSX.Element;
}) {
  const sources = useSources();
  const priority = useContext(Priority);
  const section = useContext(SectionMeta);
  const source = createMemo(() => sources.get<T>(props.path, priority));
  let revision = untrack(() => props.reload);
  createEffect(() => props.reload, next => {
    if (revision !== next) source().refresh();
    revision = next;
  });
  const targetName = () => props.label || section?.title || '';
  function error() {
    const reason = source().failure();
    const custom = reason instanceof ApiError ? props.serviceMessage?.(reason) : undefined;
    if (custom) return custom;
    const raw = source().error();
    if (!raw) return '';
    const name = targetName();
    return name && !raw.includes(name) ? `${name}を取得できませんでした。${raw}` : raw;
  }
  const retryText = () => props.retryLabel ?? (targetName() ? `${targetName()}を再試行` : '再試行');
  return (
    <>
      <Show when={error()}>
        <p role="alert" class={css.sourceError}>
          <span>{error()}</span>
          <button type="button" class="outline" onClick={() => source().refresh()}>{retryText()}</button>
        </p>
      </Show>
      <Show
        keyed
        when={source().data()}
        fallback={<Show when={source().refreshing()}><SkeletonRows rows={props.rows ?? 2} /></Show>}
      >
        {data => props.children(data, untrack(() => source().refresh), untrack(() => source().patch))}
      </Show>
    </>
  );
}

export function Chunks<T>(props: { items: readonly T[]; children: (item: T) => JSX.Element; height?: number }) {
  const [count, setCount] = createSignal(1);
  createEffect(() => props.items.length, length => {
    let cancelled = false;
    function step() {
      if (cancelled || count() * 30 >= length) return;
      setCount(n => n + 1);
      schedule();
    }
    function schedule() {
      if (window.requestIdleCallback) window.requestIdleCallback(step, { timeout: 150 });
      else window.setTimeout(step, 0);
    }
    schedule();
    return () => { cancelled = true; };
  });
  return (
    <For each={Array.from({ length: Math.min(count(), Math.ceil(props.items.length / 30)) }, (_, i) => i)}>
      {i => (
        <div class={css.chunk} style={{ '--estimate': Math.min(30, props.items.length - i * 30) * (props.height ?? 36) + 'px' }}>
          <For each={props.items.slice(i * 30, i * 30 + 30)}>{item => props.children(item)}</For>
        </div>
      )}
    </For>
  );
}

export function MoreMenu(props: Children & { label?: string }) {
  const [open, setOpen] = createSignal(false);
  let button!: HTMLButtonElement;
  return (
    <div
      class={[css.menu, css.more]}
      onFocusOut={e => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOpen(false); }}
      onKeyDown={e => { if (e.key === 'Escape' && open()) { e.preventDefault(); e.stopPropagation(); setOpen(false); button.focus(); } }}
    >
      <button
        type="button"
        ref={button}
        aria-haspopup="menu"
        aria-expanded={open() ? 'true' : 'false'}
        aria-label={props.label ?? 'その他の操作'}
        onClick={() => setOpen(!open())}
      >
        <Icon name="more" />
      </button>
      <Show when={open()}>
        <div role="menu" data-layer="menu" onClick={() => setOpen(false)}>
          {props.children}
        </div>
      </Show>
    </div>
  );
}

export function SaveState(props: { save?: Save | undefined }) {
  const state = () => props.save?.state() ?? '';
  const tone = () => {
    if (state() === '!') return 'error';
    if (state() === '再試行中') return 'warn';
    if (state() === '✓') return 'ok';
    return undefined;
  };
  const label = () => {
    if (state() === '!') return '保存失敗';
    if (state() === '✓') return '保存済み';
    return state();
  };
  return (
    <span class={css.save} data-tone={tone()} role="status" title={props.save?.error()}>
      <Show keyed when={label()}>
        {text => <span data-motion="reveal">{text}</span>}
      </Show>
    </span>
  );
}

export function StatusBadge(props: Children & { tone?: 'ok' | 'warn' | 'error' | 'neutral' | undefined }) {
  return <span class={css.statusBadge} data-tone={props.tone ?? 'neutral'}>{props.children}</span>;
}

export function Switch(props: { checked: boolean; disabled?: boolean; label: string; onChange: (checked: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      class={css.sw}
      aria-label={props.label}
      aria-checked={props.checked ? 'true' : 'false'}
      disabled={props.disabled}
      onClick={() => props.onChange(!props.checked)}
    />
  );
}

export function Empty(props: {
  title: string;
  action?: JSX.Element | undefined;
}) {
  return (
    <div class={css.empty}>
      <p class={css.emptyTitle}>{props.title}</p>
      <Show when={props.action}><div class={css.emptyAction}>{props.action}</div></Show>
    </div>
  );
}

export function ServiceState(props: {
  name: string;
  status: string;
  error?: string | undefined;
  tone?: 'ok' | 'warn' | 'error' | 'neutral' | undefined;
  actionLabel?: string | undefined;
  onAction?: (() => void) | undefined;
  actionDisabled?: boolean | undefined;
  setting?: string | undefined;
}) {
  return (
    <Row label={props.name} error={props.error} setting={props.setting ?? props.name}>
      <StatusBadge tone={props.tone}>{props.status}</StatusBadge>
      <Show when={props.onAction}>
        <button
          type="button"
          class="outline"
          disabled={props.actionDisabled}
          onClick={() => props.onAction?.()}
        >
          {props.actionLabel ?? `${props.name}を再確認`}
        </button>
      </Show>
    </Row>
  );
}

export function Disclosure(props: Children & {
  title: string;
  summary?: string | undefined;
  badge?: string | undefined;
  defaultOpen?: boolean | undefined;
  open?: boolean | undefined;
  onToggle?: ((open: boolean) => void) | undefined;
  setting?: string | undefined;
  sub?: string | undefined;
  headingLevel?: number | undefined;
}) {
  return (
    <details
      class={css.disclosure}
      open={props.open ?? props.defaultOpen}
      data-setting={props.setting ?? props.title}
      data-sub={props.sub}
      onToggle={e => props.onToggle?.(e.currentTarget.open)}
    >
      <summary>
        <span class={css.disclosureTitle}>
          <span role={props.headingLevel ? 'heading' : undefined} aria-level={props.headingLevel}>{props.title}</span>
          <Show when={props.badge}><span class={css.tag}>{props.badge}</span></Show>
        </span>
        <span class={css.disclosureSummary}>{props.summary ?? ''}</span>
        <span class={css.disclosureChevron} aria-hidden="true"><Icon name="chevron" /></span>
      </summary>
      <div class={css.disclosureBody}>{props.children}</div>
    </details>
  );
}

export function Section(props: Children & {
  id: string;
  title: string;
  icon?: IconName | undefined;
  rows: number;
  priority: number;
  sole?: boolean | undefined;
  /** ページの見出しと同じ題名の時は、画面には重ねて出さない（読み上げ用の名前は残す）。 */
  plain?: boolean | undefined;
}) {
  const sources = useSources();
  const [saves, setSaves] = createSignal<Save[]>([]);
  function register(save: Save) {
    setSaves(list => [...list, save]);
    return () => setSaves(list => list.filter(s => s !== save));
  }
  const current = createMemo(
    () => saves().find(s => s.error()) ?? saves().find(s => s.state() === '保存中' || s.state() === '再試行中') ?? saves().find(s => s.state()),
  );
  const [generation, reset] = createSignal(1);
  const reload = () => reset(n => n + 1);

  const actions = () => (
    <div class={css.acts}>
      <SaveState save={current()} />
      <Show when={current()?.error()}>
        <button type="button" onClick={() => current()?.retry()}>保存を再試行</button>
      </Show>
    </div>
  );

  const body = () => (
    <SectionMeta value={{ get title() { return props.title; }, reload }}>
      <Priority value={props.priority}>
        <SectionSaves value={register}>
          <Show keyed when={generation()}>
            {gen => (
              <Sources value={gen === 1 ? sources : sources.fork()}>
                <Errored fallback={(_, retry) => (
                  <p role="alert" class={css.sourceError}>
                    <span>{props.title}を表示できませんでした。</span>
                    <button type="button" class="outline" onClick={retry}>{props.title}の取得を再試行</button>
                  </p>
                )}>
                  <Loading fallback={<SkeletonRows rows={Math.min(4, Math.max(2, props.rows))} />}>
                    <div class={css.sourceBody} data-motion="reveal">{props.children}</div>
                  </Loading>
                </Errored>
              </Sources>
            )}
          </Show>
        </SectionSaves>
      </Priority>
    </SectionMeta>
  );

  return (
    <Show
      when={props.sole}
      fallback={(
        <section id={'settings-' + props.id} class={[css.sec, props.plain && css.plain]} aria-labelledby={'heading-' + props.id}>
          <header>
            <h3 id={'heading-' + props.id} tabindex={-1}>
              <Show when={!props.plain && props.icon}>{name => <Icon name={name()} />}</Show>
              <span>{props.title}</span>
            </h3>
            <Show when={!props.plain || current()}>{actions()}</Show>
          </header>
          {body()}
        </section>
      )}
    >
      <section id={'settings-' + props.id} class={css.secSolo} aria-labelledby={'heading-' + props.id}>
        <header class={css.soleHead}>
          <h2 id={'heading-' + props.id} tabindex={-1} class={css.pageTitle}>
            <Show when={props.icon}>{name => <Icon name={name()} />}</Show>
            <span>{props.title}</span>
          </h2>
          {actions()}
        </header>
        <div class={css.secCard}>{body()}</div>
      </section>
    </Show>
  );
}

export function Row(props: Children & {
  label: string;
  error?: string | undefined;
  wide?: boolean | undefined;
  top?: boolean | undefined;
  save?: Save | undefined;
  setting?: string | undefined;
  onReload?: (() => void) | undefined;
}) {
  const section = useContext(SectionMeta);
  const errorText = () => props.error || props.save?.error() || '';
  const conflict = () => props.save?.conflict?.() ?? false;
  const state = () => props.save?.state() ?? '';
  const indicator = () => {
    if (errorText()) return '!';
    if (state() === '保存中' || state() === '再試行中') return '…';
    if (state() === '✓') return '✓';
    return '';
  };
  const reloadHandler = () => props.onReload ?? section?.reload;
  return (
    <div class={[css.row, props.wide && css.wide, props.top && css.top]} data-setting={props.setting ?? props.label}>
      <div class={css.rowLabel}>
        <span>{props.label}</span>
        <Show when={errorText()}>
          <small role={props.error ? 'alert' : undefined} data-motion="enter">
            {errorText()}
            <Show when={conflict() && reloadHandler()}>
              {' '}
              <button
                type="button"
                class={css.inlineReload}
                onClick={() => reloadHandler()?.()}
              >
                最新を読み込む
              </button>
            </Show>
          </small>
        </Show>
      </div>
      <div class={css.inl}>{props.children}</div>
      <span
        class={css.st}
        data-state={errorText() ? 'error' : state() === '保存中' || state() === '再試行中' ? 'busy' : state() === '✓' ? 'ok' : undefined}
        title={errorText()}
        aria-live={errorText() || state() === '✓' ? 'polite' : undefined}
      >
        <Show keyed when={indicator()}>
          {mark => <span data-motion="reveal">{mark}</span>}
        </Show>
      </span>
    </div>
  );
}

export function Table(props: Children & { columns: string; headings: string[]; xl?: boolean }) {
  return (
    <div class={[css.tbl, props.xl && css.xl]} style={{ '--c': props.columns }}>
      <div class={css.th}><For each={props.headings}>{text => <span>{text}</span>}</For></div>
      {props.children}
    </div>
  );
}
