export type WorkRuleOperation = 'add' | 'update' | 'delete';
export type WorkRuleProposalStatus = 'pending' | 'confirmed' | 'rejected' | 'reverted';
export type WorkRuleScopeKind = 'global' | 'project' | 'file_type' | 'work_type';

export interface WorkRuleProposalPayload {
  proposal_id: string;
  operation: WorkRuleOperation;
  status: WorkRuleProposalStatus;
  rule_text: string;
  previous_rule_text?: string | null;
  target_rule_id?: string | null;
  scope_kind: WorkRuleScopeKind;
  scope_label: string;
  project_id?: string | null;
  project_name?: string | null;
  file_type?: string | null;
  work_type?: string | null;
  storage_path?: string | null;
  ambiguity_note?: string | null;
  conflict_summary?: string | null;
  confirmation_text?: string | null;
  can_undo?: boolean;
  applied_rule_id?: string | null;
  updated_at?: string | null;
}

export interface WorkRuleConfirmBody {
  rule_text?: string | null;
  scope_kind?: WorkRuleScopeKind | null;
  project_id?: string | null;
  file_type?: string | null;
  work_type?: string | null;
  storage_path?: string | null;
}

export interface WorkRuleConfirmResponse {
  proposal: WorkRuleProposalPayload;
  confirmation_text: string;
}

export interface WorkRuleActionResponse {
  proposal: WorkRuleProposalPayload;
  message: string;
}

export function isWorkRuleProposal(value: unknown): value is WorkRuleProposalPayload {
  if (!value || typeof value !== 'object') return false;
  const raw = value as Record<string, unknown>;
  return typeof raw.proposal_id === 'string' && raw.proposal_id.length > 0 && typeof raw.rule_text === 'string';
}
