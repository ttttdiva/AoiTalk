import type { components } from '../../../openapi';

/** 家計簿の計算。統計と表は必ず同じ明細の配列をここへ渡し、合計がずれないようにする。 */
type Schema = components['schemas'];
export type Board = Schema['LedgerDashboard'];
export type Entry = Schema['LedgerDashboardEntry'];
export type Source = Schema['LedgerSourceRecord'];
export type Recurring = Schema['LedgerRecurringCost'];

export const categories = ['家電・家具・PC','食費','医療・健康','趣味・娯楽','旅行・イベント','住居・光熱','通信','交通費',
  '日用品','交際費','衣服・美容','教育・書籍','給与・収入','その他'];
export const methods = ['現金','クレジットカード','電子マネー','QR決済','口座振替','その他'];
/** 色は分類に固定する。絞り込みで並びが変わっても同じ分類は同じ色のまま。 */
export const hue = (category:string) => {
  const index = categories.indexOf(category);
  return `var(--series-${index >= 0 && index < 8 ? index + 1 : 'rest'})`;
};

export const yen = (value:number) => '¥' + Math.round(value).toLocaleString('ja-JP');
/** 軸や狭い場所で使う短い金額。 */
export const shortYen = (value:number) => value >= 10_000
  ? '¥' + (value / 10_000).toLocaleString('ja-JP',{maximumFractionDigits:value >= 1_000_000 ? 0 : 1}) + '万' : yen(value);

/** all / 2025 / 2025-07 */
export type Period = string;
export type Filter = {period:Period; query:string; category:string; method:string; kind:string};
export const everything:Filter = {period:'all',query:'',category:'',method:'',kind:''};
const fold = (text:string) => text.normalize('NFKC').toLocaleLowerCase();
export const noMethod = '未記入';

/** 「まいばすけっと 日本橋店」と「まいばすけっと」を同じ店として数える。 */
export const shopName = (merchant:string) => merchant.trim().replace(/[\s　]+\S*店$/,'') || '店舗の記録なし';

export function pick(entries:readonly Entry[], filter:Filter) {
  const words = fold(filter.query).split(/[\s　]+/).filter(Boolean);
  return entries.filter(row => (filter.period === 'all' || row.date.startsWith(filter.period))
    && (!filter.category || row.category === filter.category)
    && (!filter.method || (row.payment_method || noMethod) === filter.method)
    && (!filter.kind || row.kind === filter.kind)
    && words.every(word => fold([row.title,row.merchant,row.category,row.item_type,row.payment_method,row.memo].join(' ')).includes(word)));
}

export function totals(entries:readonly Entry[]) {
  let income = 0, expense = 0;
  for (const row of entries) if (row.kind === '収入') income += row.amount; else expense += row.amount;
  return {income,expense,balance:income - expense,count:entries.length};
}

export type Slice = {key:string; amount:number; count:number};
export function group(entries:readonly Entry[], key:(row:Entry) => string):Slice[] {
  const found = new Map<string,Slice>();
  for (const row of entries) {
    if (row.kind === '収入') continue;
    const name = key(row), slice = found.get(name) ?? {key:name,amount:0,count:0};
    slice.amount += row.amount;
    slice.count++;
    found.set(name,slice);
  }
  return [...found.values()].sort((a,b) => b.amount - a.amount || (a.key < b.key ? -1 : 1));
}
/** 多すぎる行は「ほか」へまとめる。合計は変わらない。 */
export function top(slices:readonly Slice[], limit:number):Slice[] {
  if (slices.length <= limit) return [...slices];
  const rest = slices.slice(limit - 1);
  return [...slices.slice(0,limit - 1),{key:`ほか${rest.length}件`,
    amount:rest.reduce((sum,row) => sum + row.amount,0),count:rest.reduce((sum,row) => sum + row.count,0)}];
}

const pad = (value:number) => String(value).padStart(2,'0');
export const shiftMonth = (month:string, by:number) => {
  const total = Number(month.slice(0,4)) * 12 + Number(month.slice(5,7)) - 1 + by;
  return `${Math.floor(total / 12)}-${pad(total % 12 + 1)}`;
};
export const monthDays = (month:string) => new Date(Number(month.slice(0,4)),Number(month.slice(5,7)),0).getDate();

export type Bucket = {key:string; label:string; income:number; expense:number; parts:Record<string,number>};
export type Unit = 'year' | 'month' | 'day';
export const unitOf = (period:Period):Unit => period === 'all' ? 'year' : period.length === 4 ? 'month' : 'day';
/** 期間を年・月・日の棒に分ける。月までしか分からない明細は日の棒へ入れず、別に金額を返す。 */
export function timeline(entries:readonly Entry[], period:Period) {
  const unit = unitOf(period);
  let keys:string[] = [];
  if (unit === 'month') keys = Array.from({length:12},(_,index) => `${period}-${pad(index + 1)}`);
  else if (unit === 'day') keys = Array.from({length:monthDays(period)},(_,index) => `${period}-${pad(index + 1)}`);
  else {
    const years = entries.map(row => Number(row.date.slice(0,4)));
    if (years.length) for (let year = Math.min(...years); year <= Math.max(...years); year++) keys.push(String(year));
  }
  const label = (key:string) => unit === 'year' ? key : String(Number(key.slice(-2))) + (unit === 'month' ? '月' : '');
  const buckets = new Map<string,Bucket>(keys.map(key => [key,{key,label:label(key),income:0,expense:0,parts:{}}]));
  let undated = 0;
  for (const row of entries) {
    if (unit === 'day' && row.date_precision === '月') {
      if (row.kind !== '収入') undated += row.amount;
      continue;
    }
    const bucket = buckets.get(row.date.slice(0,unit === 'year' ? 4 : unit === 'month' ? 7 : 10));
    if (!bucket) continue;
    if (row.kind === '収入') bucket.income += row.amount;
    else {
      bucket.expense += row.amount;
      bucket.parts[row.category] = (bucket.parts[row.category] ?? 0) + row.amount;
    }
  }
  return {unit,buckets:[...buckets.values()],undated};
}

/** 最後に記録がある月までの連続した月。 */
export function months(entries:readonly Entry[], count:number):Bucket[] {
  const last = latestMonth(entries);
  if (!last) return [];
  const rows = Array.from({length:count},(_,index) => {
    const key = shiftMonth(last,index - count + 1);
    return {key,label:key.slice(2).replace('-','/'),...totals(entries.filter(row => row.date.startsWith(key))),parts:{}};
  });
  return rows;
}
export const latestMonth = (entries:readonly Entry[]) =>
  entries.reduce((last,row) => row.date.slice(0,7) > last ? row.date.slice(0,7) : last,'');
export const years = (entries:readonly Entry[]) => [...new Set(entries.map(row => row.date.slice(0,4)))].sort().reverse();

/** 1日ごとの支出。日まで分かる明細だけを使う。 */
export function daily(entries:readonly Entry[], year:string) {
  const days = new Map<string,{amount:number;count:number}>();
  for (const row of entries) {
    if (row.kind === '収入' || row.date_precision === '月' || !row.date.startsWith(year)) continue;
    const day = days.get(row.date) ?? {amount:0,count:0};
    day.amount += row.amount;
    day.count++;
    days.set(row.date,day);
  }
  return days;
}
/** 日まで分かる明細がいちばん多い年。 */
export function busiestYear(entries:readonly Entry[]) {
  const counts = new Map<string,number>();
  for (const row of entries) if (row.date_precision !== '月') counts.set(row.date.slice(0,4),(counts.get(row.date.slice(0,4)) ?? 0) + 1);
  return [...counts].sort((a,b) => b[1] - a[1] || (a[0] < b[0] ? 1 : -1))[0]?.[0] ?? '';
}
const weekdays = ['月','火','水','木','金','土','日'];
export function byWeekday(entries:readonly Entry[]):Slice[] {
  const slices = weekdays.map(key => ({key,amount:0,count:0}));
  for (const row of entries) {
    if (row.kind === '収入' || row.date_precision === '月') continue;
    const slice = slices[(new Date(row.date + 'T12:00').getDay() + 6) % 7]!;
    slice.amount += row.amount;
    slice.count++;
  }
  return slices;
}

/** 前月・前年同月との比較。基準は選んだ月、なければ最後に記録がある月。 */
export function compare(entries:readonly Entry[], month:string) {
  return ([['当月',month],['前月',shiftMonth(month,-1)],['前年同月',shiftMonth(month,-12)]] as const).map(([name,key]) =>
    ({name,month:key,...totals(entries.filter(row => row.date.startsWith(key)))}));
}

export function recurringTotals(items:readonly Recurring[]) {
  const active = items.filter(item => item.status === '利用中');
  const monthly = active.reduce((sum,item) => sum + (item.monthly ?? 0),0);
  return {monthly,yearly:monthly * 12,count:active.filter(item => item.monthly).length,
    groups:[...new Set(items.map(item => item.group))].map(name => ({name,
      items:items.filter(item => item.group === name),
      monthly:active.filter(item => item.group === name).reduce((sum,item) => sum + (item.monthly ?? 0),0)}))
      .sort((a,b) => b.monthly - a.monthly)};
}

export type Belongings = {name:string; items:Source[]; total:number; unpriced:number};
/** PC構成・周辺機器・家電の持ち物。同じ品が別の構成にもある時は、それぞれの構成の値段に入れる。 */
export function belongings(sources:readonly Source[]):Belongings[] {
  const purchases = sources.filter(row => row.kind === 'purchase');
  return [...new Set(purchases.map(row => row.group || '購入品'))].map(name => {
    const items = purchases.filter(row => (row.group || '購入品') === name).sort((a,b) => (b.amount ?? 0) - (a.amount ?? 0));
    return {name,items,total:items.reduce((sum,row) => sum + (row.amount ?? 0),0),unpriced:items.filter(row => !row.amount).length};
  }).sort((a,b) => Number(!a.name.startsWith('現在')) - Number(!b.name.startsWith('現在')) || b.total - a.total);
}

export type SortKey = 'date' | 'title' | 'category' | 'merchant' | 'payment_method' | 'amount';
export function sorted(entries:readonly Entry[], key:SortKey, down:boolean) {
  const compareText = new Intl.Collator('ja').compare, sign = down ? -1 : 1;
  return [...entries].sort((a,b) => sign * (key === 'amount' ? a.amount - b.amount : key === 'date'
    ? (a.date < b.date ? -1 : a.date > b.date ? 1 : 0) : compareText(a[key],b[key])) || (a.date < b.date ? 1 : -1));
}
export const dayLabel = (row:{date?:string|null; date_precision?:string}) => !row.date ? '' : row.date_precision === '月'
  ? row.date.slice(0,7).replace('-','/') : row.date.replaceAll('-','/');
