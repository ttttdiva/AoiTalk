import { fireEvent, render, screen, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { DateRangeField, MonthField, SingleDateField } from './DateField';

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-12-27T09:00:00+09:00'));
});

afterEach(() => {
  vi.useRealTimers();
});

test('DateRangeFieldはプリセット・カレンダー範囲選択・その場編集で期間を更新し、開始>終了を拒否する', () => {
  const changes: Array<{ from: string; to: string }> = [];
  function Host() {
    const [range, setRange] = createSignal({ from: '2026-12-21', to: '2026-12-27' });
    return <DateRangeField from={range().from} to={range().to} onChange={next => {
      changes.push(next);
      setRange(next);
    }} />;
  }
  render(() => <Host />);

  const fromBtn = screen.getByRole('button', { name: '開始日を変更 2026/12/21' });
  expect(screen.getByRole('button', { name: '終了日を変更 2026/12/27' })).toBeInTheDocument();
  fireEvent.click(fromBtn);
  flush();

  const panel = screen.getByRole('group', { name: '開始日・終了日を選択' });
  expect(within(panel).getByRole('button', { name: /今日/ })).toBeInTheDocument();
  // 2026-12-21..2026-12-27 が範囲ハイライトされている
  expect(panel.querySelector('[data-day="2026-12-24"]')).toHaveAttribute('data-range', 'yes');
  expect(panel.querySelector('[data-day="2026-12-20"]')).not.toHaveAttribute('data-range');

  // カレンダーから開始日(12/10)→終了日(12/15)を連続選択
  fireEvent.click(panel.querySelector('[data-day="2026-12-10"]')!);
  flush();
  fireEvent.click(panel.querySelector('[data-day="2026-12-15"]')!);
  flush();

  expect(changes).toEqual([{ from: '2026-12-10', to: '2026-12-15' }]);
  expect(screen.queryByRole('group', { name: '開始日・終了日を選択' })).toBeNull();
  expect(screen.getByRole('button', { name: '開始日を変更 2026/12/10' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '終了日を変更 2026/12/15' })).toBeInTheDocument();

  // 開始 > 終了の逆転入力を拒否してエラー表示
  fireEvent.click(screen.getByRole('button', { name: '終了日を変更 2026/12/15' }));
  flush();
  const toInput = screen.getByLabelText('終了日');
  fireEvent.input(toInput, { target: { value: '2026/12/01' } });
  flush();
  fireEvent.keyDown(toInput, { key: 'Enter' });
  flush();

  expect(screen.getByRole('alert')).toHaveTextContent('終了日は開始日以降を指定してください。');
  expect(changes).toHaveLength(1);

  // Escapeで取消して元に戻る
  fireEvent.keyDown(toInput, { key: 'Escape' });
  flush();
  expect(screen.queryByRole('group', { name: '開始日・終了日を選択' })).toBeNull();
  expect(screen.getByRole('button', { name: '終了日を変更 2026/12/15' })).toBeInTheDocument();

  // 外側クリックで確定
  fireEvent.click(screen.getByRole('button', { name: '開始日を変更 2026/12/10' }));
  flush();
  const fromInput = screen.getByLabelText('開始日');
  fireEvent.input(fromInput, { target: { value: '2026-12-12' } });
  flush();
  fireEvent.pointerDown(document.body);
  flush();
  expect(changes).toEqual([
    { from: '2026-12-10', to: '2026-12-15' },
    { from: '2026-12-12', to: '2026-12-15' },
  ]);

  // 解除ボタンでクリア
  fireEvent.click(screen.getByRole('button', { name: '終了日を解除' }));
  flush();
  expect(changes[2]).toEqual({ from: '2026-12-12', to: '' });
});

test('SingleDateFieldは日時・秒付き・min制約・非制御フォーム送信とリセットを扱う', () => {
  const seen: string[] = [];
  render(() => <form>
    <SingleDateField label="記録日時" name="recorded_at" defaultValue="2026-12-20T09:15:30"
      withTime includeSeconds min="2026-12-10" onChange={v => seen.push(v)} />
  </form>);

  const trigger = screen.getByRole('button', { name: '記録日時を変更 2026/12/20 09:15:30' });
  const form = trigger.closest('form')!;
  expect(new FormData(form).get('recorded_at')).toBe('2026-12-20T09:15:30');

  fireEvent.click(trigger);
  flush();
  const input = screen.getByLabelText('記録日時');
  // min未満の日付はエラー
  fireEvent.input(input, { target: { value: '2026/12/05 08:00:00' } });
  flush();
  fireEvent.keyDown(input, { key: 'Enter' });
  flush();
  expect(screen.getByRole('alert')).toHaveTextContent('2026/12/10以降の日付を指定してください。');
  expect(seen).toHaveLength(0);

  // 正常な日時を確定
  fireEvent.input(input, { target: { value: '2026/12/22 14:30:45' } });
  flush();
  fireEvent.keyDown(input, { key: 'Enter' });
  flush();
  expect(seen).toEqual(['2026-12-22T14:30:45']);
  expect(new FormData(form).get('recorded_at')).toBe('2026-12-22T14:30:45');

  // form.reset()でdefaultValueに戻る
  form.reset();
  flush();
  expect(screen.getByRole('button', { name: '記録日時を変更 2026/12/20 09:15:30' })).toBeInTheDocument();
  expect(new FormData(form).get('recorded_at')).toBe('2026-12-20T09:15:30');
});

test('MonthFieldはプリセット・月グリッド・手入力で年月を選択できる', () => {
  const seen: string[] = [];
  function Host() {
    const [month, setMonth] = createSignal('2026-12');
    return <MonthField label="対象月" value={month()} onChange={v => {
      seen.push(v);
      setMonth(v);
    }} />;
  }
  render(() => <Host />);

  fireEvent.click(screen.getByRole('button', { name: '対象月を変更 2026/12' }));
  flush();
  const panel = screen.getByRole('group', { name: '対象月を選択' });
  fireEvent.click(within(panel).getByRole('button', { name: /先月/ }));
  flush();
  expect(seen).toEqual(['2026-11']);
  expect(screen.getByRole('button', { name: '対象月を変更 2026/11' })).toBeInTheDocument();

  // 手入力で確定
  fireEvent.click(screen.getByRole('button', { name: '対象月を変更 2026/11' }));
  flush();
  const input = screen.getByLabelText('対象月');
  fireEvent.input(input, { target: { value: '2027/02' } });
  flush();
  fireEvent.keyDown(input, { key: 'Enter' });
  flush();
  expect(seen).toEqual(['2026-11', '2027-02']);
});

test('SingleDateFieldのポップオーバー内の余白を押しても閉じず、外側を押すと閉じる', () => {
  render(() => <div tabindex={-1} data-host>
    <SingleDateField label="終了日" defaultValue="2026-12-20" />
  </div>);

  fireEvent.click(screen.getByRole('button', { name: '終了日を変更 2026/12/20' }));
  flush();
  const panel = screen.getByRole('group', { name: '終了日を選択' });
  const sunday = Array.from(panel.querySelectorAll('span')).find(s => s.textContent === '日')!;
  fireEvent.pointerDown(sunday);
  sunday.closest<HTMLElement>('[tabindex]')?.focus();
  fireEvent.click(sunday);
  flush();
  expect(screen.getByRole('group', { name: '終了日を選択' })).toBeVisible();

  const host = document.querySelector<HTMLElement>('[data-host]')!;
  fireEvent.pointerDown(host);
  flush();
  expect(screen.queryByRole('group', { name: '終了日を選択' })).toBeNull();
});
