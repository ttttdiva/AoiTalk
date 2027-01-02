import { fireEvent, render, screen } from '@solidjs/testing-library';
import { afterEach, expect, test, vi } from 'vitest';
import { TooltipLayer } from './Tooltip';

afterEach(() => {
  vi.useRealTimers();
});

test('hoverとkeyboard focusでtitleツールチップを表示し、二重表示と既存aria-describedby干渉を避ける', () => {
  vi.useFakeTimers();
  let container!: HTMLDivElement;
  render(() => (
    <div ref={el => { container = el; }}>
      <button type="button" aria-label="記憶" title="記憶の参照・関係図を表示">記憶</button>
      <button type="button" aria-label="新しい会話" title="新しい会話">+</button>
      <button type="button" aria-describedby="custom-hint" title="既存説明あり">既存</button>
      <span id="custom-hint">既存の補足</span>
      <TooltipLayer root={() => container} />
    </div>
  ));

  const mem = screen.getByRole('button', { name: '記憶' });
  const add = screen.getByRole('button', { name: '新しい会話' });
  const existing = screen.getByRole('button', { name: '既存' });

  expect(screen.queryByRole('tooltip')).toBeNull();

  // Hover (non-touch) shows tooltip and suppresses native title temporarily.
  fireEvent.pointerOver(mem, { pointerType: 'mouse' });
  vi.advanceTimersByTime(150);
  const tip = screen.getByRole('tooltip');
  expect(tip).toHaveTextContent('記憶の参照・関係図を表示');
  expect(mem.hasAttribute('title')).toBe(false);
  expect(mem.getAttribute('aria-describedby')).toBe(tip.id);

  // Leaving restores native title and hides tooltip.
  fireEvent.pointerOut(mem, { pointerType: 'mouse' });
  expect(screen.queryByRole('tooltip')).toBeNull();
  expect(mem.getAttribute('title')).toBe('記憶の参照・関係図を表示');
  expect(mem.hasAttribute('aria-describedby')).toBe(false);

  // Touch hover does not trigger tooltip.
  fireEvent.pointerOver(mem, { pointerType: 'touch' });
  vi.advanceTimersByTime(200);
  expect(screen.queryByRole('tooltip')).toBeNull();

  // Keyboard focus shows tooltip; identical aria-label skips redundant aria-describedby.
  fireEvent.keyDown(document, { key: 'Tab' });
  fireEvent.focusIn(add);
  const addTip = screen.getByRole('tooltip');
  expect(addTip).toHaveTextContent('新しい会話');
  expect(add.hasAttribute('aria-describedby')).toBe(false);

  // Escape closes without leaving title removed.
  fireEvent.keyDown(document, { key: 'Escape' });
  expect(screen.queryByRole('tooltip')).toBeNull();
  expect(add.getAttribute('title')).toBe('新しい会話');

  // Existing aria-describedby elements are untouched.
  fireEvent.keyDown(document, { key: 'Tab' });
  fireEvent.focusIn(existing);
  expect(screen.queryByRole('tooltip')).toBeNull();
  expect(existing.getAttribute('aria-describedby')).toBe('custom-hint');
});
