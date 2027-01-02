import { createSignal, createUniqueId, For, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';

import { MessageBody } from '../chat/MessageBody';
import { posting } from './domain';
import css from './dots.module.css';

export type Tone = 'wait' | 'bad' | 'ok' | 'run' | undefined;
export const toneClass = (tone: Tone) => tone === 'wait' ? css.wt : tone === 'bad' ? css.bd : tone ? css.ok : undefined;

export function Section(props: { title?: string; children: JSX.Element }) {
  return <div>
    <Show when={props.title}><h3>{props.title}</h3></Show>
    {props.children}
  </div>;
}

/** 長い文は途中までにして、押した時に全文を出す。 */
export function Fold(props: { text: string; off?: boolean; children: JSX.Element }) {
  const [open, setOpen] = createSignal(false);
  const long = () => !props.off && (props.text.length > 700 || props.text.split('\n').length > 16);
  return <>
    <div class={css.fold} data-fold={long() && !open() ? '' : undefined}>{props.children}</div>
    <Show when={long()}><button type="button" class={css.lnk} style={{ 'margin-top': '6px' }} aria-expanded={open() ? 'true' : 'false'}
      onClick={() => setOpen(value => !value)}>{open() ? '閉じる' : '全文を表示'}</button></Show>
  </>;
}

/** 報告や依頼などの文章。見出し・表・箇条書きは整えて出し、fold の時は長い文を途中までにする。 */
export function Prose(props: { text: string; fold?: boolean }) {
  return <Fold text={props.text} off={!props.fold}>
    <div class={css.prose}><MessageBody text={props.text.replace(/^\s*(?:-{3,}|\*{3,})\s*$/gmu, '')} /></div></Fold>;
}

/** 保存した募集文。仕事の詳細だけを先に出し、取得したままの全文も開ける。 */
export function Posting(props: { text: string }) {
  const [raw, setRaw] = createSignal(false);
  const body = () => posting(props.text);
  return <div>
    <p class={css.pre}>{raw() ? props.text : body()}</p>
    <Show when={body() !== props.text}><button type="button" class={css.lnk} style={{ 'margin-top': '6px' }} aria-expanded={raw() ? 'true' : 'false'}
      onClick={() => setRaw(value => !value)}>{raw() ? '仕事の詳細だけを表示' : '取得した全文を表示'}</button></Show>
  </div>;
}

/** 項目名を左、操作を右に置く設定の1行。 */
export function Field(props: { name: string; children?: JSX.Element }) {
  return <div class={css.f}><div><b>{props.name}</b></div>{props.children}</div>;
}

/** 名前を上、入力欄を下に置く入力の1項目。 */
export function Labeled(props: { name: string; children: JSX.Element }) {
  return <label class={css.fl}><b>{props.name}</b>{props.children}</label>;
}

export function Toggle(props: { on: boolean; label: string; change: (on: boolean) => void; disabled?: boolean }) {
  return <button type="button" class={css.sw} role="switch" aria-checked={props.on ? 'true' : 'false'} aria-label={props.label}
    disabled={props.disabled} onClick={() => props.change(!props.on)} />;
}

export function Segment<T extends string>(props: {
  label: string; value: T; options: readonly (readonly [T, string])[]; change: (value: T) => void; disabled?: boolean;
}) {
  return <div class={css.seg} role="group" aria-label={props.label}>
    <For each={props.options}>{([key, title]) =>
      <button type="button" disabled={props.disabled} aria-pressed={props.value === key ? 'true' : 'false'}
        onClick={() => props.change(key)}>{title}</button>}
    </For>
  </div>;
}

export function Chip(props: { on: boolean; click: () => void; children: JSX.Element; disabled?: boolean }) {
  return <button type="button" class={css.chip} disabled={props.disabled} aria-pressed={props.on ? 'true' : 'false'}
    onClick={() => props.click()}>{props.children}</button>;
}

/** 入力を確定した時（Enter、または欄を離れた時）だけ値を渡す数値欄。空欄は null。 */
export function NumberField(props: {
  label: string; value: number | null | undefined; change: (value: number | null) => void;
  min?: number; max?: number; step?: number | 'any'; placeholder?: string; small?: boolean; disabled?: boolean; required?: boolean;
}) {
  return <input type="number" class={[css.num, props.small && css.n2]} aria-label={props.label} value={props.value ?? ''}
    min={props.min ?? 0} max={props.max} step={props.step ?? 1} placeholder={props.placeholder} disabled={props.disabled}
    onKeyDown={e => { if (e.key === 'Enter' && !e.isComposing) e.currentTarget.blur(); }}
    onChange={e => {
      const input = e.currentTarget, text = input.value.trim(), number = Number(text);
      const reset = () => { input.value = props.value == null ? '' : String(props.value); };
      if (!text) { if (props.required) reset(); else if (props.value != null) props.change(null); return; }
      if (!input.validity.valid || !Number.isFinite(number)) { input.reportValidity(); reset(); return; }
      if (number !== props.value) props.change(number);
    }} />;
}

export function Select<T extends string>(props: {
  label: string; value: T; options: readonly (readonly [T, string])[]; change: (value: T) => void; disabled?: boolean;
}) {
  return <select aria-label={props.label} value={props.value} disabled={props.disabled}
    onChange={e => {
      const next = e.currentTarget.value as T;
      e.currentTarget.value = props.value;
      if (next !== props.value) props.change(next);
    }}>
    <For each={props.options}>{([key, title]) => <option value={key} selected={props.value === key}>{title}</option>}</For>
  </select>;
}

export function Facts(props: { rows: readonly (readonly [string, JSX.Element])[] }) {
  return <dl class={css.facts}><For each={props.rows.filter(row => row[1] !== '' && row[1] != null && row[1] !== false)}>{([name, value]) => <>
    <dt>{name}</dt><dd>{value}</dd></>}</For></dl>;
}

export function Group(props: { name: string; count?: number | undefined; tone?: Tone; children?: JSX.Element }) {
  return <>
    <div class={css.g} data-tone={props.tone}>{props.name}<Show when={props.count !== undefined}><span>{props.count}</span></Show></div>
    {props.children}
  </>;
}

/** 左の一覧の1行。 */
export function Row(props: {
  title: string; status?: string | undefined; time?: string | undefined; current: boolean; open: () => void;
  tone?: Tone; timeTone?: Tone; fresh?: boolean | undefined;
}) {
  return <button type="button" class={css.row} data-new={props.fresh ? '' : undefined}
    aria-current={props.current ? 'true' : undefined} onClick={() => props.open()}>
    <strong>{props.title}</strong><Show when={props.time}><time data-tone={props.timeTone}>{props.time}</time></Show>
    <Show when={props.status}><small data-tone={props.tone}>{props.status}</small></Show>
  </button>;
}

/** その場で確かめてから実行する操作。別の窓は開かない。 */
export function Confirm(props: { text: JSX.Element; yes: string; run: () => void; cancel: () => void; busy?: boolean; safe?: boolean }) {
  return <div class={[css.confirm, css.box]} role="group" aria-label="確認">
    <span>{props.text}</span>
    <button type="button" class={css.btn} disabled={props.busy} onClick={() => props.cancel()}>キャンセル</button>
    <button type="button" class={[css.btn, !props.safe && css.dn]} disabled={props.busy} onClick={() => props.run()}>{props.yes}</button>
  </div>;
}

export type Choice = { value: string; label: string };

/** 返事が必要な所は全部これ。番号つきの選択肢を縦に並べ、最後に自由入力を置く。 */
export function Pick(props: {
  options: readonly Choice[]; choose: (value: string) => void; write?: ((text: string) => void) | undefined;
  answerLabel?: string; disabled?: boolean; busy?: boolean; draft?: (text: string) => void;
}) {
  const [text, setText] = createSignal('');
  const id = createUniqueId();
  function edit(value: string) { setText(value); props.draft?.(value); }
  function send() {
    const value = text().trim();
    if (value && !props.disabled && !props.busy) props.write?.(value);
  }
  return <div class={css.pick}>
    <Show when={props.options.length}>
      <ol><For each={props.options}>{(option, i) => <li>
        <button type="button" disabled={props.disabled || props.busy} onClick={() => props.choose(option.value)}>
          <b>{i() + 1}</b><span>{option.label}</span>
        </button>
      </li>}</For></ol>
    </Show>
    <Show when={props.write}>
      <form class={css.own} onSubmit={e => { e.preventDefault(); send(); }}>
        <textarea id={id} name="answer" rows={1} placeholder={props.answerLabel ?? '回答'} aria-label={props.answerLabel ?? '回答'}
          value={text()} readonly={props.busy} onInput={e => edit(e.currentTarget.value)}
          onKeyDown={e => {
            if (e.key !== 'Enter' || e.shiftKey || e.isComposing || e.keyCode === 229) return;
            e.preventDefault();
            if (!e.repeat) send();
          }} />
        <button type="submit" class={css.btn} disabled={props.disabled || props.busy || !text().trim()}>送る</button>
      </form>
    </Show>
  </div>;
}
