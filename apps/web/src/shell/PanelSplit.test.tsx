import { fireEvent, render, screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, beforeEach, expect, test } from 'vitest';

import { PanelSplit, type PanelSplitProps } from './PanelSplit';

const key = 'aoitalk:panel-width:test';
type Options = Partial<PanelSplitProps>;

function mount(options: Options = {}) {
  render(() => <div data-testid="scope">
    <aside data-testid="panel" />
    <PanelSplit storageKey={key} label="一覧の幅" variable="--test-width" min={160} max={480} reserve={400} {...options} />
  </div>);
  flush();
  return { handle: screen.getByRole('separator', { name: '一覧の幅' }), scope: screen.getByTestId('scope') };
}
const press = (element: HTMLElement, key: string, init: KeyboardEventInit = {}) => { fireEvent.keyDown(element, { key, ...init }); flush(); };
const pointer = (element: HTMLElement, type: 'pointerDown' | 'pointerMove' | 'pointerUp', clientX: number) => {
  fireEvent[type](element, { pointerId: 1, button: 0, clientX });
  flush();
};

beforeEach(() => {
  localStorage.clear();
  // jsdom has no pointer capture.
  Element.prototype.setPointerCapture ??= function () {};
  Element.prototype.releasePointerCapture ??= function () {};
  Element.prototype.hasPointerCapture ??= () => false;
});
afterEach(() => localStorage.clear());

test('leaves the stylesheet default alone until a width is chosen, then keeps it', () => {
  const { handle, scope } = mount({ initial: 240 });
  // jsdom: no ResizeObserver, so the available width is the 1000px default and the limit is 1000-400.
  expect(handle).toHaveAttribute('aria-valuemax', '480');
  expect(scope.style.getPropertyValue('--test-width')).toBe('240px');
  press(handle, 'ArrowRight');
  expect(handle).toHaveAttribute('aria-valuenow', '256');
  expect(scope.style.getPropertyValue('--test-width')).toBe('256px');
  expect(localStorage.getItem(key)).toBe('256');
  press(handle, 'ArrowLeft', { shiftKey: true });
  expect(localStorage.getItem(key)).toBe('216');
});

test('without an explicit default no variable is set, and Enter / double-click clear the choice', () => {
  const { handle, scope } = mount();
  expect(scope.style.getPropertyValue('--test-width')).toBe('');
  press(handle, 'End');
  expect(scope.style.getPropertyValue('--test-width')).toBe('480px');
  expect(localStorage.getItem(key)).toBe('480');
  press(handle, 'Enter');
  expect(scope.style.getPropertyValue('--test-width')).toBe('');
  expect(localStorage.getItem(key)).toBeNull();
  press(handle, 'Home');
  expect(scope.style.getPropertyValue('--test-width')).toBe('160px');
  fireEvent.dblClick(handle); flush();
  expect(scope.style.getPropertyValue('--test-width')).toBe('');
  expect(localStorage.getItem(key)).toBeNull();
});

test('clamps keyboard steps and stored values to the minimum and the room left for the other side', () => {
  localStorage.setItem(key, '9999');
  const { handle } = mount({ initial: 200, reserve: 700 });
  // 1000 - 700 = 300 caps the stored width; the preference itself is kept.
  expect(handle).toHaveAttribute('aria-valuenow', '300');
  press(handle, 'Home');
  press(handle, 'ArrowLeft');
  expect(handle).toHaveAttribute('aria-valuenow', '160');
  press(handle, 'ArrowRight', { keyCode: 229 });
  press(handle, 'ArrowRight', { ctrlKey: true });
  expect(handle).toHaveAttribute('aria-valuenow', '160');
});

test('ignores stored values below the minimum', () => {
  localStorage.setItem(key, '20');
  const { handle } = mount({ initial: 200 });
  expect(handle).toHaveAttribute('aria-valuenow', '200');
});

test('dragging updates the width live, saves on release and Escape restores the previous width', () => {
  const { handle, scope } = mount({ initial: 200 });
  pointer(handle, 'pointerDown', 100);
  pointer(handle, 'pointerMove', 150);
  expect(scope.style.getPropertyValue('--test-width')).toBe('250px');
  expect(localStorage.getItem(key)).toBeNull();
  press(handle, 'Escape');
  expect(scope.style.getPropertyValue('--test-width')).toBe('200px');
  expect(localStorage.getItem(key)).toBeNull();

  pointer(handle, 'pointerDown', 100);
  pointer(handle, 'pointerMove', 130);
  pointer(handle, 'pointerUp', 140);
  expect(scope.style.getPropertyValue('--test-width')).toBe('240px');
  expect(localStorage.getItem(key)).toBe('240');
});

test('a handle on the left edge of its panel grows the panel when moved left', () => {
  render(() => <div data-testid="scope">
    <PanelSplit storageKey={key} label="詳細の幅" variable="--test-width" edge="start" min={240} max={800} initial={300} />
    <aside />
  </div>);
  flush();
  const handle = screen.getByRole('separator', { name: '詳細の幅' });
  press(handle, 'ArrowLeft');
  expect(handle).toHaveAttribute('aria-valuenow', '316');
  pointer(handle, 'pointerDown', 500);
  pointer(handle, 'pointerUp', 460);
  expect(handle).toHaveAttribute('aria-valuenow', '356');
  expect(localStorage.getItem(key)).toBe('356');
  fireEvent.lostPointerCapture(handle, { pointerId: 1 }); flush();
  expect(handle).toHaveAttribute('aria-valuenow', '356');
});
