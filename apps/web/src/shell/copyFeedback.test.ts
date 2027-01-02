import { expect, test, vi } from 'vitest';
import { copyWithFeedback, showFeedback } from './copyFeedback';

const shown = () => [...document.querySelectorAll('[role=status],[role=alert]')].map(item => item.querySelector('span')?.textContent);

test('続いている作業の通知は終わるまで残り、一時的な通知は新しい1件だけを出して自動で消す', () => {
  vi.useFakeTimers();
  try {
    const upload = showFeedback('送信中 0%', { persist: true, busy: true });
    showFeedback('コピーしました');
    const failed = vi.fn();
    showFeedback('保存できません', { alert: true, actions: [{ label: '再試行', run: failed }] });
    expect(shown()).toEqual(['送信中 0%', '保存できません']);
    upload.update('送信中 50%');
    vi.advanceTimersByTime(9999);
    expect(shown()).toEqual(['送信中 50%', '保存できません']);
    vi.advanceTimersByTime(1);
    expect(shown()).toEqual(['送信中 50%']);
    showFeedback('保存できません', { alert: true, actions: [{ label: '再試行', run: failed }] });
    [...document.querySelectorAll('button')].find(button => button.textContent === '再試行')!.click();
    expect(failed).toHaveBeenCalledOnce();
    upload.dismiss();
    expect(shown()).toEqual([]);
    upload.update('送信中 100%');
    expect(document.body.textContent).not.toContain('送信中');
  } finally {
    vi.useRealTimers();
  }
});

test('コピー完了まで成功を出さず、最後の結果だけを3秒間表示する', async () => {
  vi.useFakeTimers();
  const pending = Promise.withResolvers<void>();
  const writeText = vi.fn().mockReturnValueOnce(pending.promise).mockResolvedValue(undefined);
  vi.stubGlobal('navigator', {clipboard:{writeText}});
  try {
    const first = copyWithFeedback('a','最初');
    expect(document.body.textContent).not.toContain('最初');
    await copyWithFeedback('b','次');
    pending.resolve();
    await first;
    expect(document.body.textContent).not.toContain('最初');
    expect(document.body.textContent).toContain('次');
    vi.advanceTimersByTime(2000);
    await copyWithFeedback('c','最後');
    vi.advanceTimersByTime(2999);
    expect(document.body.textContent).not.toContain('次');
    expect(document.body.textContent).toContain('最後');
    vi.advanceTimersByTime(1);
    expect(document.querySelector('[role=status]')).toBeNull();
    writeText.mockRejectedValueOnce(new Error('拒否'));
    await expect(copyWithFeedback('d','失敗時は非表示')).rejects.toThrow('拒否');
    expect(document.querySelector('[role=status]')).toBeNull();
  } finally {
    vi.runOnlyPendingTimers();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});
