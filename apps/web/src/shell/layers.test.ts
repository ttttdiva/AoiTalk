import { afterEach, expect, test, vi } from 'vitest';
import { showDropdown, showModal } from './layers';

const host = document.createElement('section');
function fixture(reduce = false) {
  document.body.append(host);
  vi.stubGlobal('matchMedia', () => ({matches:reduce}));
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { cb(0); return 1; });
  vi.stubGlobal('cancelAnimationFrame', vi.fn());
  const panel = document.createElement('dialog');
  panel.setAttribute('aria-label','詳細');
  host.append(panel);
  const exit = Promise.withResolvers<Animation>();
  panel.animate = vi.fn(() => ({finished:exit.promise} as Animation));
  panel.showPopover = vi.fn();
  return {panel,exit};
}
afterEach(() => {
  host.replaceChildren();
  host.remove();
  document.querySelectorAll('[data-leaving]').forEach(node => node.remove());
  vi.unstubAllGlobals();
});

test('閉じたレイヤーは操作を遮らず、アニメーション終了時に取り除く', async () => {
  const {panel,exit} = fixture();
  showModal(panel);
  panel.close();
  panel.remove();
  await Promise.resolve();
  await Promise.resolve();
  expect(panel.isConnected).toBe(true);
  expect(panel.open).toBe(false);
  expect(panel.inert).toBe(true);
  expect(panel).toHaveAttribute('aria-hidden','true');
  exit.resolve({} as Animation);
  await Promise.resolve();
  expect(panel.isConnected).toBe(false);
});

test('同じ詳細のプレビューから本体へ交替しても背景を二重に描かない', async () => {
  const {panel} = fixture();
  showModal(panel);
  panel.close();
  panel.remove();
  const next = fixture().panel;
  showModal(next);
  await Promise.resolve();
  await Promise.resolve();
  expect(next).toHaveAttribute('data-continued');
  expect(panel.animate).not.toHaveBeenCalled();
  next.close();
});

test('動きを減らす設定ではメニューを即時に破棄する', async () => {
  const {panel} = fixture(true);
  const anchor = document.createElement('button');
  host.append(anchor);
  const close = showDropdown(panel,anchor);
  close();
  panel.remove();
  await Promise.resolve();
  expect(panel.isConnected).toBe(false);
  expect(panel.animate).not.toHaveBeenCalled();
});

test('候補リストを含むメニューも実際の配置に合わせて開く', () => {
  const {panel} = fixture(true);
  panel.innerHTML = '<div role="listbox"></div>';
  const anchor = document.createElement('button');
  host.append(anchor);
  const close = showDropdown(panel, anchor, 'right');
  expect(panel).toHaveAttribute('data-layer', 'menu');
  expect(panel).toHaveAttribute('data-dropdown-side', 'right');
  Object.defineProperty(panel, 'offsetWidth', {value:innerWidth});
  window.dispatchEvent(new Event('resize'));
  expect(panel).not.toHaveAttribute('data-dropdown-side');
  close();
});

test('bottom-center のメニューはアンカーではなく画面中央に置く', () => {
  const {panel} = fixture(true);
  const anchor = document.createElement('button');
  host.append(anchor);
  Object.defineProperty(panel,'offsetWidth',{value:400,configurable:true});
  Object.defineProperty(panel,'offsetHeight',{value:300,configurable:true});
  anchor.getBoundingClientRect = () => ({left:100,right:220,top:700,bottom:730,width:120,height:30,x:100,y:700,toJSON(){}}) as DOMRect;
  const close = showDropdown(panel,anchor,'bottom-center');
  expect(panel.style.left).toBe(`${(innerWidth-400)/2}px`);
  close();
});

test('モーダル展開中は背後のドロップダウンが Escape や外側クリックで閉じない', () => {
  const {panel} = fixture(true);
  const anchor = document.createElement('button');
  const outside = document.createElement('div');
  host.append(anchor, outside);
  const onCancel = vi.fn((e: Event) => e.preventDefault());
  panel.addEventListener('cancel', onCancel);
  const close = showDropdown(panel, anchor, 'right');

  const modal = document.createElement('dialog');
  modal.setAttribute('aria-label', '確認モーダル');
  host.append(modal);
  showModal(modal);

  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
  outside.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }));
  expect(onCancel).not.toHaveBeenCalled();

  modal.close();
  modal.remove();

  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
  expect(onCancel).toHaveBeenCalledTimes(1);
  close();
});
