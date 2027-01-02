import { createMemo, createSignal, For, Show } from 'solid-js';
import type { Owner } from '../Owner';
import { createBoard } from './board';
import { Calendar, CashFlow, Heat, Panel, Ranking, StackedBars } from './charts';
import { EntryTable, Missing, Money, Pick, RecurringTable } from './tables';
import {
  belongings, busiestYear, byWeekday, categories, compare, daily, dayLabel, everything, group, hue, latestMonth, months, noMethod,
  pick, recurringTotals, shopName, timeline, top, totals, unitOf, years, yen, type Board, type Entry, type Filter,
} from './stats';
import h from './household.module.css';

const periodName = (period:string) => period === 'all' ? '全期間' : period.length === 4 ? period + '年' : `${period.slice(0,4)}年${Number(period.slice(5))}月`;
const percent = (now:number,before:number) => before ? `${now >= before ? '+' : ''}${Math.round((now - before) / before * 100)}%` : '';

/** 家計簿のトップ。統計・明細・定期支出・持ち物・足りない記録を1枚に並べる。 */
export function Household(props:Owner) {
  const store = createBoard(() => props.ctx.online);
  return <div class={h.root}>
    <Show when={store.error()}><p role="alert">家計簿を読み込めませんでした。{store.error()}
      <button type="button" class="outline" onClick={() => void store.load()}>再試行</button></p></Show>
    <Show when={store.board()} fallback={<Show when={store.loading()}><p role="status" class="muted">家計簿を読み込み中…</p></Show>}>{board =>
      <View ctx={props.ctx} store={store} board={board()}/>}</Show>
  </div>;
}

function View(props:Owner & {store:ReturnType<typeof createBoard>; board:Board}) {
  const [filter,setFilter] = createSignal<Filter>(everything);
  const put = (value:Partial<Filter>) => setFilter(now => ({...now,...value}));
  const toggle = (key:'category' | 'method' | 'query',value:string) => put({[key]:filter()[key] === value ? '' : value});
  const all = () => props.board.entries;
  const rows = createMemo(() => pick(all(),filter()));
  // 推移と比較は期間を外した明細を使い、ほかの絞り込みは同じようにかける。
  const anytime = createMemo(() => pick(all(),{...filter(),period:'all'}));
  const sum = createMemo(() => totals(rows()));
  const fixed = createMemo(() => recurringTotals(props.board.recurring));
  const line = createMemo(() => timeline(rows(),filter().period));
  const trend = createMemo(() => months(anytime(),24));
  const base = createMemo(() => filter().period.length === 7 ? filter().period : latestMonth(anytime()));
  const comparison = createMemo(() => compare(anytime(),base()));
  const byCategory = createMemo(() => group(rows(),row => row.category));
  const byShop = createMemo(() => top(group(rows(),row => shopName(row.merchant)),9));
  const byMethod = createMemo(() => group(rows(),row => row.payment_method || noMethod));
  const largest = createMemo(() => [...rows()].filter(row => row.kind !== '収入').sort((a,b) => b.amount - a.amount).slice(0,8));
  const calendarYear = createMemo(() => filter().period === 'all' ? busiestYear(anytime()) : filter().period.slice(0,4));
  const days = createMemo(() => daily(anytime(),calendarYear()));
  const weekday = createMemo(() => byWeekday(rows()));
  const owned = createMemo(() => belongings(props.board.sources));
  const missing = createMemo(() => props.board.sources.filter(row => row.state === 'missing'));
  const twins = createMemo(() => props.board.sources.filter(row => row.state === 'duplicate'));
  const usedMonths = createMemo(() => filter().period === 'all' ? [] :
    [...new Set(all().filter(row => row.date.startsWith(filter().period.slice(0,4))).map(row => row.date.slice(0,7)))].sort());
  const usedMethods = createMemo(() => group(all(),row => row.payment_method || noMethod).map(row => row.key));
  const filtered = () => filter().query || filter().category || filter().method || filter().kind || filter().period !== 'all';
  const docs = (id:string) => props.ctx.navigate('docs',id);
  const monthly = (kind:string) => filter().kind === '収入' ? `${kind}（収入は含みません）` : undefined;
  const dayOnly = () => rows().some(row => row.date_precision === '月') ? '日まで分かる明細だけ' : undefined;

  return <>
    <div class={h.toolbar}>
      <div class={h.periods} role="group" aria-label="期間">
        <For each={['all',...years(all())]}>{key =>
          <button type="button" aria-pressed={(key === 'all' ? filter().period === 'all' : filter().period.startsWith(key)) ? 'true' : 'false'}
            onClick={() => put({period:key})}>{periodName(key)}</button>}</For>
      </div>
      <div class={h.filters}>
        <input type="search" aria-label="明細を検索" placeholder="内容・店舗・メモで検索" value={filter().query} onInput={event => put({query:event.currentTarget.value})}/>
        <Pick label="分類で絞り込み" value={filter().category} options={categories} empty="すべての分類" save={category => put({category})}/>
        <Pick label="支払い方法で絞り込み" value={filter().method} options={usedMethods()} empty="すべての支払い方法" save={method => put({method})}/>
        <button type="button" class="outline" disabled={!filtered()} onClick={() => setFilter(everything)}>絞り込みを解除</button>
      </div>
      {/* 月の行は年を選んでいない時も場所を取り、選んでも下の図を動かさない。 */}
      <div class={h.periods} data-months role="group" aria-label="月">
        <Show when={filter().period !== 'all'} fallback={<small>年を選ぶと、月でも絞れます</small>}>
          <For each={usedMonths()}>{key => <button type="button" aria-pressed={filter().period === key ? 'true' : 'false'}
            onClick={() => put({period:filter().period === key ? key.slice(0,4) : key})}>{Number(key.slice(5))}月</button>}</For>
        </Show>
      </div>
    </div>

    <dl class={h.tiles}>
      <div><dt>支出（{periodName(filter().period)}）</dt><dd>{yen(sum().expense)}</dd></div>
      <div><dt>収入</dt><dd>{sum().income ? yen(sum().income) : <span class={h.absent}>記録なし</span>}</dd></div>
      <div><dt>収支</dt><dd>{sum().income ? yen(sum().balance) : <span class={h.absent}>収入の記録が必要</span>}</dd></div>
      <div><dt>明細</dt><dd>{rows().length.toLocaleString('ja-JP')}<small>件</small></dd></div>
      <div><dt>定期支出の見込み（月）</dt><dd>{yen(fixed().monthly)}</dd></div>
      <div><dt>定期支出の見込み（年）</dt><dd>{yen(fixed().yearly)}</dd></div>
    </dl>

    <Show when={sum().expense || sum().income} fallback={<p class={h.none}>条件に合う明細はありません。</p>}>
      <div class={h.grid}>
        <Panel title={{year:'年別の支出',month:'月別の支出',day:'日別の支出'}[line().unit]} wide="two"
          note={[monthly('支出'),line().undated ? `ほかに日が分からない支出 ${yen(line().undated)}` : ''].filter(Boolean).join('　') || undefined}>
          <StackedBars buckets={line().buckets} label="支出の推移" open={line().unit === 'day' ? undefined : period => put({period})}/>
        </Panel>
        <Panel title="分類別の支出">
          <Ranking slices={byCategory()} total={sum().expense} color={hue} picked={filter().category} open={key => toggle('category',key)}/>
        </Panel>
        <Panel title="月別の収支" wide="two" note={trend().length ? `${trend()[0]!.key.replace('-','/')}〜${trend().at(-1)!.key.replace('-','/')}` : undefined}>
          <CashFlow buckets={trend()} open={period => put({period})}/>
        </Panel>
        <Panel title="前月・前年同月との比較" note={base() ? periodName(base()) : undefined}>
          <Compare rows={comparison()}/>
        </Panel>
        <Panel title={unitOf(filter().period) === 'year' ? '分類と年' : '分類と月'} wide="two" note="単位は円。濃いほど大きい">
          <Heat buckets={unitOf(filter().period) === 'day' ? timeline(pick(all(),{...filter(),period:filter().period.slice(0,4)}),filter().period.slice(0,4)).buckets : line().buckets}/>
        </Panel>
        <Panel title="店舗・サービス別の支出">
          <Ranking slices={byShop()} total={sum().expense} picked={filter().query} open={key => key === '店舗の記録なし' ? undefined : toggle('query',key)}/>
        </Panel>
        <Panel title="日別の支出カレンダー" wide="two" note={[calendarYear() && calendarYear() + '年','日まで分かる明細だけ'].filter(Boolean).join('　')}>
          <Calendar year={calendarYear() || props.board.today.slice(0,4)} days={days()} open={day => put({period:day.slice(0,7)})}/>
        </Panel>
        <Panel title="曜日別の支出" note={dayOnly()}>
          <Ranking slices={weekday()} total={weekday().reduce((total,row) => total + row.amount,0)}/>
        </Panel>
        <Panel title="大きな買い物"><Largest rows={largest()} open={docs}/></Panel>
        <Panel title="支払い方法別の支出">
          <Ranking slices={byMethod()} total={sum().expense} picked={filter().method} open={key => toggle('method',key)}/>
        </Panel>
        <Panel title="定期支出の内訳" note="1か月の見込み">
          <Ranking total={fixed().monthly} slices={top(props.board.recurring.filter(row => row.status === '利用中' && row.monthly)
            .map(row => ({key:row.name,amount:row.monthly!,count:1})).sort((a,b) => b.amount - a.amount),9)}/>
        </Panel>
      </div>
    </Show>

    <section class={h.block} aria-label="明細">
      <h2>明細</h2>
      <EntryTable store={props.store} rows={rows()} online={props.ctx.online} openDocs={docs} today={props.board.today}/>
    </section>

    <section class={h.block} aria-label="定期支出">
      <h2>固定費・サブスク</h2>
      <p class="muted">毎月の見込みです。上の支出の合計には入っていません。</p>
      <RecurringTable store={props.store} items={props.board.recurring} online={props.ctx.online} openDocs={docs}/>
    </section>

    <Show when={owned().length}><section class={h.block} aria-label="PC構成と家電">
      <h2>PC構成と家電</h2>
      <div class={h.owned}><For each={owned()}>{set =>
        <Panel title={set.name} note={`${set.items.length}点${set.unpriced ? `（うち${set.unpriced}点は金額なし）` : ''}`} aside={<b class={h.total}>{yen(set.total)}</b>}>
          <table class={h.parts}><tbody><For each={set.items}>{item => <tr>
            <th scope="row"><button type="button" onClick={() => docs(item.id)}>{item.title}</button>
              <small>{[item.item_type,(item.quantity ?? 1) > 1 ? `${item.quantity}個` : '',dayLabel(item)].filter(Boolean).join('　')}</small></th>
            <td><span>{item.amount ? yen(item.amount) : item.raw_amount || '—'}</span>
              <i style={{width:(item.amount ?? 0) / Math.max(set.items[0]?.amount ?? 1,1) * 100 + '%'}}/></td>
          </tr>}</For></tbody></table>
        </Panel>}</For></div>
    </section></Show>

    <section class={h.block} aria-label="足りない記録">
      <h2>足りない記録</h2>
      <Lacking board={props.board} missing={missing().length} navigate={sub => props.ctx.navigate('personal','finance',sub)}/>
      <Show when={missing().length}><Missing store={props.store} items={missing()} online={props.ctx.online} openDocs={docs}/></Show>
      <Show when={twins().length}><details><summary>同じ買い物としてまとめた記録　{twins().length}件</summary>
        <ul class={h.twins}><For each={twins()}>{row => {
          const kept = () => all().find(item => item.id === row.entry_id) ?? props.board.sources.find(item => item.id === row.duplicate_of);
          return <li><button type="button" onClick={() => docs(row.id)}>{row.title}</button>
            <small>{[row.group,row.date && dayLabel(row)].filter(Boolean).join('　')}　→　{kept()?.title}{kept()?.date ? `（${dayLabel(kept()!)}）` : ''}</small></li>;
        }}</For></ul></details></Show>
    </section>

    <Budgets store={props.store} board={props.board} month={base()} online={props.ctx.online}/>
  </>;
}

function Compare(props:{rows:ReturnType<typeof compare>}) {
  const max = createMemo(() => Math.max(...props.rows.map(row => row.expense),1));
  return <ul class={h.compare}><For each={props.rows}>{(row,index) => <li>
    <span>{row.name}<small>{row.month.replace('-','/')}</small></span><b>{yen(row.expense)}</b>
    <span class={h.track}><i style={{width:row.expense / max() * 100 + '%',background:index() ? 'var(--series-rest)' : 'var(--series-1)'}}/></span>
    <small>{index() ? percent(props.rows[0]!.expense,row.expense) ? `これより${percent(props.rows[0]!.expense,row.expense)}` : '記録なし' : `${row.count}件`}</small>
  </li>}</For></ul>;
}

function Largest(props:{rows:Entry[]; open:(id:string) => void}) {
  return <ol class={h.largest}><For each={props.rows}>{row => <li>
    <button type="button" onClick={() => props.open(row.related_node_id ?? row.id)} disabled={row.origin === 'statement'}>
      <span class={h.name}>{row.title}</span><b>{yen(row.amount)}</b>
      <small>{[dayLabel(row),row.item_type || row.category,row.merchant && shopName(row.merchant)].filter(Boolean).join('　')}</small>
    </button>
  </li>}</For></ol>;
}

/** 空の図は並べず、何が無いかと入れる場所だけを出す。 */
function Lacking(props:{board:Board; missing:number; navigate:(sub:string) => void}) {
  const count = (test:(row:Entry) => boolean) => props.board.entries.filter(test).length;
  const lines = createMemo(() => {
    const active = props.board.recurring.filter(row => row.status === '利用中');
    const noNext = active.filter(row => row.monthly && !row.next_on).length;
    const noPayment = count(row => row.kind !== '収入' && !row.payment_method);
    return [
      !count(row => row.kind === '収入') && {text:'収入が1件もありません。銀行やカードのCSVを取り込むか、明細の追加で「収入」を選ぶと、収支が出ます。',go:'import',label:'CSVを取り込む'},
      {text:'口座の残高と資産は、まだどこにも記録がありません。'},
      props.missing > 0 && {text:`日付か金額が無い購入記録が${props.missing}件あります。下の表で入れると明細に入ります。`},
      noNext > 0 && {text:`次回請求日が無い定期支出が${noNext}件あります。「固定費・サブスク」の表で入れられます。`},
      noPayment > 0 && {text:`支払い方法が無い明細が${noPayment}件あります。明細の表で選べます。`},
    ].filter(row => !!row) as {text:string;go?:string;label?:string}[];
  });
  return <ul class={h.lacking}><For each={lines()}>{row => <li>{row.text}
    <Show when={row.go}><button type="button" class="outline" onClick={() => props.navigate(row.go!)}>{row.label}</button></Show></li>}</For></ul>;
}

function Budgets(props:{store:ReturnType<typeof createBoard>; board:Board; month:string; online:boolean}) {
  const [category,setCategory] = createSignal('全体');
  const budgets = createMemo(() => {
    const found = new Map<string,Board['budgets'][number]>();
    for (const row of props.board.budgets) if (row.month === 'default' && row.amount) found.set(row.category,row);
    for (const row of props.board.budgets) if (row.month === props.month) found.set(row.category,row);
    return [...found.values()].filter(row => row.amount);
  });
  const spent = (name:string) => props.board.entries.filter(row => row.kind !== '収入' && row.date.startsWith(props.month || '-')
    && (name === '全体' || row.category === name)).reduce((sum,row) => sum + row.amount,0);
  return <section class={h.block} aria-label="予算">
    <h2>予算<Show when={props.month}><small>{periodName(props.month)}</small></Show></h2>
    <Show when={budgets().length}><ul class={h.compare}><For each={budgets()}>{row => <li>
      <span>{row.category}</span><b>{yen(spent(row.category))} / {yen(row.amount)}</b>
      <span class={h.track}><i style={{width:Math.min(spent(row.category) / row.amount,1) * 100 + '%',background:spent(row.category) > row.amount ? 'var(--destructive)' : 'var(--series-1)'}}/></span>
      <small>{spent(row.category) > row.amount ? `${yen(spent(row.category) - row.amount)} 超過` : `残り ${yen(row.amount - spent(row.category))}`}</small>
    </li>}</For></ul></Show>
    <div class={h.draft} role="group" aria-label="予算を決める">
      <Pick label="予算の分類" value={category()} options={['全体',...categories.filter(name => name !== '給与・収入')]} save={setCategory}/>
      <Money label="毎月の予算" zero placeholder="毎月の予算（円）" disabled={!props.online}
        value={props.board.budgets.find(row => row.month === 'default' && row.category === category())?.amount || undefined}
        save={amount => props.store.saveBudget(category(),amount)}/>
      <Show when={props.store.state('budget').error}><p role="alert">{props.store.state('budget').error}</p></Show>
    </div>
  </section>;
}
