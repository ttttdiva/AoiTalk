import { createMemo, createSignal, For, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { categories, hue, monthDays, shortYen, yen, type Bucket, type Slice } from './stats';
import h from './household.module.css';

export function Panel(props:{title:string; note?:string | undefined; wide?:string; aside?:JSX.Element; children:JSX.Element}) {
  return <section class={[h.panel,props.wide && h[props.wide]]} aria-label={props.title}>
    <header><h3>{props.title}</h3><Show when={props.note}><small>{props.note}</small></Show>{props.aside}</header>
    {props.children}
  </section>;
}

/** 図の上に出す読み取り値。指している印の近くに1つだけ出す。 */
export function createTip() {
  const [tip,setTip] = createSignal<{x:number;y:number;lines:string[]}>();
  let frame!:HTMLDivElement;
  const show = (event:MouseEvent | FocusEvent,lines:string[]) => {
    const box = frame.getBoundingClientRect(), mark = (event.currentTarget as Element).getBoundingClientRect();
    setTip({x:Math.min(Math.max(mark.left + mark.width / 2 - box.left,80),Math.max(box.width - 80,80)),y:mark.top - box.top,lines});
  };
  const bind = (lines:() => string[]) => ({
    onMouseEnter:(event:MouseEvent) => show(event,lines()), onMouseLeave:() => setTip(),
    onFocus:(event:FocusEvent) => show(event,lines()), onBlur:() => setTip(),
  });
  const Frame = (props:{children:JSX.Element; class?:string | undefined}) =>
    <div ref={el => {frame = el;}} class={[h.chart,props.class]}>
      {props.children}
      <Show when={tip()}>{view => <div class={h.tip} role="status" style={{left:view().x + 'px',top:view().y + 'px'}}>
        <For each={view().lines}>{(line,index) => <Show when={index()} fallback={<b>{line}</b>}><span>{line}</span></Show>}</For>
      </div>}</Show>
    </div>;
  return {bind,Frame};
}

function niceMax(value:number) {
  if (value <= 0) return 1;
  const unit = 10 ** Math.floor(Math.log10(value));
  return ([1,2,2.5,5,10].find(step => step * unit >= value) ?? 10) * unit;
}

/** 分類ごとに積んだ棒。押すとその年や月へ絞る。 */
export function StackedBars(props:{buckets:Bucket[]; open?:((key:string) => void) | undefined; label:string}) {
  const {bind,Frame} = createTip();
  const max = createMemo(() => niceMax(Math.max(...props.buckets.map(row => row.expense),0)));
  const used = createMemo(() => [...new Set(props.buckets.flatMap(row => Object.keys(row.parts)))].sort((a,b) => order(a) - order(b)));
  return <>
    <Frame>
      <div class={h.plot} role="group" aria-label={props.label}>
        <div class={h.axis} aria-hidden="true"><span>{shortYen(max())}</span><span>{shortYen(max() / 2)}</span><span>0</span></div>
        <div class={h.columns} data-dense={props.buckets.length > 16 ? 'yes' : undefined}>
          <For each={props.buckets}>{row =>
            <button type="button" class={h.column} disabled={!props.open || !row.expense} onClick={() => props.open?.(row.key)}
              aria-label={`${row.key} 支出${yen(row.expense)}`}
              {...bind(() => [row.key.replaceAll('-','/') + '　' + yen(row.expense),
                ...used().filter(name => row.parts[name]).map(name => `${name}　${yen(row.parts[name]!)}`)])}>
              <span class={h.stack}>
                <For each={used().filter(name => row.parts[name])}>{name =>
                  <i style={{height:row.parts[name]! / max() * 100 + '%',background:hue(name)}}/>}</For>
              </span>
              <span class={h.tick}>{row.label}</span>
            </button>}
          </For>
        </div>
      </div>
    </Frame>
    <Legend names={used()}/>
  </>;
}
const order = (name:string) => (categories.indexOf(name) + 1) || 99;

export function Legend(props:{names:string[]}) {
  return <ul class={h.legend}><For each={props.names}>{name => <li><i style={{background:hue(name)}}/>{name}</li>}</For></ul>;
}

/** 収入と支出を並べ、収支を数字で添える。収入が1件も無い時は支出だけを描く。 */
export function CashFlow(props:{buckets:Bucket[]; open:(key:string) => void}) {
  const {bind,Frame} = createTip();
  const earns = createMemo(() => props.buckets.some(row => row.income));
  const max = createMemo(() => niceMax(Math.max(...props.buckets.flatMap(row => [row.expense,row.income]),0)));
  return <>
    <Frame>
      <div class={h.plot} role="group" aria-label="月別の収支">
        <div class={h.axis} aria-hidden="true"><span>{shortYen(max())}</span><span>{shortYen(max() / 2)}</span><span>0</span></div>
        <div class={h.columns} data-dense="yes">
          <For each={props.buckets}>{(row,index) =>
            <button type="button" class={h.column} disabled={!row.expense && !row.income} onClick={() => props.open(row.key)}
              aria-label={`${row.key} 収入${yen(row.income)} 支出${yen(row.expense)}`}
              {...bind(() => [row.key.replace('-','/'),`支出　${yen(row.expense)}`,
                ...(earns() ? [`収入　${yen(row.income)}`,`収支　${yen(row.income - row.expense)}`] : [])])}>
              <span class={h.pair}>
                <Show when={earns()}><i style={{height:row.income / max() * 100 + '%',background:'var(--series-3)'}}/></Show>
                <i style={{height:row.expense / max() * 100 + '%',background:'var(--series-1)'}}/>
              </span>
              <span class={h.tick}>{index() % 3 === (props.buckets.length - 1) % 3 ? row.label : ''}</span>
            </button>}
          </For>
        </div>
      </div>
    </Frame>
    <Show when={earns()}><ul class={h.legend}>
      <li><i style={{background:'var(--series-3)'}}/>収入</li><li><i style={{background:'var(--series-1)'}}/>支出</li>
    </ul></Show>
  </>;
}

/** 名前・棒・金額・割合を1行に並べる。長い名前は折り返す。 */
export function Ranking(props:{slices:Slice[]; total:number; color?:(key:string) => string; open?:(key:string) => void;
  picked?:string; unit?:string}) {
  const max = createMemo(() => Math.max(...props.slices.map(row => row.amount),1));
  return <ol class={h.ranking}>
    <For each={props.slices}>{row => <li>
      <button type="button" disabled={!props.open || row.key.startsWith('ほか')} aria-pressed={props.picked === row.key ? 'true' : 'false'}
        onClick={() => props.open?.(row.key)}>
        <span class={h.name}>{row.key}</span>
        <b>{yen(row.amount)}</b>
        <span class={h.track}><i style={{width:row.amount / max() * 100 + '%',background:props.color?.(row.key) ?? 'var(--series-1)'}}/></span>
        <small>{props.total ? Math.round(row.amount / props.total * 1000) / 10 : 0}%　{row.count}{props.unit ?? '件'}</small>
      </button>
    </li>}</For>
  </ol>;
}

/** 分類 × 年(月)の表。濃いほど金額が大きい。 */
export function Heat(props:{buckets:Bucket[]; open?:((key:string) => void) | undefined}) {
  const rows = createMemo(() => [...new Set(props.buckets.flatMap(row => Object.keys(row.parts)))].sort((a,b) => order(a) - order(b)));
  const max = createMemo(() => Math.max(...props.buckets.flatMap(row => Object.values(row.parts)),1));
  // 高い買い物が1つあっても、日々の支出の差が見えるように平方根で濃さを決める。
  const shade = (value:number) => `color-mix(in srgb,var(--series-1) ${Math.round(12 + Math.sqrt(value / max()) * 78)}%,var(--surface))`;
  return <table class={h.heat}>
    <thead><tr><th scope="col">分類</th><For each={props.buckets}>{row => <th scope="col">{row.label}</th>}</For></tr></thead>
    <tbody><For each={rows()}>{name => <tr>
      <th scope="row">{name}</th>
      <For each={props.buckets}>{row => <td title={`${row.key} ${name} ${yen(row.parts[name] ?? 0)}`}
        style={row.parts[name] ? {background:shade(row.parts[name]!)} : {}} data-strong={(row.parts[name] ?? 0) / max() > .4 ? 'yes' : undefined}>
        {row.parts[name] ? shortYen(row.parts[name]!).slice(1) : ''}</td>}</For>
    </tr>}</For></tbody>
  </table>;
}

/** 1年を月ごとの行にした日別の支出。 */
export function Calendar(props:{year:string; days:Map<string,{amount:number;count:number}>; open:(day:string) => void}) {
  const {bind,Frame} = createTip();
  const max = createMemo(() => Math.max(...[...props.days.values()].map(day => day.amount),1));
  const months = () => Array.from({length:12},(_,index) => `${props.year}-${String(index + 1).padStart(2,'0')}`);
  const shade = (value:number) => `color-mix(in srgb,var(--series-1) ${Math.round(25 + Math.sqrt(value / max()) * 75)}%,var(--surface))`;
  return <Frame>
    <div class={h.calendar} role="group" aria-label={props.year + '年の日別の支出'}>
      <span/><For each={Array.from({length:31},(_,index) => index + 1)}>{day => <span class={h.tick}>{day % 5 === 0 || day === 1 ? day : ''}</span>}</For>
      <For each={months()}>{month => <>
        <span class={h.tick}>{Number(month.slice(5))}月</span>
        <For each={Array.from({length:31},(_,index) => index + 1)}>{number => {
          const key = month + '-' + String(number).padStart(2,'0');
          const day = () => props.days.get(key);
          return <Show when={number <= monthDays(month)} fallback={<span/>}>
            <Show when={day()} fallback={<i/>}>{value =>
              <button type="button" style={{background:shade(value().amount)}} aria-label={`${key} ${yen(value().amount)}`}
                onClick={() => props.open(key)} {...bind(() => [key.replaceAll('-','/'),`${yen(value().amount)}　${value().count}件`])}/>}
            </Show>
          </Show>;
        }}</For>
      </>}</For>
    </div>
  </Frame>;
}
