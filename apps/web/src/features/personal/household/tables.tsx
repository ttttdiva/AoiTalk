import { createMemo, createSignal, For, Show } from 'solid-js';
import { SingleDateField } from '../../../DateField';
import { Icon } from '../../../Icon';
import { apiUrl } from '../../../platform';
import { idPart } from '../../docs/api';
import { base, type BoardStore } from './board';
import { categories, dayLabel, methods, recurringTotals, sorted, totals, yen, type Entry, type Recurring, type SortKey, type Source } from './stats';
import h from './household.module.css';

const number = (text:string) => {
  const value = Number(text.normalize('NFKC').replace(/[¥,円\s]/g,''));
  return text.trim() && Number.isFinite(value) && value >= 0 ? value : undefined;
};
const leaveOnEnter = (event:KeyboardEvent & {currentTarget:HTMLInputElement}) => {
  if (event.key === 'Enter' && !event.isComposing) event.currentTarget.blur();
};

/** 表の中でそのまま直せる文字。値が変わった時だけ保存する。 */
export function Cell(props:{label:string; value:string; save:(value:string) => void; required?:boolean; disabled?:boolean; placeholder?:string; list?:string}) {
  return <input class={h.cell} aria-label={props.label} value={props.value} disabled={props.disabled} placeholder={props.placeholder}
    autocomplete="off" title={props.value} onKeyDown={leaveOnEnter} onChange={event => {
      const next = event.currentTarget.value.trim();
      if (props.required && !next) event.currentTarget.value = props.value;
      else if (next !== props.value) props.save(next);
    }}/>;
}
/** 金額。読めない値は元の金額へ戻す。 */
export function Money(props:{label:string; value:number | null | undefined; save:(value:number) => void; disabled?:boolean; zero?:boolean; decimal?:boolean; placeholder?:string}) {
  const shown = () => props.value == null ? '' : props.value.toLocaleString('ja-JP',{maximumFractionDigits:1});
  return <input class={[h.cell,h.money]} aria-label={props.label} inputmode="decimal" value={shown()} disabled={props.disabled}
    placeholder={props.placeholder} autocomplete="off" onKeyDown={leaveOnEnter} onChange={event => {
      const next = number(event.currentTarget.value);
      if (next === undefined || (!props.zero && !next) || (!props.decimal && !Number.isSafeInteger(next))) event.currentTarget.value = shown();
      else if (next !== props.value) props.save(next);
      else event.currentTarget.value = shown();
    }}/>;
}
export function Pick(props:{label:string; value:string; options:readonly string[]; save:(value:string) => void; empty?:string; disabled?:boolean}) {
  const all = createMemo(() => !props.value || props.options.includes(props.value) ? props.options : [...props.options,props.value]);
  return <select class={h.cell} aria-label={props.label} disabled={props.disabled} value={props.value}
    onChange={event => {if (event.currentTarget.value !== props.value) props.save(event.currentTarget.value);}}>
    <Show when={props.empty !== undefined}><option value="" selected={!props.value}>{props.empty}</option></Show>
    <For each={all()}>{item => <option value={item} selected={item === props.value}>{item}</option>}</For>
  </select>;
}
function State(props:{store:BoardStore; id:string}) {
  const state = () => props.store.state(props.id);
  return <Show when={state().error}><p role="alert" class={h.failed}>保存できませんでした。{state().error}
    <button type="button" class="outline" onClick={() => state().retry?.()}>もう一度保存</button></p></Show>;
}

const heads:[SortKey,string][] = [['date','日付'],['title','内容'],['category','分類'],['merchant','店舗・購入先'],['payment_method','支払い方法'],['amount','金額']];

export function EntryTable(props:{store:BoardStore; rows:Entry[]; online:boolean; openDocs:(id:string) => void; today:string}) {
  const [sort,setSort] = createSignal<{key:SortKey;down:boolean}>({key:'date',down:true});
  const [limit,setLimit] = createSignal(50);
  const [opened,setOpened] = createSignal('');
  const [asking,setAsking] = createSignal('');
  const [draft,setDraft] = createSignal<Draft>();
  const rows = createMemo(() => sorted(props.rows,sort().key,sort().down));
  const sum = createMemo(() => totals(props.rows));
  const locked = (row:Entry) => !props.online || row.origin === 'statement';
  return <>
    <div class={h.tablehead}>
      <p><b>{sum().count}件</b>　支出 <b>{yen(sum().expense)}</b><Show when={sum().income}>　収入 <b>{yen(sum().income)}</b></Show></p>
      <button type="button" class="primary" disabled={!props.online || !!draft()}
        onClick={() => setDraft({title:'',date:props.today,category:'食費',merchant:'',payment_method:'',kind:'支出',key:crypto.randomUUID()})}>
        <Icon name="add"/>明細を追加</button>
    </div>
    <Show when={draft()}>{value => <DraftRow store={props.store} draft={value()} change={setDraft} online={props.online}/>}</Show>
    <table class={h.entries}>
      <thead><tr>
        <For each={heads}>{([key,label]) =>
          <th scope="col" data-col={key} aria-sort={sort().key !== key ? 'none' : sort().down ? 'descending' : 'ascending'}>
            <button type="button" onClick={() => setSort(now => ({key,down:now.key === key ? !now.down : key === 'date' || key === 'amount'}))}>
              {label}<span aria-hidden="true">{sort().key === key ? sort().down ? '▼' : '▲' : ''}</span></button>
          </th>}
        </For>
        <th scope="col" data-col="more"><span class={h.hidden}>操作</span></th>
      </tr></thead>
      <tbody>
        <For each={rows().slice(0,limit())} keyed={row => row.id}>{row => <>
          <tr data-busy={props.store.state(row().id).busy ? 'yes' : undefined} data-income={row().kind === '収入' ? 'yes' : undefined}>
            <td data-col="date"><SingleDateField class={h.date} label={dayLabel(row())} ariaLabel="日付" clearable={false} disabled={locked(row())}
              value={row().date_precision === '月' ? '' : row().date} onChange={date => {if (date) props.store.saveEntry(row(),{date});}}/></td>
            <td data-col="title"><Cell label="内容" required value={row().title} disabled={locked(row())}
              save={title => props.store.saveEntry(row(),{title})}/><Show when={row().item_type}><small>{row().item_type}</small></Show></td>
            <td data-col="category"><Pick label="分類" value={row().category} options={categories} disabled={locked(row())}
              save={category => props.store.saveEntry(row(),{category})}/></td>
            <td data-col="merchant"><Cell label="店舗・購入先" value={row().merchant} disabled={locked(row())}
              save={merchant => props.store.saveEntry(row(),{merchant})}/></td>
            <td data-col="payment_method"><Pick label="支払い方法" value={row().payment_method} options={methods} empty="—" disabled={locked(row())}
              save={payment_method => props.store.saveEntry(row(),{payment_method})}/></td>
            <td data-col="amount"><Show when={row().kind === '収入'}><small>収入</small></Show>
              <Money label="金額" value={row().amount} disabled={locked(row())} save={amount => props.store.saveEntry(row(),{amount})}/></td>
            <td data-col="more"><button type="button" class="icon" aria-label={`${row().title}の詳細`} aria-expanded={opened() === row().id ? 'true' : 'false'}
              onClick={() => {setOpened(opened() === row().id ? '' : row().id); setAsking('');}}><Icon name="more"/></button></td>
          </tr>
          <Show when={props.store.state(row().id).error}><tr class={h.detail}><td colspan={7}><State store={props.store} id={row().id}/></td></tr></Show>
          <Show when={opened() === row().id}><tr class={h.detail}><td colspan={7}>
            <Show when={row().origin !== 'statement'} fallback={<p>CSVかレシートの取り込みで確定した明細です。訂正は「取込明細」でできます。</p>}>
              <div class={h.actions}>
                <label>メモ<Cell label="メモ" value={row().memo} disabled={!props.online} placeholder="メモ" save={memo => props.store.saveEntry(row(),{memo})}/></label>
                <label>収支<Pick label="収支" value={row().kind} options={['支出','収入']} disabled={!props.online}
                  save={kind => props.store.saveEntry(row(),{kind:kind as '支出' | '収入'})}/></label>
                <Show when={row().related_node_id}>{id => <button type="button" class="outline" onClick={() => props.openDocs(id())}>
                  {row().origin === 'receipt' ? '領収書を開く' : '購入記録を開く'}</button>}</Show>
                <button type="button" class="outline" onClick={() => props.openDocs(row().id)}>Docsで開く</button>
                <For each={row().receipts ?? []}>{file => <a target="_blank" rel="noreferrer" href={apiUrl(base + '/attachments/' + idPart(file.id))}>{file.file_name}</a>}</For>
                <Show when={props.store.state(row().id).percent !== undefined}><small role="status">送信中… {props.store.state(row().id).percent}%</small></Show>
                <label class={h.file}><Icon name="paperclip"/>レシートを付ける<input type="file" disabled={!props.online} onChange={event => {
                  const file = event.currentTarget.files?.[0];
                  if (file) props.store.attach(row(),file);
                }}/></label>
                <button type="button" class="outline" disabled={!props.online}
                  onClick={() => asking() === row().id ? props.store.removeEntry(row()) : setAsking(row().id)}>
                  <Icon name="remove"/>{asking() === row().id ? 'この明細を消す' : '消す'}</button>
              </div>
            </Show>
          </td></tr></Show>
        </>}</For>
      </tbody>
    </table>
    <Show when={!rows().length}><p class={h.none}>条件に合う明細はありません。</p></Show>
    <Show when={rows().length > limit()}>
      <button type="button" class="outline" onClick={() => setLimit(value => value + 100)}>さらに表示（残り{rows().length - limit()}件）</button>
    </Show>
  </>;
}

type Draft = {title:string; date:string; amount?:number; category:string; merchant:string; payment_method:string; kind:'支出' | '収入'; key:string};
function DraftRow(props:{store:BoardStore; draft:Draft; change:(draft?:Draft) => void; online:boolean}) {
  const put = (value:Partial<Draft>) => props.change({...props.draft,...value});
  const ready = () => !!props.draft.title && !!props.draft.amount && !!props.draft.date;
  return <div class={h.draft} role="group" aria-label="新しい明細">
    <SingleDateField label="日付" clearable={false} value={props.draft.date} onChange={date => put({date})}/>
    <input aria-label="新しい明細の内容" placeholder="内容" value={props.draft.title} onInput={event => put({title:event.currentTarget.value})}/>
    <Money label="新しい明細の金額" placeholder="金額" value={props.draft.amount} save={amount => put({amount})}/>
    <Pick label="新しい明細の収支" value={props.draft.kind} options={['支出','収入']} save={kind => put({kind:kind as Draft['kind']})}/>
    <Pick label="新しい明細の分類" value={props.draft.category} options={categories} save={category => put({category})}/>
    <input aria-label="新しい明細の店舗" placeholder="店舗・購入先" value={props.draft.merchant} onInput={event => put({merchant:event.currentTarget.value})}/>
    <Pick label="新しい明細の支払い方法" value={props.draft.payment_method} options={methods} empty="支払い方法" save={payment_method => put({payment_method})}/>
    <button type="button" class="primary" disabled={!ready() || !props.online || props.store.state('new').busy} onClick={() => {
      const {key,amount,...values} = props.draft;
      const clear = props.change;
      props.store.addEntry({...values,amount:amount!,memo:'',dedupe_key:key},() => clear(undefined));
    }}>追加</button>
    <button type="button" class="icon" aria-label="追加をやめる" onClick={() => props.change(undefined)}><Icon name="close"/></button>
    <Show when={props.store.state('new').error}><p role="alert">{props.store.state('new').error}</p></Show>
  </div>;
}

export function RecurringTable(props:{store:BoardStore; items:Recurring[]; online:boolean; openDocs:(id:string) => void}) {
  const sum = createMemo(() => recurringTotals(props.items));
  const [name,setName] = createSignal('');
  const [monthly,setMonthly] = createSignal<number>();
  return <>
    <table class={h.recurring}>
      <thead><tr><th scope="col" data-col="name">サービス・支払先</th><th scope="col" data-col="monthly">月額</th><th scope="col" data-col="yearly">年額換算</th>
        <th scope="col" data-col="next">次回請求日</th><th scope="col" data-col="method">支払い方法</th><th scope="col" data-col="status">状態</th><th scope="col" data-col="note">備考</th></tr></thead>
      <For each={sum().groups} keyed={row => row.name}>{group => <tbody>
        <tr class={h.group}><th scope="rowgroup">{group().name}</th><td>{yen(group().monthly)}</td><td>{yen(group().monthly * 12)}</td><td colspan={4}/></tr>
        <For each={group().items} keyed={row => row.id}>{row => {
          const fixed = () => !props.online || row().kind === 'contract';
          return <>
            <tr data-ended={row().status === '解約済み' ? 'yes' : undefined} data-busy={props.store.state(row().id).busy ? 'yes' : undefined}>
              <td data-col="name"><Cell label="サービス・支払先" required value={row().name} disabled={fixed()} save={name => props.store.saveRecurring(row(),{name})}/></td>
              <td data-col="monthly"><Money label="月額" zero decimal value={row().monthly} disabled={fixed()} save={monthly => props.store.saveRecurring(row(),{monthly})}/></td>
              <td data-col="yearly">{row().monthly == null ? '—' : yen(row().monthly! * 12)}</td>
              <td data-col="next"><SingleDateField class={h.date} label="未記入" ariaLabel="次回請求日" value={row().next_on ?? ''} disabled={fixed()}
                onChange={next_on => props.store.saveRecurring(row(),{next_on:next_on || null})}/></td>
              <td data-col="method"><Pick label="支払い方法" value={row().payment_method ?? ''} options={methods} empty="—" disabled={fixed()}
                save={payment_method => props.store.saveRecurring(row(),{payment_method})}/></td>
              <td data-col="status"><Pick label="状態" value={row().status} options={['利用中','解約済み']} disabled={fixed()}
                save={status => props.store.saveRecurring(row(),{status:status as Recurring['status']})}/></td>
              <td data-col="note"><Cell label="備考" value={[row().contract,row().condition].filter(Boolean).join('　')} disabled={fixed()} placeholder="—"
                save={condition => props.store.saveRecurring(row(),{contract:'',condition})}/></td>
            </tr>
            <Show when={props.store.state(row().id).error}><tr class={h.detail}><td colspan={7}><State store={props.store} id={row().id}/></td></tr></Show>
          </>;
        }}</For>
      </tbody>}</For>
      <tfoot><tr><th scope="row">合計</th><td>{yen(sum().monthly)}</td><td>{yen(sum().yearly)}</td><td colspan={4}/></tr></tfoot>
    </table>
    <div class={h.draft} role="group" aria-label="定期支出を追加">
      <input aria-label="追加する定期支出の名前" placeholder="サービス・支払先" value={name()} onInput={event => setName(event.currentTarget.value)}/>
      <Money label="追加する定期支出の月額" placeholder="月額" zero decimal value={monthly()} save={setMonthly}/>
      <button type="button" class="primary" disabled={!props.online || !name().trim() || monthly() === undefined || props.store.state('recurring').busy}
        onClick={() => props.store.saveRecurring(undefined,{name:name().trim(),monthly:monthly()!},() => {setName(''); setMonthly(undefined);})}>定期支出を追加</button>
      <Show when={props.store.state('recurring').error}><p role="alert">{props.store.state('recurring').error}</p></Show>
    </div>
  </>;
}

/** 日付か金額が無くて明細にできない記録。足りない所を入れると明細になる。 */
export function Missing(props:{store:BoardStore; items:Source[]; online:boolean; openDocs:(id:string) => void}) {
  return <table class={h.missing}>
    <thead><tr><th scope="col">記録</th><th scope="col" data-col="date">日付</th><th scope="col" data-col="amount">金額</th><th scope="col" data-col="more"><span class={h.hidden}>原本</span></th></tr></thead>
    <tbody><For each={props.items} keyed={row => row.id}>{row => {
      const [date,setDate] = createSignal(() => row().date ?? '');
      const [amount,setAmount] = createSignal<number | undefined>(() => row().amount ?? undefined);
      const save = (day:string,value:number | undefined) => {
        if (day && value) props.store.addEntry({title:row().title,date:day,amount:value,kind:'支出',category:row().category,merchant:row().merchant ?? '',
          payment_method:row().payment_method ?? '',memo:'',related_node_id:row().id,dedupe_key:'source:' + row().id},() => {},row());
      };
      return <>
        <tr data-busy={props.store.state(row().id).busy ? 'yes' : undefined}>
          <th scope="row">{row().title}<small>{[row().group,row().item_type].filter(Boolean).join('　')}</small></th>
          <td data-col="date"><SingleDateField class={h.date} label="日付を入れる" ariaLabel={row().title + 'の日付'} value={date()} disabled={!props.online}
            onChange={day => {setDate(day); save(day,amount());}}/></td>
          <td data-col="amount"><Money label={row().title + 'の金額'} value={amount()} placeholder={row().raw_amount || '金額を入れる'} disabled={!props.online}
            save={value => {setAmount(value); save(date(),value);}}/></td>
          <td data-col="more"><button type="button" class="icon" aria-label={row().title + 'の原本を開く'} onClick={() => props.openDocs(row().id)}><Icon name="external"/></button></td>
        </tr>
        <Show when={props.store.state(row().id).error}><tr class={h.detail}><td colspan={4}><State store={props.store} id={row().id}/></td></tr></Show>
      </>;
    }}</For></tbody>
  </table>;
}
