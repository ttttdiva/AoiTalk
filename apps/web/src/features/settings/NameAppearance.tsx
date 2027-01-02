import { createSignal, For, onSettled, untrack } from 'solid-js';
import { api, ApiError, json, type ScreenProps } from '../../platform';
import { PersonName, type NameFont } from '../chat/person';
import { createAutosave } from './autosave';
import { Row, Source } from './Section';
import css from './nameAppearance.module.css';

type Looks = { name_color: string | null; name_font: NameFont | null };
const path = '/api/users/me/settings';
const colors = [
  ['赤', '#dc2626'], ['橙', '#ea580c'], ['黄', '#ca8a04'], ['緑', '#16a34a'],
  ['青緑', '#0d9488'], ['青', '#2563eb'], ['紫', '#9333ea'], ['桃', '#db2777'],
] as const;
const fonts: readonly [NameFont, string][] = [
  ['gothic', 'ゴシック'], ['round', '丸ゴシック'], ['mincho', '明朝'],
  ['hand', '手書き風'], ['mono', '等幅'],
];

function Editor(props: {
  screen: ScreenProps;
  initial: Looks;
  patch: (next: Looks) => void;
}) {
  const [color, setColor] = createSignal<string | null>(() => props.initial.name_color ?? null);
  const [font, setFont] = createSignal<NameFont | null>(() => props.initial.name_font ?? null);
  const snapshot = () => ({ name_color: color(), name_font: font() });
  let mounted = true;
  let saved: Looks | undefined;
  onSettled(() => () => {
    mounted = false;
    if (saved) props.patch(saved);
  });
  const save = createAutosave(async () => {
    const changes = snapshot();
    const result = await api<Looks>(path, json('PATCH', changes));
    if (result.name_color !== changes.name_color || result.name_font !== changes.name_font)
      throw new ApiError(502, '名前の見た目を保存できませんでした。');
    return result;
  }, {
    key: 'name-appearance',
    fingerprint: () => JSON.stringify(snapshot()),
    initial: untrack(() => JSON.stringify(snapshot())),
    onSaved: result => {
      saved = result;
      if (!mounted) props.patch(result);
    },
  }, () => {
    const staticValue = snapshot();
    const colorName = colors.find(([, hex]) => hex === staticValue.name_color)?.[0] ?? staticValue.name_color ?? '標準色';
    const fontName = fonts.find(([id]) => id === staticValue.name_font)?.[1] ?? '標準フォント';
    return { label: '名前の見た目', value: staticValue, display: colorName + '・' + fontName,
      restore: () => { setColor(staticValue.name_color); setFont(staticValue.name_font); } };
  });
  const disabled = () => !props.screen.online || save.blocked();
  const chooseColor = (value: string | null, immediate = true) => {
    if (disabled()) return;
    setColor(value);
    queueMicrotask(() => save.change(immediate));
  };
  const person = () => ({
    id: props.screen.user?.id ?? '',
    name: props.screen.user?.display_name || props.screen.user?.username || '表示名',
    ...snapshot(),
  });
  return <>
    <Row label="名前の文字色" save={save}>
      <div class={css.swatches} role="group" aria-label="名前の文字色">
        <label class={css.reset} title="標準色">
          <input type="radio" name="name-color" checked={color() === null} disabled={disabled()}
            aria-label="標準色" onChange={() => chooseColor(null)} />
          <span>標準</span>
        </label>
        <For each={colors}>{([label, value]) =>
          <label class={css.swatch} title={label} style={{'--swatch': value}}>
            <input type="radio" name="name-color" aria-label={label} checked={color() === value}
              disabled={disabled()} onChange={() => chooseColor(value)} />
            <span aria-hidden="true" />
          </label>}
        </For>
        <input class={css.custom} type="color" aria-label="自由な文字色" title="自由な文字色"
          value={color() ?? '#2563eb'} disabled={disabled()}
          onInput={event => chooseColor(event.currentTarget.value, false)}
          onChange={event => chooseColor(event.currentTarget.value)} />
      </div>
    </Row>
    <Row label="名前のフォント" save={save}>
      <select aria-label="名前のフォント" value={font() ?? ''} disabled={disabled()}
        onChange={event => {
          const value = event.currentTarget.value;
          setFont((value || null) as NameFont | null);
          queueMicrotask(() => save.change(true));
        }}>
        <option value="">標準</option>
        <For each={fonts}>{([value, label]) => <option value={value}>{label}</option>}</For>
      </select>
    </Row>
    <Row label="見本">
      <span class={css.preview}><PersonName person={person()} /></span>
    </Row>
  </>;
}

export function NameAppearance(props: { screen: ScreenProps }) {
  return <Source<Looks> path={path} label="名前の見た目" rows={2}>
    {(result, _refresh, patch) => <Editor screen={props.screen} initial={result} patch={patch} />}
  </Source>;
}
