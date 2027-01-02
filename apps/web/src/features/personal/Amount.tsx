import { Show } from 'solid-js';
import { SingleDateField } from '../../DateField';
import { ApiError } from '../../platform';
import { field, required } from './Owner';
import s from './personal.module.css';

export const base = '/api/personal-finance';
export function amount(value: number, currency: string) {
  if (!Number.isSafeInteger(value)) return '金額を確認してください';
  return currency === 'JPY' ? `¥${value.toLocaleString('ja-JP')}`
    : `${value.toLocaleString('ja-JP')} ${currency}（最小単位）`;
}
export function readRow(data: FormData) {
  const amount_minor = Number(required(data,'amount'));
  const kind = required(data, 'kind');
  const currency = required(data,'currency').toUpperCase();
  if (!Number.isSafeInteger(amount_minor) || amount_minor <= 0 || !/^[A-Z]{3}$/.test(currency)
    || !['income','expense'].includes(kind)) throw new ApiError(400,'区分・通貨・金額を確認してください。');
  return {
    occurred_on:required(data,'date'), kind, amount_minor, currency, account_alias:required(data,'account'),
    category:field(data,'category') || null, description:field(data,'description') || null, memo:field(data,'memo') || null,
  };
}

export function RowInput(props: {row: Record<string, unknown>; short?: boolean}) {
  const value = (key: string) => String(props.row[key] ?? '');
  return <div class={s.columns}>
    <label>取引日<SingleDateField label="取引日" required name="date" defaultValue={value('occurred_on')} /></label>
    <label>区分<select name="kind" required>
      <option value="" defaultSelected={!value('kind')}>選択…</option>
      <option value="expense" defaultSelected={value('kind') === 'expense'}>支出</option>
      <option value="income" defaultSelected={value('kind') === 'income'}>収入</option>
    </select></label>
    <label>金額（通貨の最小単位）<input type="number" required min="1" step="1" max={Number.MAX_SAFE_INTEGER}
      name="amount" defaultValue={value('amount_minor')} /></label>
    <label>通貨<input required name="currency" maxlength={3} pattern="[A-Za-z]{3}" defaultValue={value('currency') || 'JPY'} /></label>
    <label>口座別名<input required name="account" maxlength={64} defaultValue={value('account_alias')} /></label>
    <label>分類<input name="category" maxlength={80} defaultValue={value('category')} /></label>
    <Show when={!props.short}>
    <label>内容<input name="description" maxlength={200} defaultValue={value('description')} /></label>
    <label>メモ<input name="memo" maxlength={200} defaultValue={value('memo')} /></label>
    </Show>
  </div>;
}

export function RowReview(props: { row: Record<string,unknown> }) {
  return <div class={s.review}>
    <strong>{String(props.row.occurred_on)}　{props.row.kind === 'income' ? '収入' : '支出'}　
      {amount(Number(props.row.amount_minor),String(props.row.currency))}</strong>
    <p>口座　{String(props.row.account_alias)}　分類　{String(props.row.category || '未分類')}</p>
    <p>{String(props.row.description ?? '')}</p>
    <p>{String(props.row.memo ?? '')}</p>
  </div>;
}
