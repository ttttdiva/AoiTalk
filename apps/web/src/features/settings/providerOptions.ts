import type { components } from '../../openapi';
import type { CatalogData } from './Models';
import { readableProvider } from './selection';

type Option = components['schemas']['ModelSelectionOption'];

/** 候補の条件。route は候補と順序を持つ用途（コード、レビューなど）。 */
export type PickerPurpose = 'summarize' | 'vision' | 'clip' | 'route';

export type ProviderGroup = {
  id: string;
  /** 提供元を並べて見分ける時の名前 */
  label: string;
  /** 料金を隣に出す行での名前 */
  short: string;
};

export type BlockedProvider = Pick<ProviderGroup, 'id' | 'label'> & { reason: string };

const localProviders = new Set(['openai_compatible_local', 'ollama', 'sglang']);

/**
 * 無料で送る経路が無い提供元。src/services/model_selection.py の _METERED と同じ並び。
 * 表示する理由にだけ使い、選べるかどうかはサーバーが返す候補で決める。
 */
const meteredProviders = new Set([
  'deepinfra', 'deepseek', 'kimi', 'anthropic', 'gemini',
  // edition:personal begin free-team
  'hiapi',
  // edition:personal end free-team
  'vercel-credits',
]);

/** Gemini の無料枠は AoiTalk のプールとして届くので、利用者が探す名前でまとめる。 */
export function providerGroup(item: { provider: string; model: string }): ProviderGroup {
  // edition:personal begin free-team
  if (item.provider === 'routing-profile' && item.model.startsWith('gemini-free:')) {
    return { id: 'gemini-free', label: 'Gemini（無料枠）', short: 'Gemini' };
  }
  // edition:personal end free-team
  const label = item.provider === 'gemini' ? 'Gemini API' : readableProvider(item.provider);
  return { id: item.provider, label, short: label };
}

const unsupported: Record<PickerPurpose, string> = {
  summarize: '状態分析に非対応',
  vision: '画像の読み取りに非対応',
  clip: '取り込みに非対応',
  route: 'この用途に非対応',
};

/** サーバーの候補にはあるが、この用途では選べない理由。 */
function listedReason(items: Option[], purpose: PickerPurpose): string {
  const live = items.filter(item => !item.disabled_by);
  if (!live.length) return items.some(item => item.disabled_by === 'provider') ? '停止中' : 'モデルを停止中';
  if (purpose === 'route' && live.some(item => item.route)) return '追加済み';
  if (purpose === 'summarize' && live.every(item => item.billing === 'paid')) return '従量課金は対象外';
  return unsupported[purpose];
}

/** サーバーが候補に入れなかった提供元の理由。判別できない時は、言える範囲だけを返す。 */
function missingReason(
  provider: CatalogData['providers'][number],
  purpose: PickerPurpose,
  hidden: boolean,
  localOnly: boolean,
): string {
  const { id, settings } = provider;
  const local = localProviders.has(id);
  if (hidden) return '非表示に設定';
  if (provider.disabled_by) return '停止中';
  if (provider.available === false) return '利用不可';
  if (localOnly && !local) return '外部送信をしない設定';
  if (purpose === 'summarize') {
    if (meteredProviders.has(id)) return '従量課金は対象外';
    if (id === 'routing-profile' || id.endsWith('-cli')) return unsupported.summarize;
  }
  if (id === 'routing-profile') return '無料枠が未登録または停止中';
  if (id === 'vercel-credits') return 'この用途に非対応';
  if (local) return 'モデル未検出';
  if (id.endsWith('-cli')) return '未導入または未接続';
  if (settings?.api_key_configured === false && settings.key_required !== false) return 'APIキー未設定';
  if (meteredProviders.has(id)) {
    return settings?.api_key_configured ? '従量課金が未許可' : 'APIキーまたは従量課金の許可なし';
  }
  return '未接続または対象外';
}

export function blockedProviders(input: {
  /** サーバーが返した候補の全部 */
  all: Option[];
  /** この用途で選べる候補 */
  selectable: Option[];
  purpose: PickerPurpose;
  catalog?: CatalogData | undefined;
  localOnly?: boolean | undefined;
}): BlockedProvider[] {
  const open = new Set(input.selectable.map(item => providerGroup(item).id));
  const listed = new Map<string, { group: ProviderGroup; items: Option[] }>();
  for (const item of input.all) {
    const group = providerGroup(item);
    const entry = listed.get(group.id);
    if (entry) entry.items.push(item);
    else listed.set(group.id, { group, items: [item] });
  }
  const result: BlockedProvider[] = [];
  for (const [id, { group, items }] of listed) {
    if (!open.has(id)) result.push({ id, label: group.label, reason: listedReason(items, input.purpose) });
  }
  const hidden = new Set(input.catalog?.provider_visibility?.hidden_provider_ids ?? []);
  for (const provider of input.catalog?.providers ?? []) {
    const reason = missingReason(provider, input.purpose, hidden.has(provider.id), !!input.localOnly);
    // edition:personal begin free-team
    if (provider.id === 'routing-profile' && !listed.has('gemini-free')) {
      result.push({ id: 'gemini-free', label: 'Gemini（無料枠）', reason });
    }
    // edition:personal end free-team
    if (listed.has(provider.id)) continue;
    const label = provider.id === 'gemini' ? 'Gemini API' : readableProvider(provider.id);
    result.push({ id: provider.id, label: label === provider.id ? provider.label || label : label, reason });
  }
  return result;
}
