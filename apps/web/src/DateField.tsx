import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { parseFlexibleTaskDate } from '../../../shared/task-date-parser';
import { Icon } from './Icon';
import { trackDropdown } from './shell/layers';
import { japaneseHoliday } from './features/tasks/japaneseHolidays';
import {
  addDays, localDay, localTime, monthStart, pad, scheduleDisplay, shiftMonth, today, weekday,
} from './features/tasks/model';
import css from './features/tasks/TaskDates.module.css';

export function datePresets(now: string) {
  function next(day: number) {
    const offset = (day - new Date(now + 'T12:00').getDay() + 7) % 7;
    return addDays(now, offset <= 1 ? offset + 7 : offset);
  }
  const items = [
    ['今日', now], ['明日', addDays(now, 1)], ['金曜日', next(5)], ['月曜日', next(1)],
    ['翌週の月曜', addDays(next(1), 7)], ['2週間後', addDays(now, 14)], ['4週間後', addDays(now, 28)],
  ] as const;
  return items.filter(([, day], i) => items.findIndex(item => item[1] === day) === i);
}

export function readDateText(raw: string, base: string | null) {
  const text = raw.normalize('NFKC').trim().replace(/^今日/, 'today ').replace(/^明日/, 'tomorrow ');
  if (!text) return null;
  const parsed = parseFlexibleTaskDate(text);
  if (!parsed) return undefined;
  if (/^\d{1,2}:\d\d$/.test(text) && base) return base.slice(0, 10) + parsed.value.slice(10);
  return parsed.dateOnly ? parsed.value.slice(0, 10) : parsed.value;
}

function readDateTimeText(raw: string, base: string | null, includeSeconds: boolean): string | null | undefined {
  const text = raw.normalize('NFKC').trim();
  if (!text) return null;
  const isoSec = /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})[T\s](\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(text);
  if (isoSec) {
    const year = Number(isoSec[1]);
    const month = Number(isoSec[2]);
    const day = Number(isoSec[3]);
    const hour = Number(isoSec[4]);
    const minute = Number(isoSec[5]);
    const second = isoSec[6] !== undefined ? Number(isoSec[6]) : 0;
    const probe = new Date(year, month - 1, day);
    if (
      probe.getFullYear() !== year || probe.getMonth() !== month - 1 || probe.getDate() !== day ||
      hour > 23 || minute > 59 || second > 59
    ) return undefined;
    const baseStr = `${pad(year)}-${pad(month)}-${pad(day)}T${pad(hour)}:${pad(minute)}`;
    return includeSeconds || isoSec[6] !== undefined ? `${baseStr}:${pad(second)}` : baseStr;
  }
  const timeOnly = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(text);
  if (timeOnly) {
    const hour = Number(timeOnly[1]);
    const minute = Number(timeOnly[2]);
    const second = timeOnly[3] !== undefined ? Number(timeOnly[3]) : 0;
    if (hour > 23 || minute > 59 || second > 59) return undefined;
    const day = base && /^\d{4}-\d{2}-\d{2}/.test(base) ? base.slice(0, 10) : today();
    const baseStr = `${day}T${pad(hour)}:${pad(minute)}`;
    return includeSeconds || timeOnly[3] !== undefined ? `${baseStr}:${pad(second)}` : baseStr;
  }
  const parsed = readDateText(text, base);
  if (parsed === undefined || parsed === null) return parsed;
  if (parsed.length === 10) {
    const existingTime = base && base.length > 10 ? base.slice(11) : (includeSeconds ? '00:00:00' : '00:00');
    const normalizedTime = includeSeconds
      ? (existingTime.length >= 8 ? existingTime.slice(0, 8) : existingTime.slice(0, 5) + ':00')
      : existingTime.slice(0, 5);
    return `${parsed}T${normalizedTime}`;
  }
  const normalized = parsed.slice(0, 16);
  if (includeSeconds) {
    const sec = base && base.length >= 19 ? base.slice(17, 19) : '00';
    return `${normalized}:${sec}`;
  }
  return normalized;
}

function formatDateTimeDisplay(value: string, includeSeconds: boolean) {
  if (!value) return '';
  if (value.length === 10) return scheduleDisplay(value, true);
  const datePart = value.slice(0, 10).replaceAll('-', '/');
  const timePart = includeSeconds && value.length >= 19 ? value.slice(11, 19) : value.slice(11, 16);
  return timePart ? `${datePart} ${timePart}` : datePart;
}

export const dateKeywords = [
  'Today', 'Tomorrow', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday',
  'Next week', 'Next month', 'Next Monday', 'Next Tuesday', 'Next Wednesday', 'Next Thursday', 'Next Friday',
  'Next Saturday', 'Next Sunday', '今日', '明日',
];

export function dateChoices(input: string, field: 'start_at' | 'end_at', start: string | null | undefined) {
  const word = input.normalize('NFKC').trim().toLowerCase().replace(/\s+/g, ' ');
  if (!word) return [];
  const keywords = dateKeywords.filter(keyword => keyword.toLowerCase().startsWith(word));
  if (keywords.length) return keywords.slice(0, 8).map(keyword => {
    if (field !== 'end_at' || !start || start.length <= 10 || readDateText(keyword, null) !== start.slice(0, 10)) return keyword;
    const end = new Date(start);
    end.setHours(end.getHours() + 1);
    return (localDay(end) === start.slice(0, 10) ? keyword : localDay(end).replaceAll('-', '/')) + ' ' + localTime(end);
  });
  const timed = /^(?:(.+) )?(\d{1,2})(?::(\d{0,2}))?$/.exec(word);
  if (!timed || Number(timed[2]) > 23) return [];
  const named = timed[1] && dateKeywords.find(keyword => keyword.toLowerCase() === timed[1]);
  if (timed[1] && !named) return [];
  const hour = Number(timed[2]);
  const times = timed[3] === undefined ? [pad(hour) + ':00', pad(hour) + ':30'] :
    ['00', '15', '30', '45'].filter(min => min.startsWith(timed[3]!)).map(min => pad(hour) + ':' + min);
  if (!timed[1] && word.length === 1) for (let n = hour * 10; n <= Math.min(hour * 10 + 9, 23); n++) times.push(pad(n) + ':00');
  const date = field === 'end_at' && start ? start.slice(0, 10) : today();
  const prefix = named || (date === today() ? 'Today' : date === addDays(today(), 1) ? 'Tomorrow' : date.replaceAll('-', '/'));
  const typed = word.slice(word.lastIndexOf(' ') + 1);
  return [...new Set(times)].filter(t => t !== typed).slice(0, 6).map(t => prefix + ' ' + t);
}

export function calendarGridEnd(cursor: string) {
  const month = monthStart(cursor);
  const first = addDays(month, -new Date(month + 'T12:00').getDay());
  const last = addDays(shiftMonth(month, 1), -1);
  return addDays(first, last > addDays(first, 34) ? 41 : 34);
}

export function MonthCalendar(props: {
  cursor: string;
  setCursor: (day: string) => void;
  selected: string | undefined;
  dueSelected?: string | undefined;
  disabled?: boolean | undefined;
  range?: { start?: string | null | undefined; end?: string | null | undefined } | undefined;
  marks?: Map<string, 'next' | 'later'> | undefined;
  onChoose: (day: string) => void;
}) {
  let root!: HTMLDivElement;
  const month = createMemo(() => monthStart(props.cursor));
  const days = createMemo(() => {
    const first = addDays(month(), -new Date(month() + 'T12:00').getDay());
    const last = addDays(shiftMonth(month(), 1), -1);
    return Array.from({ length: last > addDays(first, 34) ? 42 : 35 }, (_, i) => addDays(first, i));
  });
  function step(event: KeyboardEvent, day: string) {
    const moves: Record<string, number> = { ArrowRight: 1, ArrowLeft: -1, ArrowUp: -7, ArrowDown: 7 };
    const move = moves[event.key];
    if (!move) return;
    event.preventDefault();
    const next = addDays(day, move);
    props.setCursor(next);
    onSettled(() => root.querySelector<HTMLButtonElement>('[data-day="' + next + '"]')?.focus());
  }
  return <div ref={root} class={css.calendar}>
    <div class={css.month}>
      <button type="button" aria-label="前月" onClick={() => props.setCursor(shiftMonth(props.cursor, -1))}>‹</button>
      <strong aria-live="polite">{month().slice(0, 4)}年{Number(month().slice(5, 7))}月</strong>
      <button type="button" aria-label="翌月" onClick={() => props.setCursor(shiftMonth(props.cursor, 1))}>›</button>
    </div>
    <div class={css.grid}>
      <For each={Array.from('日月火水木金土')}>{day => <span>{day}</span>}</For>
      <For each={days()}>{day => {
        const holiday = japaneseHoliday(day);
        const inRange = () => {
          const start = props.range?.start?.slice(0, 10);
          const end = props.range?.end?.slice(0, 10);
          return start && end && day >= start && day <= end ? 'yes' : undefined;
        };
        const mark = () => props.marks?.get(day);
        const markLabel = () => mark() === 'next' ? ' 次回作成日' : mark() === 'later' ? ' 以降の予定' : '';
        return <button type="button" aria-label={day + ' ' + weekday(day) + '曜日' + (holiday ? ' ' + holiday : '') + markLabel()} aria-current={day === today() ? 'date' : undefined}
          data-day={day} data-holiday={holiday ? 'yes' : undefined} title={holiday}
          data-other={day.slice(0, 7) !== month().slice(0, 7) ? 'yes' : undefined}
          data-mark={mark()}
          data-due={props.dueSelected === day && props.selected !== day ? 'yes' : undefined}
          aria-pressed={props.selected === day ? 'true' : 'false'} disabled={props.disabled}
          data-range={inRange()}
          tabindex={props.cursor === day ? 0 : -1} onKeyDown={e => step(e, day)} onClick={() => props.onChoose(day)}>
          {Number(day.slice(-2))}</button>;
      }}</For>
    </div>
  </div>;
}

function SingleDatePopover(props: {
  anchor: HTMLElement;
  aria: string;
  selected: string;
  cursor: string;
  setCursor: (day: string) => void;
  error: string;
  disabled: boolean;
  withTime: boolean;
  pick: (day: string) => void;
  apply: () => void;
  cancel: () => void;
  commitOutside: () => void;
  focusInput: () => void;
  handleKey: (event: KeyboardEvent) => void;
}) {
  let panel!: HTMLDivElement;
  const choices = datePresets(today());
  onSettled(() => {
    const controller = new AbortController();
    const { signal } = controller;
    queueMicrotask(() => {
      if (signal.aborted || !panel.isConnected) return;
      if (typeof panel.showPopover === 'function') {
        panel.popover = 'manual';
        panel.showPopover();
      }
      trackDropdown(panel, props.anchor, 'bottom', signal);
      if (!panel.contains(document.activeElement)) props.focusInput();
    });
    function outside(e: Event) {
      if (!(e.target instanceof Node) || panel.contains(e.target) || props.anchor.contains(e.target)) return;
      props.commitOutside();
    }
    document.addEventListener('pointerdown', outside, { signal, capture: true });
    document.addEventListener('focusin', outside, { signal, capture: true });
    return () => controller.abort();
  });
  return <div ref={panel} class={css.panel} tabindex={-1} role="group" aria-label={props.aria + 'を選択'} onKeyDown={e => props.handleKey(e)}
    onInput={e => e.stopPropagation()} onChange={e => e.stopPropagation()}>
    <div class={css.body}>
      <div class={css.presets}>
        <For each={choices}>{([name, day]) =>
          <button type="button" disabled={props.disabled} onClick={() => props.pick(day)}>{name}<small>{day.replaceAll('-', '/')}</small></button>}
        </For>
      </div>
      <MonthCalendar cursor={props.cursor} setCursor={props.setCursor} selected={props.selected}
        disabled={props.disabled} onChoose={props.pick} />
    </div>
    <Show when={props.error}><p role="alert">{props.error}</p></Show>
    <Show when={props.withTime}>
      <div class={css.foot}>
        <span>例　明日 14:00</span>
        <button type="button" onClick={() => props.cancel()}>取消</button>
        <button type="button" class="primary" disabled={props.disabled} onClick={() => props.apply()}>適用</button>
      </div>
    </Show>
  </div>;
}

export interface SingleDateFieldProps {
  label: string;
  ariaLabel?: string | undefined;
  value?: string | undefined;
  defaultValue?: string | undefined;
  name?: string | undefined;
  required?: boolean | undefined;
  readOnly?: boolean | undefined;
  disabled?: boolean | undefined;
  clearable?: boolean | undefined;
  min?: string | undefined;
  withTime?: boolean | undefined;
  includeSeconds?: boolean | undefined;
  class?: string | undefined;
  onChange?: ((value: string) => void) | undefined;
}

export function SingleDateField(props: SingleDateFieldProps) {
  const isControlled = () => props.value !== undefined;
  const [inner, setInner] = createSignal(untrack(() => props.defaultValue ?? ''));
  const current = () => isControlled() ? (props.value ?? '') : inner();
  const [open, setOpen] = createSignal(false);
  const [text, setText] = createSignal('');
  const [error, setError] = createSignal('');
  const [cursor, setCursor] = createSignal(today());
  let cell!: HTMLSpanElement;
  let input: HTMLInputElement | undefined;
  let proxy: HTMLInputElement | undefined;

  const aria = () => props.ariaLabel || props.label;
  const withTime = () => !!props.withTime;
  const includeSeconds = () => !!props.includeSeconds;
  const canClear = () => props.clearable ?? (!props.required && !props.readOnly);
  const displayValue = () => {
    const val = current();
    if (!val) return '';
    return withTime() ? formatDateTimeDisplay(val, includeSeconds()) : scheduleDisplay(val, true);
  };
  const parsedDraft = () => withTime()
    ? readDateTimeText(text(), current() || null, includeSeconds())
    : readDateText(text(), current() || null);
  const selected = () => {
    const parsed = parsedDraft();
    return parsed ? parsed.slice(0, 10) : '';
  };

  createEffect(() => ({ val: current(), min: props.min }), ({ val, min }) => {
    if (!proxy) return;
    if (min && val && val.slice(0, 10) < min.slice(0, 10)) {
      proxy.setCustomValidity(min.slice(0, 10).replaceAll('-', '/') + '以降の日付を指定してください。');
    } else {
      proxy.setCustomValidity('');
    }
  });

  onSettled(() => {
    const form = proxy?.form;
    if (!form) return;
    const onReset = () => {
      if (!isControlled()) setInner(props.defaultValue ?? '');
      setOpen(false);
      setError('');
    };
    form.addEventListener('reset', onReset);
    return () => form.removeEventListener('reset', onReset);
  });

  function emit(next: string) {
    const prev = current();
    if (!isControlled()) setInner(next);
    if (next !== prev) {
      props.onChange?.(next);
      onSettled(() => {
        proxy?.dispatchEvent(new Event('input', { bubbles: true }));
        proxy?.dispatchEvent(new Event('change', { bubbles: true }));
      });
    }
  }
  function restoreFocus() {
    onSettled(() => cell?.querySelector<HTMLButtonElement>('button')?.focus({ preventScroll: true }));
  }
  function focusInput() {
    input?.focus({ preventScroll: true });
    input?.select();
  }
  function openPicker() {
    if (props.disabled || props.readOnly) return;
    setText(displayValue());
    setError('');
    const baseDay = current().slice(0, 10);
    setCursor(/^\d{4}-\d{2}-\d{2}$/.test(baseDay) ? baseDay : today());
    setOpen(true);
  }
  function close(restore = true) {
    setOpen(false);
    setError('');
    if (restore) restoreFocus();
  }
  function pick(day: string) {
    if (withTime()) {
      const existing = parsedDraft();
      const timePart = existing && existing.length > 10
        ? existing.slice(11)
        : (current().length > 10 ? current().slice(11) : (includeSeconds() ? '00:00:00' : '00:00'));
      const displayTime = includeSeconds()
        ? (timePart.length >= 8 ? timePart.slice(0, 8) : timePart.slice(0, 5) + ':00')
        : timePart.slice(0, 5);
      setText(day.replaceAll('-', '/') + ' ' + displayTime);
      setCursor(day);
      setError('');
      focusInput();
      return;
    }
    if (props.min && day < props.min.slice(0, 10)) {
      setError(props.min.slice(0, 10).replaceAll('-', '/') + '以降の日付を指定してください。');
      return;
    }
    setError('');
    setOpen(false);
    emit(day);
    restoreFocus();
  }
  function commitText(restore: boolean) {
    const next = parsedDraft();
    if (next === undefined) {
      if (restore) {
        setError(withTime() ? '日付または時刻を確認してください。' : '日付を確認してください。');
        input?.focus({ preventScroll: true });
      } else close(false);
      return;
    }
    const formatted = next ? (withTime() ? next : next.slice(0, 10)) : '';
    if (props.min && formatted && formatted.slice(0, 10) < props.min.slice(0, 10)) {
      if (restore) {
        setError(props.min.slice(0, 10).replaceAll('-', '/') + '以降の日付を指定してください。');
        input?.focus({ preventScroll: true });
      } else close(false);
      return;
    }
    setError('');
    setOpen(false);
    emit(formatted);
    if (restore) restoreFocus();
  }
  function handleKey(event: KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close(true);
      return;
    }
    if (event.key === 'Enter' && event.target instanceof HTMLInputElement) {
      event.preventDefault();
      event.stopPropagation();
      commitText(true);
    }
  }
  return <>
    <span ref={cell} class={[css.cell, open() && css.editing, props.class]} data-single-date data-filled={current() ? 'yes' : 'no'}>
      <Show when={open()} fallback={<>
        <button type="button" title={props.readOnly ? aria() : aria() + 'を変更'}
          disabled={props.disabled || props.readOnly} aria-expanded="false"
          aria-label={aria() + 'を変更 ' + (displayValue() || '未設定')} onClick={openPicker}>
          <Icon name="calendar" /><span>{displayValue() || props.label}</span>
        </button>
        <Show when={current() && !props.disabled && canClear()}>
          <button type="button" data-date-clear aria-label={aria() + 'を解除'} onClick={() => emit('')}>×</button>
        </Show>
      </>}>
        <Icon name="calendar" />
        <input ref={el => { input = el; }} aria-label={aria()} autocomplete="off" placeholder={props.label}
          value={text()} disabled={props.disabled}
          onInput={e => {
            e.stopPropagation();
            const raw = e.currentTarget.value;
            setText(raw);
            setError('');
            const next = withTime()
              ? readDateTimeText(raw, current() || null, includeSeconds())
              : readDateText(raw, current() || null);
            if (next) setCursor(next.slice(0, 10));
          }}
          onChange={e => e.stopPropagation()}
          onKeyDown={handleKey} />
        <Show when={text() && !props.disabled && canClear()}>
          <button type="button" data-date-clear aria-label={aria() + 'を解除'} onClick={() => {
            setText('');
            setError('');
            if (current()) emit('');
            close(true);
          }}>×</button>
        </Show>
      </Show>
      <Show when={props.name || props.required || props.min}>
        <input ref={el => { proxy = el; }} class={css.formProxy} type="text" tabindex={-1} aria-hidden="true"
          name={props.name} value={current()} required={props.required} disabled={props.disabled}
          onInput={() => undefined}
          onInvalid={() => { if (!props.disabled && !props.readOnly) openPicker(); }} />
      </Show>
    </span>
    <Show when={open()}>
      <SingleDatePopover anchor={cell} aria={aria()} selected={selected()} cursor={cursor()} setCursor={setCursor}
        error={error()} disabled={!!props.disabled} withTime={withTime()} pick={pick}
        apply={() => commitText(true)} cancel={() => close(true)}
        commitOutside={() => commitText(false)} focusInput={focusInput} handleKey={handleKey} />
    </Show>
  </>;
}

type RangeFieldKey = 'from' | 'to';

function DateRangePopover(props: {
  pair: HTMLElement;
  initialField: RangeFieldKey;
  from: string;
  to: string;
  fromAria: string;
  toAria: string;
  disabled: boolean;
  allowInvalidOrder: boolean;
  active: () => RangeFieldKey;
  setActive: (field: RangeFieldKey) => void;
  text: () => Record<RangeFieldKey, string>;
  setText: (fn: (prev: Record<RangeFieldKey, string>) => Record<RangeFieldKey, string>) => void;
  cursor: () => string;
  setCursor: (day: string) => void;
  error: () => string;
  setError: (msg: string) => void;
  inputs: Partial<Record<RangeFieldKey, HTMLInputElement>>;
  focusField: (field: RangeFieldKey) => void;
  apply: (next: { from: string; to: string }) => void;
  close: (restore?: boolean) => void;
}) {
  let panel!: HTMLDivElement;
  const choices = datePresets(today());
  const parsed = createMemo(() => ({
    from: readDateText(props.text().from, props.from || null),
    to: readDateText(props.text().to, props.to || null),
  }));
  const selected = () => parsed()[props.active()]?.slice(0, 10);

  function submit(data = props.text(), restore = true) {
    if (props.disabled) return;
    const fromVal = readDateText(data.from, props.from || null);
    const toVal = readDateText(data.to, props.to || null);
    if (fromVal === undefined || toVal === undefined) {
      const bad: RangeFieldKey = fromVal === undefined ? 'from' : 'to';
      props.setError('日付を確認してください。');
      props.focusField(bad);
      return;
    }
    const fromDay = fromVal ? fromVal.slice(0, 10) : '';
    const toDay = toVal ? toVal.slice(0, 10) : '';
    if (!props.allowInvalidOrder && fromDay && toDay && fromDay > toDay) {
      props.setError('終了日は開始日以降を指定してください。');
      props.focusField('to');
      return;
    }
    props.setError('');
    props.apply({ from: fromDay, to: toDay });
    props.close(restore);
  }

  function choose(day: string) {
    const field = props.active();
    const displayDay = day.replaceAll('-', '/');
    const next = { ...props.text(), [field]: displayDay };
    props.setError('');
    props.setText(() => next);
    props.setCursor(day);
    if (field === 'from') {
      props.focusField('to');
    } else {
      submit(next, true);
    }
  }

  function handleKey(event: KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      props.close(true);
      return;
    }
    if (event.key === 'Enter' && event.target instanceof HTMLInputElement) {
      event.preventDefault();
      event.stopPropagation();
      if (props.active() === 'from' && !event.ctrlKey && !event.metaKey) {
        const fromVal = readDateText(props.text().from, props.from || null);
        if (fromVal === undefined) {
          props.setError('開始日を確認してください。');
          props.focusField('from');
          return;
        }
        props.focusField('to');
      } else {
        submit(props.text(), true);
      }
    }
  }

  onSettled(() => {
    const controller = new AbortController();
    const { signal } = controller;
    queueMicrotask(() => {
      if (signal.aborted || !panel.isConnected) return;
      if (typeof panel.showPopover === 'function') {
        panel.popover = 'manual';
        panel.showPopover();
      }
      trackDropdown(panel, props.pair, 'bottom', signal);
      if (!panel.contains(document.activeElement)) props.focusField(untrack(() => props.initialField));
    });
    function outside(e: Event) {
      if (!(e.target instanceof Node) || panel.contains(e.target) || props.pair.contains(e.target)) return;
      submit(props.text(), false);
    }
    document.addEventListener('pointerdown', outside, { signal, capture: true });
    document.addEventListener('focusin', outside, { signal, capture: true });
    return () => controller.abort();
  });

  return <div ref={panel} class={css.panel} role="group" aria-label={props.fromAria + '・' + props.toAria + 'を選択'}
    onKeyDown={handleKey} onInput={e => e.stopPropagation()} onChange={e => e.stopPropagation()}>
    <div class={css.body}>
      <div class={css.presets}>
        <For each={choices}>{([name, day]) =>
          <button type="button" disabled={props.disabled} onClick={() => choose(day)}>{name}<small>{day.replaceAll('-', '/')}</small></button>}
        </For>
      </div>
      <MonthCalendar cursor={props.cursor()} setCursor={props.setCursor} selected={selected()} disabled={props.disabled}
        range={{ start: parsed().from, end: parsed().to }} onChoose={choose} />
    </div>
    <Show when={props.error()}><p role="alert">{props.error()}</p></Show>
    <div class={css.foot}>
      <span>例　2026/12/21</span>
      <button type="button" onClick={() => props.close(true)}>取消</button>
      <button type="button" class="primary" disabled={props.disabled} onClick={() => submit()}>適用</button>
    </div>
  </div>;
}

export interface DateRangeFieldProps {
  from: string;
  to: string;
  onChange: (next: { from: string; to: string }) => void;
  fromLabel?: string;
  toLabel?: string;
  fromAriaLabel?: string;
  toAriaLabel?: string;
  fromName?: string;
  toName?: string;
  required?: boolean;
  disabled?: boolean;
  clearable?: boolean;
  separator?: string;
  class?: string;
  allowInvalidOrder?: boolean;
}

export function DateRangeField(props: DateRangeFieldProps) {
  const [openField, setOpenField] = createSignal<RangeFieldKey>();
  const [active, setActive] = createSignal<RangeFieldKey>('from');
  const [text, setText] = createSignal<Record<RangeFieldKey, string>>({ from: '', to: '' });
  const [cursor, setCursor] = createSignal(today());
  const [error, setError] = createSignal('');
  let pair!: HTMLDivElement;
  let fromProxy: HTMLInputElement | undefined;
  let toProxy: HTMLInputElement | undefined;
  const inputs: Partial<Record<RangeFieldKey, HTMLInputElement>> = {};

  const fromLabel = () => props.fromLabel || '開始日';
  const toLabel = () => props.toLabel || '終了日';
  const fromAria = () => props.fromAriaLabel || fromLabel();
  const toAria = () => props.toAriaLabel || toLabel();
  const canClear = () => props.clearable ?? !props.required;
  const sep = () => props.separator === undefined ? '〜' : props.separator;
  const isOpen = () => openField() !== undefined;

  function display(value: string) {
    return value ? scheduleDisplay(value, true) : '';
  }

  function focusField(field: RangeFieldKey) {
    setActive(field);
    const val = readDateText(text()[field], (field === 'from' ? props.from : props.to) || null);
    if (val) setCursor(val.slice(0, 10));
    const el = inputs[field];
    if (el) {
      el.focus({ preventScroll: true });
      el.select();
    } else {
      onSettled(() => {
        inputs[field]?.focus({ preventScroll: true });
        inputs[field]?.select();
      });
    }
  }

  function open(field: RangeFieldKey) {
    if (props.disabled) return;
    setText({ from: display(props.from), to: display(props.to) });
    setError('');
    setActive(field);
    const targetDay = (field === 'from' ? props.from : props.to) || props.from || props.to || today();
    setCursor(/^\d{4}-\d{2}-\d{2}$/.test(targetDay) ? targetDay : today());
    setOpenField(field);
  }

  function close(restore = true) {
    const returnField = active();
    setOpenField(undefined);
    setError('');
    if (restore) {
      onSettled(() => {
        const selector = returnField === 'from' ? '[data-range-cell="from"] button' : '[data-range-cell="to"] button';
        pair?.querySelector<HTMLButtonElement>(selector)?.focus({ preventScroll: true });
      });
    }
  }

  function apply(next: { from: string; to: string }) {
    if (next.from === props.from && next.to === props.to) return;
    props.onChange(next);
    onSettled(() => {
      fromProxy?.dispatchEvent(new Event('input', { bubbles: true }));
      toProxy?.dispatchEvent(new Event('input', { bubbles: true }));
    });
  }

  function handleInputKey(field: RangeFieldKey, event: KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close(true);
      return;
    }
    if (event.key === 'Enter') {
      event.preventDefault();
      event.stopPropagation();
      if (field === 'from' && !event.ctrlKey && !event.metaKey) {
        const fromVal = readDateText(text().from, props.from || null);
        if (fromVal === undefined) {
          setError('開始日を確認してください。');
          focusField('from');
          return;
        }
        focusField('to');
        return;
      }
      const fromVal = readDateText(text().from, props.from || null);
      const toVal = readDateText(text().to, props.to || null);
      if (fromVal === undefined || toVal === undefined) {
        setError('日付を確認してください。');
        focusField(fromVal === undefined ? 'from' : 'to');
        return;
      }
      const fromDay = fromVal ? fromVal.slice(0, 10) : '';
      const toDay = toVal ? toVal.slice(0, 10) : '';
      if (!props.allowInvalidOrder && fromDay && toDay && fromDay > toDay) {
        setError('終了日は開始日以降を指定してください。');
        focusField('to');
        return;
      }
      setError('');
      apply({ from: fromDay, to: toDay });
      close(true);
    }
  }

  function renderCell(field: RangeFieldKey) {
    const val = () => field === 'from' ? props.from : props.to;
    const lbl = () => field === 'from' ? fromLabel() : toLabel();
    const aria = () => field === 'from' ? fromAria() : toAria();
    const name = () => field === 'from' ? props.fromName : props.toName;
    return <span class={[css.cell, isOpen() && css.editing]} data-range-cell={field}
      data-task-date={field === 'from' ? 'start_at' : 'end_at'} data-filled={val() ? 'yes' : 'no'}>
      <Show when={isOpen()} fallback={<>
        <button type="button" title={aria() + 'を変更'} disabled={props.disabled} aria-expanded="false"
          aria-label={aria() + 'を変更 ' + (display(val()) || '未設定')} onClick={() => open(field)}>
          <Icon name="calendar" /><span>{display(val()) || lbl()}</span>
        </button>
        <Show when={val() && !props.disabled && canClear()}>
          <button type="button" data-date-clear aria-label={aria() + 'を解除'}
            onClick={() => apply({ from: field === 'from' ? '' : props.from, to: field === 'to' ? '' : props.to })}>×</button>
        </Show>
      </>}>
        <Icon name="calendar" />
        <input ref={el => { inputs[field] = el; }} aria-label={aria()} autocomplete="off" placeholder={lbl()}
          value={text()[field]} disabled={props.disabled}
          onFocus={() => {
            setActive(field);
            const parsed = readDateText(text()[field], val() || null);
            if (parsed) setCursor(parsed.slice(0, 10));
          }}
          onInput={e => {
            e.stopPropagation();
            const raw = e.currentTarget.value;
            setText(prev => ({ ...prev, [field]: raw }));
            setError('');
            const parsed = readDateText(raw, val() || null);
            if (parsed) setCursor(parsed.slice(0, 10));
          }}
          onChange={e => e.stopPropagation()}
          onKeyDown={e => handleInputKey(field, e)} />
        <Show when={text()[field] && !props.disabled && canClear()}>
          <button type="button" data-date-clear aria-label={aria() + 'を解除'} onClick={() => {
            setText(prev => ({ ...prev, [field]: '' }));
            setError('');
            focusField(field);
          }}>×</button>
        </Show>
      </Show>
      <Show when={name() || props.required}>
        <input ref={el => { if (field === 'from') fromProxy = el; else toProxy = el; }}
          class={css.formProxy} type="text" tabindex={-1} aria-hidden="true"
          name={name()} value={val()} required={props.required} disabled={props.disabled}
          onInput={() => undefined}
          onInvalid={() => { if (!props.disabled) open(field); }} />
      </Show>
    </span>;
  }

  return <>
    <div ref={pair} class={[css.rangePair, props.class]} data-date-pair>
      {renderCell('from')}
      <Show when={sep()}><span class={css.rangeSep}>{sep()}</span></Show>
      {renderCell('to')}
    </div>
    <Show when={openField()} keyed>{initial =>
      <DateRangePopover pair={pair} initialField={initial} from={props.from} to={props.to}
        fromAria={fromAria()} toAria={toAria()} disabled={!!props.disabled}
        allowInvalidOrder={!!props.allowInvalidOrder}
        active={active} setActive={setActive} text={text} setText={setText}
        cursor={cursor} setCursor={setCursor} error={error} setError={setError}
        inputs={inputs} focusField={focusField} apply={apply} close={close} />}
    </Show>
  </>;
}

function parseMonthText(raw: string): string | null | undefined {
  const text = raw.normalize('NFKC').trim();
  if (!text) return null;
  const m = /^(\d{4})[-/年](\d{1,2})月?$/.exec(text);
  if (!m) return undefined;
  const year = Number(m[1]);
  const month = Number(m[2]);
  if (year < 1900 || year > 2100 || month < 1 || month > 12) return undefined;
  return `${pad(year)}-${pad(month)}`;
}

function shiftMonthYm(ym: string, delta: number) {
  return shiftMonth(ym + '-01', delta).slice(0, 7);
}

export interface MonthFieldProps {
  label: string;
  ariaLabel?: string;
  value: string;
  disabled?: boolean;
  class?: string;
  onChange: (value: string) => void;
}

function MonthPopover(props: {
  anchor: HTMLElement;
  aria: string;
  year: () => number;
  setYear: (fn: (y: number) => number) => void;
  currentMonth: string;
  selected: string;
  presets: readonly (readonly [string, string])[];
  error: string;
  disabled: boolean;
  pick: (ym: string) => void;
  commitOutside: () => void;
  focusInput: () => void;
  handleKey: (event: KeyboardEvent) => void;
}) {
  let panel!: HTMLDivElement;
  onSettled(() => {
    const controller = new AbortController();
    const { signal } = controller;
    queueMicrotask(() => {
      if (signal.aborted || !panel.isConnected) return;
      if (typeof panel.showPopover === 'function') {
        panel.popover = 'manual';
        panel.showPopover();
      }
      trackDropdown(panel, props.anchor, 'bottom', signal);
      if (!panel.contains(document.activeElement)) props.focusInput();
    });
    function outside(e: Event) {
      if (!(e.target instanceof Node) || panel.contains(e.target) || props.anchor.contains(e.target)) return;
      props.commitOutside();
    }
    document.addEventListener('pointerdown', outside, { signal, capture: true });
    document.addEventListener('focusin', outside, { signal, capture: true });
    return () => controller.abort();
  });
  return <div ref={panel} class={css.panel} role="group" aria-label={props.aria + 'を選択'} onKeyDown={e => props.handleKey(e)}
    onInput={e => e.stopPropagation()} onChange={e => e.stopPropagation()}>
    <div class={css.body}>
      <div class={css.presets}>
        <For each={props.presets}>{([name, ym]) =>
          <button type="button" disabled={props.disabled} onClick={() => props.pick(ym)}>{name}<small>{ym.replace('-', '/')}</small></button>}
        </For>
      </div>
      <div class={css.calendar}>
        <div class={css.month}>
          <button type="button" aria-label="前年" onClick={() => props.setYear(y => y - 1)}>‹</button>
          <strong aria-live="polite">{props.year()}年</strong>
          <button type="button" aria-label="翌年" onClick={() => props.setYear(y => y + 1)}>›</button>
        </div>
        <div class={css.monthGrid}>
          <For each={Array.from({ length: 12 }, (_, i) => i + 1)}>{m => {
            const ym = () => `${props.year()}-${pad(m)}`;
            return <button type="button" aria-label={`${props.year()}年${m}月`}
              aria-current={ym() === props.currentMonth ? 'date' : undefined}
              aria-pressed={props.selected === ym() ? 'true' : 'false'}
              disabled={props.disabled} onClick={() => props.pick(ym())}>{m}月</button>;
          }}</For>
        </div>
      </div>
    </div>
    <Show when={props.error}><p role="alert">{props.error}</p></Show>
  </div>;
}

export function MonthField(props: MonthFieldProps) {
  const [open, setOpen] = createSignal(false);
  const [text, setText] = createSignal('');
  const [error, setError] = createSignal('');
  const currentMonth = () => today().slice(0, 7);
  const [year, setYear] = createSignal(Number(currentMonth().slice(0, 4)));
  let cell!: HTMLSpanElement;
  let input: HTMLInputElement | undefined;
  const aria = () => props.ariaLabel || props.label;
  const displayValue = () => props.value ? props.value.replace('-', '/') : '';
  const monthPresets = () => {
    const now = currentMonth();
    return [
      ['今月', now],
      ['先月', shiftMonthYm(now, -1)],
      ['来月', shiftMonthYm(now, 1)],
    ] as const;
  };
  const selected = () => parseMonthText(text()) || props.value;

  function restoreFocus() {
    onSettled(() => cell?.querySelector<HTMLButtonElement>('button')?.focus({ preventScroll: true }));
  }
  function focusInput() {
    input?.focus({ preventScroll: true });
    input?.select();
  }
  function openPicker() {
    if (props.disabled) return;
    setText(displayValue());
    setError('');
    const y = Number((props.value || currentMonth()).slice(0, 4));
    if (Number.isFinite(y)) setYear(y);
    setOpen(true);
  }
  function close(restore = true) {
    setOpen(false);
    setError('');
    if (restore) restoreFocus();
  }
  function pick(ym: string) {
    setError('');
    setOpen(false);
    if (ym !== props.value) props.onChange(ym);
    restoreFocus();
  }
  function commitText(restore: boolean) {
    const next = parseMonthText(text());
    if (next === undefined || !next) {
      if (restore) {
        setError('年月を確認してください（例 2026/12）。');
        input?.focus({ preventScroll: true });
      } else close(false);
      return;
    }
    setError('');
    setOpen(false);
    if (next !== props.value) props.onChange(next);
    if (restore) restoreFocus();
  }
  function handleKey(event: KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close(true);
      return;
    }
    if (event.key === 'Enter' && event.target instanceof HTMLInputElement) {
      event.preventDefault();
      event.stopPropagation();
      commitText(true);
    }
  }

  return <>
    <span ref={cell} class={[css.cell, open() && css.editing, props.class]} data-month-field data-filled={props.value ? 'yes' : 'no'}>
      <Show when={open()} fallback={
        <button type="button" title={aria() + 'を変更'} disabled={props.disabled} aria-expanded="false"
          aria-label={aria() + 'を変更 ' + (displayValue() || '未設定')} onClick={openPicker}>
          <Icon name="calendar" /><span>{displayValue() || props.label}</span>
        </button>
      }>
        <Icon name="calendar" />
        <input ref={el => { input = el; }} aria-label={aria()} autocomplete="off" placeholder="YYYY/MM"
          value={text()} disabled={props.disabled}
          onInput={e => {
            e.stopPropagation();
            const raw = e.currentTarget.value;
            setText(raw);
            setError('');
            const parsed = parseMonthText(raw);
            if (parsed) setYear(Number(parsed.slice(0, 4)));
          }}
          onChange={e => e.stopPropagation()}
          onKeyDown={handleKey} />
      </Show>
    </span>
    <Show when={open()}>
      <MonthPopover anchor={cell} aria={aria()} year={year} setYear={setYear}
        currentMonth={currentMonth()} selected={selected()} presets={monthPresets()}
        error={error()} disabled={!!props.disabled} pick={pick}
        commitOutside={() => commitText(false)} focusInput={focusInput} handleKey={handleKey} />
    </Show>
  </>;
}
