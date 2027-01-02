import type { Schema } from '../../operations/domain';
import { accountInScope, type Account, type Scope } from '../../apps/sns/media';
import { nonempty } from '../../operations/protocol';

export type Preview=Schema['MediaBridgeConnectionPreviewResponse'];
export type Request=Schema['MediaBridgeConnectionPreviewRequest'];
export type Receipt=Schema['MediaBridgeConnectionReceipt'];
export type Save=Schema['MediaBridgeConnectionSaveResponse'];
type Context=Schema['MediaBridgeBrowserContext'];
const uuid=(value:string)=>/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/u.test(value) &&
  value!=='00000000-0000-0000-0000-000000000000';
const manual=(entry:Preview|Save)=>entry?.mode==='bridge_manual' && entry.official_api_verified===false && entry.publication_confirmed===false;
export const validRef=(platform:string,handle:string)=>platform==='x'?/^@[a-zA-Z0-9_]{1,15}$/u.test(handle):
  platform==='youtube' && /^UC[A-Za-z0-9_-]{22}$/u.test(handle);
const validContext=(item:Context)=>item && Object.keys(item).length===2 && uuid(item.context_id) && uuid(item.context_epoch);
export const label=(text?:string|null)=>!!text?.trim() && text.trim().length<=80;
function sameConnection(row:Preview|Receipt,account:Account,input:Request|Preview) {
  return row.owner_user_id===input.owner_user_id && row.project_id===input.project_id && row.persona_id===input.persona_id &&
    row.platform===account.platform && row.platform_account_id===account.id && row.account_ref===input.account_ref &&
    row.device_id===input.device_id && row.tab_id===input.tab_id && row.browser_context_label===input.browser_context_label &&
    row.google_account_label===input.google_account_label && validContext(row.browser_context);
}
export function previewMatches(value:Preview,account:Account,scope:Scope,input:Request) {
  return accountInScope(account,scope) && account.project_id===input.project_id && account.persona_id===input.persona_id &&
    account.owner_user_id===input.owner_user_id && manual(value) && sameConnection(value,account,input) &&
    validRef(account.platform,input.account_ref) && label(input.browser_context_label) &&
    (account.platform==='youtube'?label(input.google_account_label):input.google_account_label===null) &&
    value.platform_account_revision_id===input.expected_account_revision_id && value.platform_account_revision_hash===input.expected_account_revision_hash &&
    account.current_revision.id===input.expected_account_revision_id && account.current_revision.content_hash===input.expected_account_revision_hash &&
    nonempty(value.persona_display_name) && nonempty(value.account_display_name) && nonempty(value.preview_token) &&
    Date.parse(value.expires_at)>Date.parse(value.checked_at) && Date.parse(value.expires_at)>Date.now();
}
export function receiptMatches(value:Save,account:Account,scope:Scope,previous:Preview) {
  const row=value?.binding_receipt, result=value?.account;
  return !!row && !!result && value.readback_binding_matches===true && manual(value) && sameConnection(row,account,previous) &&
    validContext(previous.browser_context) && row.browser_context.context_id===previous.browser_context.context_id &&
    row.browser_context.context_epoch===previous.browser_context.context_epoch && Number.isSafeInteger(row.connection_version) &&
    row.connection_version>0 && Number.isFinite(Date.parse(row.saved_at)) && accountInScope(result,scope) && result.id===account.id &&
    result.account_ref===previous.account_ref && result.platform===previous.platform && result.status==='active' &&
    nonempty(result.connection_id) && result.connection_id===row.connection_id && nonempty(result.current_revision.id) &&
    result.current_revision.id!==previous.platform_account_revision_id && result.current_revision.id===row.binding_revision_id &&
    result.current_revision.content_hash===row.account_revision_hash;
}
