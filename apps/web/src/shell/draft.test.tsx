import { fireEvent, render, screen } from '@solidjs/testing-library';
import { createSignal, flush, Show, untrack } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { invalidateRequests } from '../platform';
import { clearDrafts, createDraft, DraftNotice, type DraftStorage } from './draft';

function DemoForm(props: {
  actor: () => string | undefined;
  storage?: DraftStorage;
  draftKey?: string;
}) {
  const draft = createDraft({
    key: () => props.draftKey ?? 'demo:form',
    actor: () => props.actor(),
    storage: untrack(() => props.storage) ?? 'session',
    initial: () => ({ title: '', note: '' }),
  });
  return (
    <div>
      <DraftNotice resumed={draft.resumed()} onDiscard={() => draft.discard()} />
      <label>
        タイトル
        <input
          value={draft.value().title}
          onInput={e => draft.set(prev => ({ ...prev, title: e.currentTarget.value }))}
        />
      </label>
      <button type="button" onClick={() => draft.clear()}>保存完了</button>
    </div>
  );
}

beforeEach(() => {
  sessionStorage.clear();
  clearDrafts();
});

afterEach(() => {
  sessionStorage.clear();
  clearDrafts();
  vi.restoreAllMocks();
});

test('移動して戻ると下書きが復元され、保存後は消え、window.confirm は呼ばれない', () => {
  const confirmSpy = vi.spyOn(window, 'confirm');
  const [shown, setShown] = createSignal(true);
  render(() => (
    <Show when={shown()}>
      <DemoForm actor={() => 'user-a'} />
    </Show>
  ));

  fireEvent.input(screen.getByLabelText('タイトル'), { target: { value: '入力途中' } });
  flush();
  expect(screen.queryByText(/入力の途中から再開/)).toBeNull();

  // 画面を離れる（アンマウント）
  setShown(false);
  flush();
  expect(screen.queryByLabelText('タイトル')).toBeNull();

  // 戻ってくる（再マウント）
  setShown(true);
  flush();
  expect(screen.getByLabelText('タイトル')).toHaveValue('入力途中');
  expect(screen.getByText(/入力の途中から再開/)).toBeVisible();

  // 保存後は下書きが消え、再移動しても復元されない
  fireEvent.click(screen.getByRole('button', { name: '保存完了' }));
  flush();
  expect(screen.getByLabelText('タイトル')).toHaveValue('');
  expect(screen.queryByText(/入力の途中から再開/)).toBeNull();

  setShown(false);
  flush();
  setShown(true);
  flush();
  expect(screen.getByLabelText('タイトル')).toHaveValue('');
  expect(confirmSpy).not.toHaveBeenCalled();
});

test('下書きを破棄ボタンで初期値に戻り、再表示しても復元されない', () => {
  const [shown, setShown] = createSignal(true);
  render(() => (
    <Show when={shown()}>
      <DemoForm actor={() => 'user-a'} />
    </Show>
  ));

  fireEvent.input(screen.getByLabelText('タイトル'), { target: { value: '下書き' } });
  flush();
  setShown(false);
  flush();
  setShown(true);
  flush();
  expect(screen.getByText(/入力の途中から再開/)).toBeVisible();

  fireEvent.click(screen.getByRole('button', { name: '下書きを破棄' }));
  flush();
  expect(screen.getByLabelText('タイトル')).toHaveValue('');
  expect(screen.queryByText(/入力の途中から再開/)).toBeNull();
  expect(sessionStorage.length).toBe(0);
});

test('利用者が変わると下書きは見えず、ログアウトで消去される', () => {
  const [actor, setActor] = createSignal<string | undefined>('user-a');
  render(() => <DemoForm actor={actor} />);

  fireEvent.input(screen.getByLabelText('タイトル'), { target: { value: 'Aの下書き' } });
  flush();

  // 別の利用者へ切替
  setActor('user-b');
  flush();
  expect(screen.getByLabelText('タイトル')).toHaveValue('');
  expect(screen.queryByText(/入力の途中から再開/)).toBeNull();

  // 元の利用者に戻すと復元される
  setActor('user-a');
  flush();
  expect(screen.getByLabelText('タイトル')).toHaveValue('Aの下書き');

  // ログアウト相当で消去される
  clearDrafts();
  setActor('user-b');
  flush();
  setActor('user-a');
  flush();
  expect(screen.getByLabelText('タイトル')).toHaveValue('');
  expect(sessionStorage.length).toBe(0);
});

test('機密(memory)下書きは sessionStorage に入らず、移動では残り、セッション切替で消える', () => {
  const setItemSpy = vi.spyOn(Storage.prototype, 'setItem');
  const [shown, setShown] = createSignal(true);
  render(() => (
    <Show when={shown()}>
      <DemoForm actor={() => 'user-a'} storage="memory" draftKey="personal:secret" />
    </Show>
  ));

  fireEvent.input(screen.getByLabelText('タイトル'), { target: { value: '本人の機密情報' } });
  flush();
  expect(setItemSpy).not.toHaveBeenCalled();
  expect(sessionStorage.length).toBe(0);

  // 画面移動→復帰ではメモリから復元される
  setShown(false);
  flush();
  setShown(true);
  flush();
  expect(screen.getByLabelText('タイトル')).toHaveValue('本人の機密情報');
  expect(screen.getByText(/入力の途中から再開/)).toBeVisible();
  expect(sessionStorage.length).toBe(0);

  // セッション無効化（ログアウト等）でメモリ下書きが消える
  invalidateRequests();
  setShown(false);
  flush();
  setShown(true);
  flush();
  expect(screen.getByLabelText('タイトル')).toHaveValue('');
  expect(screen.queryByText(/入力の途中から再開/)).toBeNull();
});
