import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { NameAppearance } from './NameAppearance';
import type { ScreenProps } from '../../platform';

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test('名前の色とフォントを見本に即時表示し、保存ボタンなしで設定に送る', async () => {
  const initial = { name_color: null, name_font: null };
  const calls = vi.fn<typeof fetch>().mockImplementation(async (url, init) => {
    expect(url).toBe('/api/users/me/settings');
    return Response.json(init?.method === 'PATCH' ? JSON.parse(String(init.body)) : initial);
  });
  vi.stubGlobal('fetch', calls);
  const props: ScreenProps = {
    route: {section:'settings', id:'account'}, navigate: vi.fn(), registerGuard: () => () => {},
    online: true, user: {id:'user', username:'test', display_name:'確認用の名前', role:'user', auth_source:'local'},
  };
  const view = render(() => <NameAppearance screen={props} />);
  const color = await screen.findByRole('radio', {name:'赤'});
  const preview = screen.getByText('確認用の名前');
  const font = screen.getByLabelText('名前のフォント');
  expect(screen.getByRole('radio', {name:'標準色'})).toBeChecked();
  fireEvent.click(color);
  flush();
  expect(preview.style.getPropertyValue('--person-color')).toBe('#dc2626');
  await waitFor(() => expect(calls.mock.calls.filter(([,init]) => init?.method === 'PATCH')).toHaveLength(1));
  fireEvent.change(font,{target:{value:'mono'}});
  flush();
  expect(preview.style.fontFamily).toContain('monospace');
  await waitFor(() => expect(calls.mock.calls.filter(([,init]) => init?.method === 'PATCH')).toHaveLength(2));
  const patches = calls.mock.calls.filter(([,init]) => init?.method === 'PATCH').map(([,init]) => JSON.parse(String(init?.body)));
  expect(patches).toEqual([
    {name_color:'#dc2626',name_font:null},
    {name_color:'#dc2626',name_font:'mono'},
  ]);
  expect(screen.queryByRole('button',{name:'保存'})).toBeNull();
  view.unmount();
});
