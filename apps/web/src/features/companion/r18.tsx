import { createSignal, For, Show } from 'solid-js';
import { Glyph } from './Glyph';

const groups = { s0: '臀部（自動）', s4: '臀部（手動）', s1: '大腿部', s2: '骨盤下部（正中）', s3: '胸部（手動）' };
const parameters = { softness: '柔らかさ', amplitude: '振幅', damping: '減衰' };
type Group = keyof typeof groups;
type Parameter = keyof typeof parameters;
type Tuning = Record<Group, Record<Parameter, number>>;
const ids = Object.keys(groups) as Group[];

function tuning(saved?: Tuning): Tuning {
  const result = {} as Tuning;
  for (const id of ids) {
    const percent = (key: Parameter, fallback: number) => {
      const n = saved?.[id]?.[key];
      return typeof n === 'number' && Number.isFinite(n)
        ? Math.min(145, Math.max(key === 'amplitude' ? 0 : 65, Math.round(n))) : fallback;
    };
    result[id] = {
      softness: percent('softness', id === 's4' ? 80 : 100),
      amplitude: percent('amplitude', id === 's3' ? 25 : id === 's4' ? 40 : 100),
      damping: percent('damping', 100),
    };
  }
  return result;
}

/** R-18 mode of the character room: the toggle, the wardrobe and the 113 shape sliders. */
export interface R18State {
  enabled: boolean;
  style: 'dress' | 'pattern' | 'body';
  bare: boolean;
  opening: number;
  depth: number;
  rear: number;
  tuning: Tuning;
  linked: boolean;
  depthDrag: boolean;
  study: boolean;
  resetSerial: number;
}
const key = 'aoitalk-companion-r18';
export function loadR18(): R18State {
  const base: R18State = { enabled: false, style: 'dress', bare: false, opening: 0, depth: 0, rear: 0,
    tuning: tuning(), linked: false, depthDrag: false, study: false, resetSerial: 0 };
  try {
    const raw = JSON.parse(localStorage.getItem(key) ?? 'null') as Partial<R18State> | null;
    if (!raw) return base;
    const unit = (v: unknown) => Number.isFinite(Number(v)) ? Math.max(0, Math.min(1, Number(v))) : 0;
    return {
      tuning: tuning(raw.tuning), linked: raw.linked === true, depthDrag: raw.depthDrag === true,
      study: false, resetSerial: 0,
      enabled: raw.enabled === true,
      style: raw.style === 'pattern' || raw.style === 'body' ? raw.style : 'dress',
      bare: raw.bare === true,
      opening: unit(raw.opening), depth: unit(raw.depth), rear: unit(raw.rear),
    };
  } catch { return base; }
}
export function saveR18(state: R18State) {
  try { localStorage.setItem(key, JSON.stringify({ ...state, study: undefined, resetSerial: undefined })); } catch { /* 保存領域が無効 */ }
}

const panelStyle = {
  position: 'absolute', zIndex: 30, minWidth: '190px', padding: '10px 12px', borderRadius: '12px',
  background: 'light-dark(#fffffff2,#101b36f2)', color: 'light-dark(#1c2a45,#f2f7ff)',
  border: '1px solid light-dark(#b9cfee,#7fb2f059)', boxShadow: '0 10px 34px #050b1c59',
} as const;

/** The … menu at the top right of the room, holding the R-18 switch. */
export function R18Menu(props: { state: R18State; change: (next: R18State) => void }) {
  const [open, setOpen] = createSignal(false);
  return <span style={{ position: 'relative' }}>
    <button aria-label="その他の操作" title="その他の操作" aria-haspopup="menu" aria-expanded={open() ? 'true' : 'false'}
      onClick={() => setOpen(!open())}>⋯</button>
    <Show when={open()}>
      <span role="menu" style={{ ...panelStyle, right: 0, top: 'calc(100% + 6px)' }}>
        <label style={{ display: 'flex', 'align-items': 'center', gap: '10px', cursor: 'pointer' }}>
          <span style={{ flex: 1 }}>R-18</span>
          <input type="checkbox" role="switch" aria-label="R-18" checked={props.state.enabled}
            onChange={e => props.change({ ...props.state, enabled: e.currentTarget.checked, study: false })} />
        </label>
      </span>
    </Show>
  </span>;
}

/**
 * The storage button shown while R-18 is on: a small round button at the side of the model,
 * opening the wardrobe and shape sliders as a pull-down panel.
 */
export function R18Storage(props: { state: R18State; change: (next: R18State) => void }) {
  const [open, setOpen] = createSignal(false);
  const [group, setGroup] = createSignal<Group>('s2');
  function adjust(key: Parameter, value: number) {
    const id = group(), current = props.state.tuning;
    props.change({ ...props.state, tuning: { ...current, [id]: { ...current[id], [key]: value } } });
  }
  const slider = (label: string, value: () => number, disabled: () => boolean, set: (v: number) => void, min = 0, max = 100) =>
    <label style={{ display: 'flex', 'align-items': 'center', gap: '8px' }}>
      <span style={{ width: '58px' }}>{label}</span>
      <input type="range" min={min} max={max} value={Math.round(value())} disabled={disabled()}
        aria-label={label} style={{ flex: 1, 'min-width': 0 }}
        onInput={e => set(e.currentTarget.valueAsNumber)} />
      <span style={{ width: '40px', 'text-align': 'right', 'font-variant-numeric': 'tabular-nums' }}>{Math.round(value())}%</span>
    </label>;
  const toggle = (key: 'bare' | 'study' | 'linked' | 'depthDrag', label: string) =>
    <label style={{ display: 'flex', 'align-items': 'center', gap: '10px', cursor: 'pointer' }}>
      <span style={{ flex: 1 }}>{label}</span>
      <input type="checkbox" role="switch" aria-label={label} checked={props.state[key]}
        onChange={e => props.change({ ...props.state, [key]: e.currentTarget.checked })} />
    </label>;
  return <span style={{ position: 'absolute', left: '8px', top: '50%', transform: 'translateY(-50%)', 'z-index': 25 }}>
    <button aria-label="格納" title="格納" aria-haspopup="dialog" aria-expanded={open() ? 'true' : 'false'}
      style={{ width: '44px', height: '44px', 'border-radius': '50%', display: 'grid', 'place-items': 'center',
        background: 'light-dark(#ffffffe6,#101b36e6)', color: 'light-dark(#1c2a45,#f2f7ff)',
        border: '1px solid light-dark(#b9cfee,#7fb2f059)', cursor: 'pointer' }}
      onClick={() => setOpen(!open())}><Glyph name="body" /></button>
    <Show when={open()}>
      <span role="dialog" aria-label="character-01 の調整" style={{ ...panelStyle, left: '52px', top: '50%', transform: 'translateY(-50%)', width: 'min(276px, calc(100vw - 90px))', 'max-height': 'calc(100dvh - 148px)', 'overflow-y': 'auto',
        display: 'flex', 'flex-direction': 'column', gap: '8px' }}>
        <span style={{ display: 'flex', 'align-items': 'center', gap: '8px' }}><Glyph name="body" /><strong>character-01</strong></span>
        <span style={{ display: 'flex', gap: '6px' }}>
          <For each={[['dress', '衣装'], ['pattern', 'インナー'], ['body', '素体']] as const}>{([id, label]) =>
            <button aria-pressed={props.state.style === id ? 'true' : 'false'}
              onClick={() => props.change({ ...props.state, style: id })}>{label}</button>}
          </For>
        </span>
        {toggle('bare', '素足')}
        {slider('開度', () => props.state.opening * 100, () => false, v => props.change({ ...props.state, opening: v / 100 }))}
        {slider('深度比', () => props.state.depth * 100, () => props.state.opening <= 0, v => props.change({ ...props.state, depth: v / 100 }))}
        {slider('後方補正', () => props.state.rear * 100, () => false, v => props.change({ ...props.state, rear: v / 100 }))}
        {toggle('study', '動作比較')}
        {toggle('linked', '左右連動')}
        {toggle('depthDrag', '上下ドラッグで奥行き調整')}
        <label style={{ display: 'flex', 'align-items': 'center', 'justify-content': 'space-between' }}>
          調整部位
          <select aria-label="調整部位" value={group()} onChange={e => setGroup(e.currentTarget.value as Group)}>
            <For each={ids}>{id => <option value={id}>{groups[id]}</option>}</For>
          </select>
        </label>
        <For each={Object.keys(parameters) as Parameter[]}>{key =>
          slider(parameters[key], () => props.state.tuning[group()][key], () => false, v => adjust(key, v), key === 'amplitude' ? 0 : 65, 145)}
        </For>
        <button onClick={() => props.change({ ...props.state, tuning: tuning(), linked: false, depthDrag: false,
          resetSerial: props.state.resetSerial + 1 })}>全ての部位の調整をリセット</button>
      </span>
    </Show>
  </span>;
}
