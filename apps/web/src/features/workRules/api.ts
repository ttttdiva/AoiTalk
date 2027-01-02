import { api, json } from '../../platform';
import type { WorkRuleActionResponse, WorkRuleConfirmBody, WorkRuleConfirmResponse } from './types';

const BASE = '/api/work-rules/proposals';

export function confirmWorkRuleProposal(
  proposalId: string,
  body?: WorkRuleConfirmBody,
): Promise<WorkRuleConfirmResponse> {
  return api<WorkRuleConfirmResponse>(`${BASE}/${encodeURIComponent(proposalId)}/confirm`, json('POST', body ?? {}));
}

export function rejectWorkRuleProposal(proposalId: string): Promise<WorkRuleActionResponse> {
  return api<WorkRuleActionResponse>(`${BASE}/${encodeURIComponent(proposalId)}/reject`, json('POST', {}));
}

export function undoWorkRuleProposal(proposalId: string): Promise<WorkRuleActionResponse> {
  return api<WorkRuleActionResponse>(`${BASE}/${encodeURIComponent(proposalId)}/undo`, json('POST', {}));
}
