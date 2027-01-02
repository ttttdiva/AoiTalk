import { ApiError } from '../../../platform';
import type { Schema } from '../../operations/domain';

export type Person = Schema['PersonaDetailResponse'];
export type PersonVersion = Schema['PersonaRevisionResponse'];
export type Account = Schema['PlatformAccountSummaryResponse'];
export type Portfolio = Schema['BrandPortfolioResponse'];
export type Content = Schema['ContentItemDetailResponse'];
export type Platform = Schema['MediaPlatform'];
export type Variant = Schema['ContentVariantRevisionResponse'];
export type Scope = { owner: string; project: string; person: string; revision: string; hash: string };

export const mediaLabels: Record<Platform,string> = {
  x: 'X', pixiv: 'pixiv', youtube: 'YouTube', instagram: 'Instagram', tiktok: 'TikTok',
  dlsite: 'DLsite', fanza: 'FANZA', patreon: 'Patreon',
};
export const ids = (value: string) => value.split(/[\n,、]+/).map(v => v.trim()).filter(Boolean);
export const lines = (value: string) => value.split('\n').map(v => v.trim()).filter(Boolean);
export const digest = (value: unknown): value is string => typeof value === 'string' && /^[a-f\d]{64}$/.test(value);
export function productionList(portfolio: Portfolio, viewer: string | undefined, rows: Schema['PersonaSummaryResponse'][]) {
  if (!viewer || portfolio.owner_user_id !== viewer || !portfolio.brands) return [];
  const permitted = new Map(portfolio.brands.map(row => [row.persona?.id,row.project_id]));
  return rows.filter(row => row.owner_user_id === viewer && row.project_id && row.project_id !== portfolio.headquarters_project_id &&
    row.state !== 'archived' && permitted.get(row.id) === row.project_id &&
    row.current_revision.owner_user_id === viewer && row.current_revision.project_id === row.project_id &&
    row.current_revision.persona_id === row.id && digest(row.current_revision.content_hash));
}

export function scopeFor(person: Schema['PersonaSummaryResponse']): Scope {
  const version = person.current_revision;
  if (!person.id || !person.project_id || !person.owner_user_id || person.state === 'archived' ||
      version.persona_id !== person.id || version.project_id !== person.project_id ||
      version.owner_user_id !== person.owner_user_id || !version.id || !digest(version.content_hash)) {
    throw new ApiError(409, 'チャンネルの所有者、プロジェクト、版が一致しません。');
  }
  return { owner:person.owner_user_id,project:person.project_id,person:person.id,revision:version.id,hash:version.content_hash };
}

export function belongs(row: {owner_user_id:string;project_id?:string|null}, scope:Scope) {
  return row.owner_user_id === scope.owner && row.project_id === scope.project;
}

export function accountInScope(account: Account, scope:Scope) {
  const now = account.current_revision;
  return belongs(account,scope) && account.persona_id === scope.person &&
    !!now && belongs(now,scope) && now.platform_account_id === account.id && digest(now.content_hash);
}

export function scopedContent(row: Schema['ContentItemSummaryResponse'], scope: Scope) {
  return belongs(row,scope) && row.persona_revision_id === scope.revision && digest(row.content_hash);
}

export function checkVariant(variant: Variant, item: Content, account: Account | undefined, scope: Scope) {
  return scopedContent(item,scope) && belongs(variant,scope) &&
    variant.persona_revision_id === scope.revision && variant.persona_revision_hash === scope.hash &&
    variant.content_item_id === item.id && variant.content_item_hash === item.content_hash && digest(variant.content_hash) &&
    !!account && accountInScope(account,scope) && account.id === variant.platform_account_id &&
    account.current_revision.id === variant.platform_account_revision_id &&
    account.current_revision.content_hash === variant.platform_account_revision_hash && account.platform === variant.platform;
}

export function readyForReview(variant: Variant, view: Schema['ContentVariantReadinessResponse']) {
  return view.ready === true && view.content_variant_id === variant.content_variant_id && view.revision_id === variant.id &&
    view.revision_hash === variant.content_hash && view.qa_result === 'passed' && view.rights_result === 'cleared';
}

export function updateCharacter(source: PersonVersion, changes: Partial<Schema['MediaCharacterPatchRequest']>) {
  return { ...changes, expected_revision_id:source.id,expected_revision_version:source.version,
    expected_revision_content_hash:source.content_hash } satisfies Schema['MediaCharacterPatchRequest'];
}

export function testedIdentity(account: Account, credential?: Schema['MediaCredentialResponse'] | null) {
  return !!credential && credential.owner_user_id === account.owner_user_id && credential.project_id === account.project_id &&
    credential.platform_account_id === account.id && credential.platform === account.platform &&
    credential.account_ref === account.account_ref && credential.connection_type === 'oauth' && credential.status === 'verified' &&
    credential.verification_code === 'identity_match' && !!credential.last_verified_at && credential.capabilities.identity === 'available';
}

export function authorizationLink(account: Account, metadata: Schema['MediaOAuthMetadataResponse'], response: Schema['MediaOAuthStartResponse']) {
  const target = new URL(response.authorization_url);
  const source = {
    x:'https://x.com/i/oauth2/authorize',
    youtube:'https://accounts.google.com/o/oauth2/v2/auth',
  }[metadata.platform];
  if (!source || target.username || target.password || target.origin + target.pathname !== source || target.hash ||
      !target.searchParams.get('state') || !target.searchParams.get('redirect_uri') ||
      target.searchParams.get('redirect_uri') !== metadata.redirect_uri ||
      response.project_id !== account.project_id || response.platform_account_id !== account.id ||
      response.account_ref !== account.account_ref || response.platform !== account.platform ||
      metadata.platform !== account.platform || metadata.project_id !== account.project_id ||
      metadata.account_revision !== account.current_revision.version ||
      metadata.platform_account_id !== account.id || metadata.account_ref !== account.account_ref ||
      !metadata.configured || metadata.blockers.length || !(Date.parse(response.expires_at) > Date.now())) {
    throw new ApiError(409,'接続対象または公式の認証先を確認できませんでした。');
  }
  return target.href;
}

export const accountList = (scope: Pick<Scope,'project'|'person'>) => '/api/operations/media/platform-accounts?' + new URLSearchParams({
  project_id:scope.project,persona_id:scope.person,limit:'100',
});
