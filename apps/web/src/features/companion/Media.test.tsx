import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { Media } from './Media';
import { type Work, WORK_LIMIT } from './life';
import * as album from './mediaStore';

const work: Work = { id: 'a', kind: 'draw', seed: 3, createdAt: 0, title: '花' };
const revoke = vi.fn();
beforeEach(() => {
  vi.stubGlobal('URL', class extends URL {
    static override createObjectURL = () => 'blob:photo';
    static override revokeObjectURL = revoke;
  });
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  revoke.mockClear();
});

function mount(mode: 'share' | 'album' | 'works', initial: Work[] = []) {
  const [owner, change] = createSignal('me');
  const [works, update] = createSignal(initial);
  const point = vi.fn();
  const remove = vi.fn((id: string) => update(before => before.filter(row => row.id !== id)));
  const capture = vi.fn().mockResolvedValue(new Blob(['photo'], { type: 'image/png' }));
  const view = render(() => <Media owner={owner()} mode={mode} works={works()} close={() => {}}
    capture={capture} point={point} removeWork={remove}/>);
  flush();
  return { ...view, change, point, remove, capture };
}

function click(name: string) {
  fireEvent.click(screen.getByRole('button', { name }));
  flush();
}

test('作品の保存・共同注視と削除確認、開いた作品が消えた場合の後始末', () => {
  const { point, remove } = mount('works', [work]);
  click('花');
  expect(screen.getByRole('link', { name: 'ダウンロード' })).toHaveAttribute('download', '花.svg');
  fireEvent.keyDown(screen.getByRole('button', { name: 'ヒメと見る位置を指す' }), { key: 'ArrowRight' });
  expect(point).toHaveBeenCalledOnce();
  vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  click('削除');
  expect(remove).not.toHaveBeenCalled();
  click('削除');
  expect(remove).toHaveBeenCalledWith('a');
  expect(screen.queryByRole('img')).toBeNull();
  expect(revoke).toHaveBeenCalledWith('blob:photo');
});

test('作品の保存上限を知らせる', () => {
  mount('works', Array.from({ length: WORK_LIMIT }, (_, index) => ({ ...work, id: String(index) })));
  expect(screen.getByRole('status')).toHaveTextContent(String(WORK_LIMIT));
});

test('ローカル写真は別のメディアに切り替えると解放し、非対応データを再生しない', () => {
  mount('share');
  const picker = screen.getByLabelText('一緒に楽しむファイル');
  const open = (name: string, type: string) => {
    fireEvent.change(picker, { target: { files: [new File(['local'], name, { type })] } });
    flush();
  };
  open('海.png', 'image/png');
  expect(screen.getByRole('img', { name: '海.png' })).toHaveAttribute('src', 'blob:photo');
  open('曲.mp3', 'audio/mpeg');
  expect(screen.queryByRole('img')).toBeNull();
  expect(screen.getByLabelText('曲.mp3')).toHaveAttribute('controls');
  expect(revoke).toHaveBeenCalledOnce();
  open('list.m3u8', 'application/vnd.apple.mpegurl');
  expect(screen.getByRole('alert')).toHaveTextContent('この形式には対応していません');
  expect(screen.queryByLabelText('曲.mp3')).toBeNull();
});

test('画面選択中にアカウントを切り替えたら取得したトラックを破棄する', async () => {
  const stop = vi.fn();
  const share = vi.fn().mockResolvedValue({ getTracks: () => [{ stop }] });
  vi.stubGlobal('navigator', { mediaDevices: { getDisplayMedia: share } });
  const { change } = mount('share');
  expect(share).not.toHaveBeenCalled();
  click('画面を共有');
  change('next');
  flush();
  await waitFor(() => expect(stop).toHaveBeenCalledOnce());
  expect(screen.queryByText('画面を共有中')).toBeNull();
});

test('共有中にパネルを閉じるとトラックを停止する', async () => {
  const track = { stop: vi.fn(), addEventListener: vi.fn() };
  const share = vi.fn().mockResolvedValue({ getTracks: () => [track], getVideoTracks: () => [track] });
  vi.stubGlobal('navigator', { mediaDevices: { getDisplayMedia: share } });
  const view = mount('share');
  click('画面を共有');
  await screen.findByText('画面を共有中');
  view.unmount();
  expect(track.stop).toHaveBeenCalledOnce();
});

test('写真を本人のアルバムへ保存し確認後に削除する', async () => {
  vi.spyOn(album, 'photoIds').mockResolvedValue([]);
  const save = vi.spyOn(album, 'savePhoto').mockResolvedValue('100-test');
  const remove = vi.spyOn(album, 'removePhoto').mockResolvedValue(undefined);
  mount('album');
  await screen.findByText('写真はまだありません。');
  click('部屋を撮影');
  await screen.findByRole('img');
  expect(save).toHaveBeenCalledWith('me', expect.any(Blob));
  vi.spyOn(window, 'confirm').mockReturnValue(true);
  click('削除');
  await screen.findByText('写真はまだありません。');
  expect(remove).toHaveBeenCalledWith('me', '100-test');
});
