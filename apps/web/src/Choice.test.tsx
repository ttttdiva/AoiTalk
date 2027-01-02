import { fireEvent, render, screen } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { expect, test, vi } from 'vitest';
import { Choice, type ChoiceOption } from './Choice';

const options: ChoiceOption[] = [
  {value:'a', label:'下書き', group:'制作', color:'var(--primary)'},
  {value:'b', label:'公開中', group:'制作', disabled:true},
  {value:'c', label:'保留', group:'計画', icon:'projects'},
];
function setup(searchable = false) {
  const change = vi.fn();
  const dirty = vi.fn();
  const [value,setValue] = createSignal('a');
  const [disabled,setDisabled] = createSignal(false);
  render(() => <form aria-label="編集" onChange={dirty} onInput={dirty}>
    <Choice label="状態" name="status" searchable={searchable} disabled={disabled()} value={value()}
      options={options} onChange={v => { change(v); setValue(v); }}/>
    <button type="button">次へ</button>
  </form>);
  const trigger = screen.getByRole('button',{name:'状態'});
  const form = screen.getByRole('form') as HTMLFormElement;
  const open = () => { fireEvent.click(trigger); flush(); };
  return {trigger,change,dirty,setDisabled,form,open};
}
function key(key:string,isComposing = false) {
  fireEvent.keyDown(document.activeElement!,{key,isComposing});
  flush();
}

test('選択値と移動先を区別し、無効な候補を飛ばして確定するときだけ変更を送る',() => {
  const {trigger,change,dirty,form} = setup();
  fireEvent.keyDown(trigger,{key:'ArrowDown'});
  flush();
  const list = screen.getByRole('listbox');
  expect(list).toHaveFocus();
  key('ArrowDown');
  expect(list).toHaveAttribute('aria-activedescendant', screen.getByRole('option',{name:'保留'}).id);
  expect(screen.getByRole('option',{selected:true})).toHaveTextContent('下書き');
  expect(change).not.toHaveBeenCalled();
  key('Enter');
  expect(change).toHaveBeenCalledExactlyOnceWith('c');
  expect(dirty).toHaveBeenCalledTimes(1);
  expect(new FormData(form).get('status')).toBe('c');
  expect(trigger).toHaveAccessibleDescription('保留');
  expect(trigger).toHaveFocus();
  expect(screen.queryByRole('listbox')).toBeNull();
});

test('グループ検索、IME確定、段階Escapeは編集扱いにせず、閉じたらボタンへ戻る',() => {
  const {open,trigger,change,dirty} = setup(true);
  open();
  const input = screen.getByRole('combobox');
  expect(input).toHaveFocus();
  fireEvent.input(input,{target:{value:'計画'}});
  flush();
  expect(screen.getAllByRole('option')).toHaveLength(1);
  key('Enter',true);
  key('Escape',true);
  expect(input).toHaveValue('計画');
  key('Escape');
  expect(input).toHaveValue('');
  expect(screen.getAllByRole('option')).toHaveLength(3);
  key('Escape');
  expect(trigger).toHaveFocus();
  expect(change).not.toHaveBeenCalled();
  expect(dirty).not.toHaveBeenCalled();
});

test('無効な候補、同じ値の再選択、外側クリック、操作中の権限変更で書き込まない',() => {
  const {open,change,setDisabled,trigger} = setup();
  open();
  fireEvent.click(screen.getByRole('option',{name:'公開中'}));
  flush();
  expect(screen.getByRole('listbox')).toBeVisible();
  fireEvent.click(screen.getByRole('option',{name:'下書き'}));
  flush();
  expect(trigger).toHaveFocus();
  open();
  fireEvent.pointerDown(screen.getByRole('button',{name:'次へ'}));
  flush();
  expect(screen.queryByRole('listbox')).toBeNull();
  open();
  setDisabled(true);
  flush();
  expect(trigger).toBeDisabled();
  expect(screen.queryByRole('listbox')).toBeNull();
  expect(change).not.toHaveBeenCalled();
});

test.each(['/','?'])('閉じた選択欄で %s を親画面のショートカットに渡す',key=>{
  const {trigger}=setup(true);
  trigger.focus();
  expect(fireEvent.keyDown(trigger,{key})).toBe(true);
  flush();
  expect(trigger).toHaveAttribute('aria-expanded','false');
});

test('shortcut のキー表示と単一キー即時選択、無効候補・IME・検索モード保護と typeahead フォールバック',() => {
  const shortcutOptions: ChoiceOption[] = [
    {value:'todo', label:'未着手', shortcut:'T'},
    {value:'blocked', label:'保留要因あり', shortcut:'B', disabled:true},
    {value:'closed', label:'完了', shortcut:'C'},
    {value:'other', label:'Alpha'},
  ];
  const change = vi.fn();
  const [value,setValue] = createSignal('todo');
  render(() => <Choice label="ステータス" value={value()} options={shortcutOptions}
    onChange={v => { change(v); setValue(v); }}/>);
  const trigger = screen.getByRole('button',{name:'ステータス'});

  fireEvent.click(trigger); flush();
  const closedOpt = screen.getByRole('option',{name:'完了'});
  expect(closedOpt).toHaveAttribute('aria-keyshortcuts','C');
  expect(closedOpt.querySelector('kbd')).toHaveTextContent('C');
  expect(closedOpt.querySelector('kbd')).toHaveAttribute('aria-hidden','true');
  expect(screen.getByRole('option',{name:'Alpha'})).not.toHaveAttribute('aria-keyshortcuts');
  expect(screen.getByRole('option',{name:'Alpha'}).querySelector('kbd')).toBeNull();

  // 該当ショートカットがないキーは typeahead にフォールバックしてカーソル移動のみ行う
  key('a');
  expect(change).not.toHaveBeenCalled();
  expect(screen.getByRole('listbox')).toHaveAttribute('aria-activedescendant', screen.getByRole('option',{name:'Alpha'}).id);

  // 無効候補のショートカットと IME 変換中は選択しない
  key('b');
  expect(change).not.toHaveBeenCalled();
  expect(screen.getByRole('listbox')).toBeVisible();
  key('c',true);
  expect(change).not.toHaveBeenCalled();
  expect(screen.getByRole('listbox')).toBeVisible();

  // 小文字の単一キーで即時選択して閉じる
  key('c');
  expect(change).toHaveBeenCalledExactlyOnceWith('closed');
  expect(screen.queryByRole('listbox')).toBeNull();
  expect(trigger).toHaveFocus();

  // 大文字の単一キーでも即時選択できる
  fireEvent.click(trigger); flush();
  key('T');
  expect(change).toHaveBeenLastCalledWith('todo');
  expect(screen.queryByRole('listbox')).toBeNull();

  // 閉じたトリガーから単一文字キーで開くとショートカット一致候補へ移動する（確定はしない）
  fireEvent.keyDown(trigger,{key:'c'}); flush();
  expect(screen.getByRole('listbox')).toHaveAttribute('aria-activedescendant', screen.getByRole('option',{name:'完了'}).id);
  expect(change).toHaveBeenCalledTimes(2);
});

test('searchable モードでは shortcut キーが検索入力を邪魔して即時選択しない',() => {
  const shortcutOptions: ChoiceOption[] = [
    {value:'todo', label:'未着手', shortcut:'T'},
    {value:'closed', label:'完了', shortcut:'C'},
  ];
  const change = vi.fn();
  render(() => <Choice label="ステータス" searchable value="todo" options={shortcutOptions} onChange={change}/>);
  fireEvent.click(screen.getByRole('button',{name:'ステータス'})); flush();
  const input = screen.getByRole('combobox');
  expect(input).toHaveFocus();
  expect(fireEvent.keyDown(input,{key:'c'})).toBe(true);
  flush();
  expect(change).not.toHaveBeenCalled();
  expect(screen.getByRole('listbox')).toBeVisible();
});

test('唯一の値は直接選び、選択後もフォームに残す',()=>{
  const [value,setValue]=createSignal('');
  render(()=><form><Choice name="only" label="使う候補" value={value()} options={[{value:'one',label:'候補1'}]} onChange={setValue}/></form>);
  const button=screen.getByRole('button',{name:'使う候補'});
  const form=button.closest('form')!;
  fireEvent.click(button);flush();
  expect(screen.queryByRole('listbox')).toBeNull();
  expect(screen.queryByRole('button',{name:'使う候補'})).toBeNull();
  expect(new FormData(form).get('only')).toBe('one');
});
