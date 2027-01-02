import { createMemo, createSignal, onSettled, untrack } from 'solid-js';
import type { ScreenProps } from '../../../platform';
import type { ChatRow } from '../api';

export const panes = [['now', '実行中'], ['line', 'タイムライン'], ['log', 'ログ']] as const;
/** 選べる時間の幅（分）と、時刻の目盛りをいくつに分けるか。 */
export const spans = [[10, '10分', 5], [60, '1時間', 4], [360, '6時間', 6], [1440, '24時間', 4]] as const;
type Pane = typeof panes[number][0];
type Span = typeof spans[number][0];

/** 会話と並べる時に、両方が読める幅。これより狭い時は、会話と入れ替えて出す。 */
const BESIDE = 820;

/** 会話の横に出す「実行中・タイムライン・ログ」の、開閉と選んだ表示。 */
export function createView(props: { screen: ScreenProps }) {
  // サイドバーは会話だけで始める。広い画面とは別に覚える。
  const drawer = untrack(() => !!props.screen.dotsDrawer), key = 'aoitalk:work-overview' + (drawer ? ':drawer' : '');
  const saved = (() => { try { return JSON.parse(localStorage.getItem(key) ?? '{}') as { open?: boolean; pane?: Pane; span?: Span }; } catch { return {}; } })();
  const [wide, setWide] = createSignal(false);
  const [beside, setBeside] = createSignal(saved.open ?? !drawer);
  const [over, setOver] = createSignal(false);
  const [pane, choosePane] = createSignal<Pane>(panes.some(([name]) => name === saved.pane) ? saved.pane! : 'line');
  const [span, chooseSpan] = createSignal<Span>(spans.some(([value]) => value === saved.span) ? saved.span! : 360);
  const [chat, setChat] = createSignal('');
  function keep(change: typeof saved) {
    Object.assign(saved, change);
    try { localStorage.setItem(key, JSON.stringify(saved)); } catch { /* Storage disabled. */ }
  }
  const chats = createMemo(() => {
    const today = props.screen.work?.today(), rows = new Map<string, ChatRow>();
    for (const row of [...today?.running ?? [], ...today?.queued ?? [], ...props.screen.work?.chats() ?? []]) if (!row.unavailable) rows.set(row.id, row);
    return [...rows.values()];
  });
  const running = createMemo(() => chats().filter(row => row.status === 'running').length);
  const open = () => !!props.screen.work && (wide() ? beside() : over());
  return {
    wide, open, pane, span, chat, setChat, chats,
    running,
    setPane(value: Pane) { choosePane(value); keep({ pane: value }); },
    setSpan(value: Span) { chooseSpan(value); keep({ span: value }); },
    toggle() {
      if (!wide()) { setOver(!over()); return; }
      keep({ open: !beside() });
      setBeside(!beside());
      setOver(false);
    },
    /** 会話と入れ替えて出していた時に、選んだ先の画面を見せる。 */
    reveal() { setOver(false); },
    /** 置き場所の幅で、並べるか入れ替えるかを決める。 */
    watch(box: () => HTMLElement) {
      onSettled(() => {
        const measure = () => {
          const room = box().clientWidth >= BESIDE;
          setWide(room);
          if (room) setOver(false);
        };
        measure();
        if (typeof ResizeObserver === 'undefined') return;
        const observer = new ResizeObserver(measure), target = box();
        observer.observe(target);
        return () => observer.disconnect();
      });
    },
  };
}
export type View = ReturnType<typeof createView>;
