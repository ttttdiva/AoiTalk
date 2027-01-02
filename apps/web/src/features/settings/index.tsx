import { Errored, Loading, merge, createEffect, createMemo, For, onSettled, Show } from 'solid-js';
import { History, createHistory } from './settingHistory';
import { Icon } from '../../Icon';
import { autonomous, type ScreenProps } from '../../platform';
import { Saves, type Save } from './autosave';
import { createSources, Sources } from './source';
import {
  findPageForSection,
  findParentPageForSubpage,
  resolveSectionRoute,
  visiblePages,
  visibleSections,
  type Definition,
} from './sections';
import { Section } from './Section';
import { normalize, Toc } from './Toc';
import type { SearchMatch } from './searchIndex';
import css from './page.module.css';

const moved = ['scores', 'priorities', 'selection', 'quality'];
const noopGuard: ScreenProps['registerGuard'] = () => () => {};

function openAncestorDisclosures(target: HTMLElement | null | undefined) {
  let node: HTMLElement | null | undefined = target;
  while (node) {
    if (node instanceof HTMLDetailsElement && !node.open) {
      node.open = true;
    }
    node = node.parentElement;
  }
}

export default function Settings(props: ScreenProps) {
  const assignees = createMemo(() => props.route.id === 'assignees' &&
    visibleSections(props).find(s => s.key === 'assignees'));
  return <Show keyed when={props.user?.id || 'anonymous'}>{_user =>
    <History value={createHistory(() => props.online)}>
    <Show keyed when={assignees()} fallback={<Page {...props} />}>{section => {
      const Component = section.component!;
      return <Errored fallback={(_error, retry) => <p role="alert">{section.title}を開けませんでした。<button type="button" onClick={retry}>再試行</button></p>}>
        <Loading fallback={<p role="status">設定を読み込み中…</p>}><div class={css.assignees}><Component screen={props} /></div></Loading>
      </Errored>;
    }}
    </Show></History>}
  </Show>;
}

function Page(props: ScreenProps) {
  const sources = createSources();
  const saves = new Set<Save>();
  const allVisible = createMemo(() => visibleSections(props));
  const visibleSectionKeys = createMemo(() => new Set(allVisible().map(s => s.key)));
  const pageList = createMemo(() => visiblePages(props));
  const resolved = createMemo(() => resolveSectionRoute(props.route.id, props.route.sub));

  const activeSubpageKey = createMemo(() => {
    const key = resolved().key;
    if (!key) return undefined;
    return allVisible().find(s => s.key === key && s.kind === 'page')?.key;
  });

  const activeSubpage = createMemo(() => {
    const key = activeSubpageKey();
    return key ? allVisible().find(s => s.key === key && s.kind === 'page') : undefined;
  });

  const missing = createMemo(() => {
    const key = resolved().key;
    if (!key) return false;
    if (moved.includes(key) && autonomous(props.capabilities)) return false;
    return !visibleSectionKeys().has(key);
  });

  const activePage = createMemo(() => {
    if (activeSubpageKey() || missing()) return undefined;
    return findPageForSection(pageList(), resolved().key);
  });

  const activePageKey = createMemo(() => activePage()?.key);

  const activeNavKey = createMemo(() => {
    const sub = activeSubpage();
    if (sub) return findParentPageForSubpage(pageList(), sub)?.key ?? '';
    return activePageKey() ?? '';
  });

  let scroller!: HTMLDivElement;
  let body: HTMLDivElement | undefined;
  let pendingJump: { section: string; sub?: string | undefined; setting?: string | undefined; smooth: boolean } | undefined;
  let stop = () => {};

  // 移動時の警告ポップアップ・beforeunload は一切出さない。アンマウント時は未送信を裏でフラッシュする。
  onSettled(() => {
    return () => {
      for (const save of saves) {
        if (save.pending()) void save.flush();
      }
      stop();
      sources.dispose();
    };
  });

  function makeScreen(s: Definition): ScreenProps {
    return merge(props, {
      get route() {
        const info = resolved();
        const isTarget = info.key === s.key;
        const effectiveSub = isTarget
          ? (info.expand && info.expand !== 'characters'
              ? (info.sub ? `${info.expand}:${info.sub}` : info.expand)
              : info.sub)
          : undefined;
        return isTarget
          ? { section: 'settings', id: s.key, ...(effectiveSub ? { sub: effectiveSub } : {}) }
          : { section: 'settings', id: s.key };
      },
      registerGuard: noopGuard,
    });
  }

  function panel(s: Definition, index: number, sole: boolean, headingTitle?: string) {
    const Component = s.component!;
    const screen = makeScreen(s);
    return (
      <Section
        id={s.key}
        title={sole && headingTitle ? headingTitle : s.title}
        icon={s.icon}
        rows={s.skeletonRows}
        priority={index}
        sole={sole}
        plain={!sole && s.title === headingTitle}
      >
        <Component screen={screen} />
      </Section>
    );
  }

  function findSettingTarget(section: HTMLElement, term: string): HTMLElement | undefined {
    const norm = normalize(term);
    if (!norm) return undefined;
    const candidates = Array.from(
      section.querySelectorAll<HTMLElement>('[data-setting], summary, label, h4, [aria-label]'),
    );
    const exact = candidates.find(el => {
      const ds = el.dataset.setting;
      return ds ? normalize(ds) === norm : false;
    });
    if (exact) return exact;
    return candidates.find(el =>
      normalize(el.dataset.setting || el.getAttribute('aria-label') || el.textContent || '').includes(norm),
    );
  }

  function locate(key: string, sub?: string, expand?: string, settingTerm = '', smooth = false) {
    stop();
    if (!scroller) return;

    let hit: HTMLElement | undefined;
    let focusedHeading = false;
    const controller = new AbortController();

    function align(animate = false): boolean {
      const section = document.getElementById('settings-' + key);
      if (!section) return false;

      if (!focusedHeading) {
        focusedHeading = true;
        section.querySelector<HTMLElement>('h2, h3')?.focus({ preventScroll: true });
      }

      if (expand) {
        const disclosure = Array.from(section.querySelectorAll<HTMLDetailsElement>('details[data-sub]'))
          .find(el => el.dataset.sub === expand);
        if (disclosure) {
          disclosure.open = true;
          openAncestorDisclosures(disclosure);
        }
      }

      const row = sub
        ? Array.from(section.querySelectorAll<HTMLElement>('[data-sub]')).find(el => el.dataset.sub === sub)
        : undefined;
      if (row) openAncestorDisclosures(row);

      if (settingTerm && !hit) {
        hit = findSettingTarget(section, settingTerm);
        if (hit) {
          openAncestorDisclosures(hit);
          const target = hit;
          target.dataset.hit = 'true';
          window.setTimeout(() => { delete target.dataset.hit; }, 1800);
        }
      }

      const target = hit || row || section;
      const top = scroller.scrollTop + target.getBoundingClientRect().top - scroller.getBoundingClientRect().top - 16;
      if (animate && scroller.scrollTo && !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
        scroller.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
      } else {
        scroller.scrollTop = Math.max(0, top);
      }

      const waitingForSub = Boolean(sub && !row);
      const waitingForHit = Boolean(settingTerm && !hit);
      return !waitingForSub && !waitingForHit;
    }

    const mutationObserver = typeof MutationObserver === 'undefined'
      ? null
      : new MutationObserver(() => {
          const settled = align(false);
          if (settled && (sub || settingTerm)) {
            mutationObserver?.disconnect();
          }
        });
    const resizeObserver = typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(() => {
          align(false);
        });

    const observeTarget = body ?? scroller;
    mutationObserver?.observe(observeTarget, { childList: true, subtree: true });
    resizeObserver?.observe(observeTarget);

    const frame = requestAnimationFrame(() => {
      align(smooth);
    });
    const timeout = window.setTimeout(() => stop(), 8000);
    stop = () => {
      cancelAnimationFrame(frame);
      window.clearTimeout(timeout);
      mutationObserver?.disconnect();
      resizeObserver?.disconnect();
      controller.abort();
    };
    for (const event of ['wheel', 'touchstart', 'pointerdown', 'keydown']) {
      scroller.addEventListener(event, stop, { signal: controller.signal });
    }
  }

  function goPage(pageKey: string) {
    pendingJump = undefined;
    stop();
    if (!activeSubpageKey() && activePageKey() === pageKey && !props.route.sub) {
      if (scroller) scroller.scrollTop = 0;
      return;
    }
    props.navigate('settings', pageKey);
  }

  function goSearch(entry: SearchMatch) {
    const target = allVisible().find(s => s.key === entry.section);
    if (!target) return;
    if (target.kind === 'link') {
      props.navigate(target.key, 'run');
      return;
    }
    if (target.kind === 'page') {
      pendingJump = undefined;
      stop();
      props.navigate('settings', target.key, entry.sub);
      return;
    }
    const settingTerm = entry.setting ?? entry.label;
    const samePage = !activeSubpageKey() && activePage()?.sections.some(s => s.key === entry.section);
    if (samePage && resolved().key === entry.section && (props.route.sub ?? undefined) === entry.sub) {
      locate(entry.section, entry.sub, undefined, settingTerm, true);
      return;
    }
    pendingJump = { section: entry.section, sub: entry.sub, setting: settingTerm, smooth: true };
    props.navigate('settings', entry.section, entry.sub);
  }

  createEffect(
    () => ({
      route: props.route,
      visible: allVisible(),
      page: activePage(),
      subpageKey: activeSubpageKey(),
      isMissing: missing(),
    }),
    ({ route, visible, page, subpageKey, isMissing }) => {
      if (moved.includes(route.id ?? '') && autonomous(props.capabilities)) {
        props.navigate('settings', 'assignees', 'selection');
        return;
      }
      const info = resolveSectionRoute(route.id, route.sub);
      if (visible.some(s => s.kind === 'link' && s.key === info.key)) {
        props.navigate(info.key!, 'run', info.sub);
        return;
      }

      const jump = pendingJump;
      pendingJump = undefined;

      if (subpageKey || isMissing) {
        stop();
        if (scroller) scroller.scrollTop = 0;
        return;
      }

      if (jump && jump.section === info.key) {
        locate(jump.section, jump.sub ?? info.sub, info.expand, jump.setting ?? '', jump.smooth);
        return;
      }

      const sectionIndex = page && info.key ? page.sections.findIndex(s => s.key === info.key) : -1;
      if (info.key && (sectionIndex > 0 || info.sub || info.expand)) {
        locate(info.key, info.sub, info.expand, '', false);
      } else {
        stop();
        if (scroller) scroller.scrollTop = 0;
      }
    },
  );

  return (
    <Sources value={sources}>
      <Saves value={saves}>
        <main class={css.page}>
          <div class={css.layout}>
            <Toc
              mobile
              pages={pageList()}
              visibleSectionKeys={visibleSectionKeys()}
              current={activeNavKey()}
              goPage={goPage}
              goSearch={goSearch}
            />
            <Toc
              pages={pageList()}
              visibleSectionKeys={visibleSectionKeys()}
              current={activeNavKey()}
              goPage={goPage}
              goSearch={goSearch}
            />
            <div class={css.main} ref={scroller}>
            <Show
              keyed
              when={activeSubpageKey()}
              fallback={(
                <div class={css.body} ref={body}>
                  <Show when={missing()}>
                    <p role="alert" class={css.missingAlert}>該当する設定が見つかりません。</p>
                  </Show>
                  <Show keyed when={activePageKey()}>
                    {pageKey => {
                      const page = () => pageList().find(p => p.key === pageKey);
                      return (
                        <Show keyed when={page()}>
                          {currentPage => {
                            const sole = currentPage.sections.length === 1;
                            return (
                              <div class={css.pageView} data-motion="reveal">
                                <Show when={!sole}>
                                  <div class={css.pageIntro}>
                                    <header class={css.pageHead}>
                                      <h2 class={css.pageTitle}>
                                        <Icon name={currentPage.icon} />
                                        <span>{currentPage.title}</span>
                                      </h2>
                                    </header>
                                  </div>
                                </Show>
                                <Show
                                  when={sole}
                                  fallback={(
                                    <div class={css.pageSections}>
                                      <For each={currentPage.sections}>
                                        {section => panel(section, 0, false, currentPage.title)}
                                      </For>
                                    </div>
                                  )}
                                >
                                  <For each={currentPage.sections}>
                                    {section => panel(section, 0, true, currentPage.title)}
                                  </For>
                                </Show>
                              </div>
                            );
                          }}
                        </Show>
                      );
                    }}
                  </Show>
                </div>
              )}
            >
              {subKey => {
                const subDef = () => allVisible().find(s => s.key === subKey && s.kind === 'page');
                return (
                  <Show keyed when={subDef()}>
                    {pageDef => {
                      const Component = pageDef.component!;
                      const parent = () => findParentPageForSubpage(pageList(), pageDef);
                      return (
                        <div class={css.subpageWrap} data-motion="reveal">
                          <div class={css.subpageBack}>
                            <button
                              type="button"
                              class={css.backBtn}
                              onClick={() => props.navigate('settings', parent()?.key)}
                            >
                              <Icon name="back" />
                              <span>{parent() ? `${parent()!.title}に戻る` : '設定に戻る'}</span>
                            </button>
                          </div>
                          <Section
                            id={pageDef.key}
                            title={pageDef.title}
                            icon={pageDef.icon}
                            rows={pageDef.skeletonRows}
                            priority={-1}
                            sole
                          >
                            <Component screen={makeScreen(pageDef)} />
                          </Section>
                        </div>
                      );
                    }}
                  </Show>
                );
              }}
            </Show>
          </div>
          </div>
        </main>
      </Saves>
    </Sources>
  );
}
