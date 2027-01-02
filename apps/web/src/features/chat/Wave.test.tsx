import { fireEvent, render, screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { createBackground } from './Wave';

const key = 'aoitalk-chat-background-animation';
const mount = () => render(() => {
  const wave = createBackground();
  return <>{wave.menu()}{wave.layer()}</>;
});

afterEach(() => {
  localStorage.removeItem(key);
  vi.unstubAllGlobals();
});

test('描画できない環境では背景設定を追加せずメディアクエリも作らない', () => {
  const query = vi.fn();
  vi.stubGlobal('WebGLRenderingContext', undefined);
  vi.stubGlobal('WebGL2RenderingContext', undefined);
  vi.stubGlobal('matchMedia', query);
  const { container } = mount();
  expect(query).not.toHaveBeenCalled();
  expect(container.querySelector('canvas')).toBeNull();
  expect(screen.queryByRole('button')).toBeNull();
});

test('背景を有効にした時点でOSの動作軽減を尊重し、他のタブの設定を反映する', () => {
  localStorage.setItem(key,'false');
  vi.stubGlobal('WebGLRenderingContext', class {});
  const query = vi.fn(() => ({ matches:true,addEventListener:vi.fn() }));
  vi.stubGlobal('matchMedia', query);
  const { container } = mount();
  expect(query).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button'));
  flush();
  expect(query).toHaveBeenCalledWith('(prefers-reduced-motion: reduce)');
  expect(screen.getByRole('button')).toHaveTextContent('端末設定で停止中');
  expect(localStorage.getItem(key)).toBe('true');
  expect(container.querySelector('canvas')).toBeNull();
  localStorage.setItem(key,'false');
  window.dispatchEvent(new StorageEvent('storage',{key}));
  flush();
  expect(screen.getByRole('button')).toHaveAttribute('aria-pressed','false');
  expect(query).toHaveBeenCalledOnce();
});
