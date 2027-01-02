import { describe, expect, it, vi, beforeEach } from 'vitest';
import { flush } from 'solid-js';
import { render } from '@solidjs/web';
import { WorkRuleCard } from './WorkRuleCard';
import type { WorkRuleProposalPayload } from './types';
import * as workRuleApi from './api';

function makeProposal(overrides: Partial<WorkRuleProposalPayload> = {}): WorkRuleProposalPayload {
  return {
    proposal_id: 'prop-1',
    operation: 'add',
    status: 'pending',
    rule_text: '生成した画像は今後 01_images/generated フォルダに保存する',
    scope_kind: 'file_type',
    scope_label: 'ファイル種別: 画像',
    file_type: 'image',
    storage_path: '01_images/generated',
    can_undo: false,
    ...overrides,
  };
}

function mountCard(proposal: WorkRuleProposalPayload, onUpdated?: (p: WorkRuleProposalPayload) => void) {
  const host = document.createElement('div');
  document.body.appendChild(host);
  const dispose = render(() => <WorkRuleCard proposal={proposal} onUpdated={onUpdated} />, host);
  flush();
  return {
    host,
    cleanup: () => {
      dispose();
      host.remove();
    },
  };
}

describe('WorkRuleCard', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('confirms on はい and shows confirmation text with 元に戻す', async () => {
    const confirmed: WorkRuleProposalPayload = makeProposal({
      status: 'confirmed',
      confirmation_text: 'ファイル種別: 画像 のルールとして保存しました（保存先: 01_images/generated）。',
      can_undo: true,
    });
    const confirmSpy = vi.spyOn(workRuleApi, 'confirmWorkRuleProposal').mockResolvedValue({
      proposal: confirmed,
      confirmation_text: confirmed.confirmation_text!,
    });
    const onUpdated = vi.fn();
    const { host, cleanup } = mountCard(makeProposal(), onUpdated);

    const yesBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === 'はい');
    expect(yesBtn).toBeTruthy();
    yesBtn!.click();
    await Promise.resolve();
    await Promise.resolve();
    flush();

    expect(confirmSpy).toHaveBeenCalledWith('prop-1', undefined);
    expect(onUpdated).toHaveBeenCalledWith(expect.objectContaining({ status: 'confirmed' }));
    expect(host.textContent).toContain('ファイル種別: 画像 のルールとして保存しました');
    expect(host.textContent).toContain('元に戻す');
    cleanup();
  });

  it('rejects on いいえ without saving', async () => {
    const rejected = makeProposal({ status: 'rejected' });
    const rejectSpy = vi.spyOn(workRuleApi, 'rejectWorkRuleProposal').mockResolvedValue({
      proposal: rejected,
      message: '保存しませんでした。',
    });
    const { host, cleanup } = mountCard(makeProposal());

    const noBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === 'いいえ');
    expect(noBtn).toBeTruthy();
    noBtn!.click();
    await Promise.resolve();
    await Promise.resolve();
    flush();

    expect(rejectSpy).toHaveBeenCalledWith('prop-1');
    expect(host.textContent).toContain('保存しませんでした。');
    cleanup();
  });

  it('supports 文面を直す inline edit and confirms edited text', async () => {
    const updated = makeProposal({
      status: 'confirmed',
      rule_text: '生成画像は assets/img へ保存する',
      storage_path: 'assets/img',
      confirmation_text: '更新して保存しました。',
      can_undo: true,
    });
    const confirmSpy = vi.spyOn(workRuleApi, 'confirmWorkRuleProposal').mockResolvedValue({
      proposal: updated,
      confirmation_text: updated.confirmation_text!,
    });
    const { host, cleanup } = mountCard(makeProposal());

    const editBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === '文面を直す');
    editBtn!.click();
    flush();

    const textarea = host.querySelector('textarea') as HTMLTextAreaElement;
    expect(textarea).toBeTruthy();
    textarea.value = '生成画像は assets/img へ保存する';
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
    const storageInput = host.querySelector('input[type="text"]') as HTMLInputElement;
    storageInput.value = 'assets/img';
    storageInput.dispatchEvent(new Event('input', { bubbles: true }));
    flush();

    const saveBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === 'この内容で確定');
    saveBtn!.click();
    await Promise.resolve();
    await Promise.resolve();
    flush();

    expect(confirmSpy).toHaveBeenCalledWith('prop-1', expect.objectContaining({
      rule_text: '生成画像は assets/img へ保存する',
      storage_path: 'assets/img',
    }));
    expect(host.textContent).toContain('確定済み');
    cleanup();
  });

  it('reverts a confirmed rule on 元に戻す', async () => {
    const reverted = makeProposal({ status: 'reverted', can_undo: false });
    const undoSpy = vi.spyOn(workRuleApi, 'undoWorkRuleProposal').mockResolvedValue({
      proposal: reverted,
      message: '直前の変更を元に戻しました。',
    });
    const { host, cleanup } = mountCard(makeProposal({
      status: 'confirmed',
      confirmation_text: '保存しました。',
      can_undo: true,
    }));

    const undoBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === '元に戻す');
    expect(undoBtn).toBeTruthy();
    undoBtn!.click();
    await Promise.resolve();
    await Promise.resolve();
    flush();

    expect(undoSpy).toHaveBeenCalledWith('prop-1');
    expect(host.textContent).toContain('直前の変更を元に戻しました。');
    cleanup();
  });

  it('retains changes and previous text without supplemental instructions', () => {
    const { host, cleanup } = mountCard(makeProposal({
      operation: 'update',
      previous_rule_text: '生成画像は old_images に保存する',
      conflict_summary: '既存の画像保存先ルールを新しいフォルダへ差し替えます。',
      ambiguity_note: '今回だけの指定であれば「いいえ」を選んでください。',
    }));

    expect(host.textContent).toContain('ルール変更・統合');
    expect(host.textContent).toContain('生成画像は old_images に保存する');
    expect(host.textContent).toContain('既存の画像保存先ルールを新しいフォルダへ差し替えます。');
    expect(host.textContent).not.toContain('今回だけの指定であれば「いいえ」を選んでください。');
    cleanup();
  });

  it('edits scope_kind to file_type and submits file_type value', async () => {
    const confirmed = makeProposal({ status: 'confirmed', scope_kind: 'file_type', file_type: 'pdf' });
    const confirmSpy = vi.spyOn(workRuleApi, 'confirmWorkRuleProposal').mockResolvedValue({
      proposal: confirmed,
      confirmation_text: '保存しました。',
    });
    const { host, cleanup } = mountCard(makeProposal({ scope_kind: 'global', file_type: null }));

    const editBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === '文面を直す');
    editBtn!.click();
    flush();

    const select = host.querySelector('select') as HTMLSelectElement;
    select.value = 'file_type';
    select.dispatchEvent(new Event('change', { bubbles: true }));
    flush();

    const fileTypeInput = Array.from(host.querySelectorAll('label')).find(label => label.textContent === 'ファイル種別')?.querySelector('input') as HTMLInputElement;
    expect(fileTypeInput).toBeTruthy();
    fileTypeInput.value = 'pdf';
    fileTypeInput.dispatchEvent(new Event('input', { bubbles: true }));
    flush();

    const saveBtn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === 'この内容で確定');
    saveBtn!.click();
    await Promise.resolve();
    await Promise.resolve();
    flush();

    expect(confirmSpy).toHaveBeenCalledWith('prop-1', expect.objectContaining({
      scope_kind: 'file_type',
      file_type: 'pdf',
    }));
    cleanup();
  });
});
