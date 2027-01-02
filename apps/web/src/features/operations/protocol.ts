/** A request is actionable only for the socket generation on which it was observed.
 * The server owns all correlation fields. Never infer a destination or substitute
 * the original text when the candidate is missing.
 */
import type { Edits, Redaction } from './maskingDraft';

export type Data = Record<string, unknown>;

export function record(value: unknown): value is Data {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

export function nonempty(value: unknown): value is string {
  return typeof value === 'string' && !!value.trim();
}

function integer(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0;
}

function jsonTree(value: unknown, depth = 0): boolean {
  if (depth > 12) return false;
  if (Array.isArray(value)) return value.every(item => jsonTree(item, depth + 1));
  if (record(value)) return Object.entries(value).every(([key, item]) => !!key && jsonTree(item, depth + 1));
  return value === null || typeof value === 'string' || typeof value === 'boolean' || Number.isFinite(value);
}

type Action = { tool: string; arguments: Data; dynamic_fields: string[] };

const only = (row: Data, names: string[]) => Object.keys(row).every(key => names.includes(key));

function previewOf(data: Data) {
  const binding = data.plan_binding;
  const preview = data.material_action_preview;
  const digests = ['plan_digest', 'action_digest', 'material_action_preview_digest'];
  const fields = ['plan_id', 'context_selection_hash', 'evidence_hash_set_digest', ...digests];
  if (!integer(data.revision) || data.revision !== data.plan_revision ||
      !record(binding) || !only(binding, [...fields, 'revision']) ||
      binding.revision !== data.revision || !fields.every(key => nonempty(binding[key])) ||
      !digests.every(key => data[key] === binding[key]) ||
      !record(preview) || !only(preview, ['version', 'actions', 'action_count']) ||
      preview.version !== 1 || !integer(preview.action_count) || preview.action_count > 32 ||
      !Array.isArray(preview.actions) || preview.action_count !== preview.actions.length) return null;
  const actions: Action[] = [];
  for (const action of preview.actions) {
    if (!record(action) || !only(action, ['index', 'tool', 'arguments', 'dynamic_fields']) ||
        action.index !== actions.length || !nonempty(action.tool) ||
        !record(action.arguments) || !jsonTree(action.arguments) ||
        !Array.isArray(action.dynamic_fields) ||
        !action.dynamic_fields.every(f => nonempty(f) && !f.includes('.') && !f.includes('[') && !f.includes(']'))) return null;
    actions.push({ tool: action.tool, arguments: action.arguments, dynamic_fields: action.dynamic_fields });
  }
  return { actions, binding };
}

function parseReview(data: Data) {
  if (data.contract_version !== 2 || !nonempty(data.review_nonce) || !nonempty(data.binding_digest) ||
      !nonempty(data.destination) || !nonempty(data.action) || !nonempty(data.transport) ||
      !nonempty(data.candidate_payload) || !nonempty(data.original_payload) ||
      !['provider', 'tool', 'model', 'description', 'source_kind', 'risk_level', 'semantic_status', 'warning']
        .every(key => !(key in data) || typeof data[key] === 'string') ||
      ('notify' in data && typeof data.notify !== 'boolean') ||
      (data.masking_status !== 'MASKING_APPLIED' && data.masking_status !== 'MASKING_UNNECESSARY') ||
      !Array.isArray(data.redaction_findings)) return null;
  const findings: string[] = [];
  for (const item of data.redaction_findings) {
    if (!record(item) || !nonempty(item.category) || !nonempty(item.placeholder)) return null;
    findings.push(item.category + ' → ' + item.placeholder);
  }
  const redactions: Redaction[] = [];
  for (const item of Array.isArray(data.redaction_map) ? data.redaction_map : []) {
    if (!record(item) || !nonempty(item.placeholder) || !nonempty(item.original) || !nonempty(item.category)) return null;
    redactions.push({ placeholder: item.placeholder, original: item.original, category: item.category,
      restorable: item.restorable === true });
  }
  return {
    redactions,
    manualStart: integer(data.manual_alias_start) ? data.manual_alias_start : 1,
    kind: 'review' as const, candidate: data.candidate_payload, original: data.original_payload,
    nonce: data.review_nonce, digest: data.binding_digest, destination: data.destination,
    transport: data.transport, action: data.action, provider: [data.provider, data.model].filter(nonempty).join(' / '),
    description: typeof data.description === 'string' ? data.description : '',
    warning: typeof data.warning === 'string' ? data.warning : '',
    risk: [data.risk_level, data.semantic_status, data.source_kind].filter(nonempty).join(' · '),
    masked: data.masking_status === 'MASKING_APPLIED', findings,
  };
}

export function interaction(type: string, data: Data) {
  if (type === 'external_model_prompt_request') return parseReview(data);
  if (type === 'external_llm_permission_request' || type === 'tool_permission_request') {
    if ('tool_args' in data && data.tool_args != null && !record(data.tool_args)) return null;
    const options = Array.isArray(data.scope_options) ? data.scope_options : ['once'];
    return {
      kind: 'tool' as const,
      name: nonempty(data.tool_name) ? data.tool_name : 'ツール',
      description: nonempty(data.description) ? data.description : 'ツールの実行を許可しますか？',
      args: record(data.tool_args) ? data.tool_args : {},
      once: options.includes('once') || !options.includes('session'),
      session: options.includes('session'),
    };
  }
  if (type === 'ask_user_question_request') {
    if (!nonempty(data.question) || !Number.isSafeInteger(data.revision) || Number(data.revision) < 0) return null;
    const choices = Array.isArray(data.choices) && data.input_type !== 'free_text' ? data.choices.filter(nonempty) : [];
    return {
      kind: 'question' as const, question: data.question, choices, multiple: data.allow_multiple === true,
      free: data.input_type === 'free_text' || data.input_type === 'choices_with_free_text' || data.allow_free_text !== false,
    };
  }
  if (type === 'plan_approval_request') {
    return {
      kind: 'plan' as const,
      summary: nonempty(data.summary) ? data.summary : '計画の内容を確認してください。',
      plan: typeof data.plan_text === 'string' ? data.plan_text : '',
      preview: previewOf(data),
    };
  }
  return null;
}

export type Pending = {
  sessionId: string;
  id: string;
  revision: number;
  expires: number | null;
  item: NonNullable<ReturnType<typeof interaction>>;
};

export type Decision =
  | { action: 'approve' | 'cancel' }
  | { action: 'session' }
  | { action: 'submit'; text: string; choices: string[]; edits?: Edits | undefined };

/** A plan and a redacted payload have distinct proof requirements. */
export function responseFor(request: Pending, decision: Decision) {
  const { item, revision } = request;
  const envelope = (type: string, payload: Data) => ({
    type, data: { ...payload, request_id: request.id, session_id: request.sessionId },
  });
  const deny = decision.action === 'cancel';
  switch (item.kind) {
    case 'tool': {
      if (decision.action === 'submit' ||
          (decision.action === 'session' && !item.session) ||
          (decision.action === 'approve' && !item.once)) return null;
      return envelope('external_llm_permission_response', {
        approved: !deny, scope: decision.action === 'session' ? 'session' : 'once',
      });
    }
    case 'review': {
      if (!deny && (decision.action !== 'submit' || !decision.text.trim())) return null;
      return envelope('external_model_prompt_response', {
        contract_version: 2, review_nonce: item.nonce, binding_digest: item.digest,
        approved: !deny, final_payload: decision.action === 'submit' ? decision.text : '',
        ...decision.action === 'submit' && decision.edits ? { review_edits: decision.edits } : {},
      });
    }
    case 'question': {
      if (deny) return envelope('ask_user_question_response', { action: 'cancel', cancelled: true, revision });
      if (decision.action !== 'submit' || (!item.free && decision.text) ||
          (!item.multiple && decision.choices.length > 1) ||
          decision.choices.some(choice => !item.choices.includes(choice)) ||
          (!decision.text.trim() && !decision.choices.length)) return null;
      return envelope('ask_user_question_response', {
        action: 'answer', answer: decision.text, selected_choices: decision.choices, revision,
      });
    }
    case 'plan': {
      const type = 'plan_approval_response';
      if (deny) return envelope(type, { action: 'cancel', cancelled: true, revision });
      if (decision.action === 'submit' && decision.text.trim()) {
        return envelope(type, { action: 'feedback', feedback: decision.text, plan_text: item.plan, revision });
      }
      if (decision.action !== 'approve' || !item.preview) return null;
      const binding = item.preview.binding;
      return envelope(type, { action: 'approve', revision, plan_text: item.plan,
        plan_binding: binding, action_digest: binding.action_digest,
        material_action_preview_digest: binding.material_action_preview_digest });
    }
  }
}
