import { createMemo, createSignal, For, Show } from 'solid-js';
import type { components } from '../../openapi';
import type { ScreenProps } from '../../platform';
// edition:personal begin free-team
import { CreditAllowanceDisclosures, CreditAllowanceSummaryRow } from './CreditAllowance';
// edition:personal end free-team
// edition:personal begin personal-ai
import { DuetCreditForm } from './DuetCreditForm';
// edition:personal end personal-ai
import styles from './settings.module.css';
import css from './page.module.css';
import { Disclosure, Empty, Row, Source, StatusBadge, Table } from './Section';
import { Sources, useSources } from './source';
import { percentText, UsageMeter, usageStatus, usedPercent } from './UsageMeter';
import { dateTime, shortDateTime } from '../../shell/Read';

type Limits = components['schemas']['ProviderUsageLimitsResponse'];
type ProviderLimit = Limits['providers'][number];
type Window = components['schemas']['UsageWindow'];
type FreeTier = {
  success: boolean;
  enabled: boolean;
  utc_date: string;
  groups: { group: string; used_tokens: number; limit_tokens: number; remaining_tokens: number }[];
};

const statusLabel = {
  ok: '取得済み',
  stale: '前回値',
  unavailable: '取得不可',
  not_configured: '未設定',
  auth_required: '認証が必要',
  error: '取得エラー',
} as const;

const number = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 8 });
const unit = { usd: 'USD', percent: '%', requests: '件', tokens: 'トークン' };

type CachedSnapshot = { windows: Window[]; observed_at: string | null };
const lastKnownByProvider = new Map<string, CachedSnapshot>();

function quantity(window: Window, value: number | null | undefined) {
  if (value == null) return '未確認';
  return number.format(value) + (window.unit === 'percent' ? '' : ' ') + unit[window.unit ?? 'tokens'];
}

/** 枠の使用率。記録された値だけから求め、足りない時は null（不明）にする。 */
export function windowPercent(w: Window): number | null {
  const direct = usedPercent(w.used, w.limit);
  if (direct != null) return direct;
  if (w.used_percent != null) return Math.max(0, w.used_percent);
  if (w.unit === 'percent') {
    if (w.used != null) return Math.max(0, w.used);
    if (w.remaining != null) return Math.max(0, 100 - w.remaining);
  }
  if (w.remaining != null && w.limit != null) return usedPercent(w.limit - w.remaining, w.limit);
  return null;
}

type ProviderMeter = {
  label: string;
  percent: number | null;
  detail: string;
  status: { label: string; tone: 'ok' | 'warn' | 'error' | 'neutral' } | undefined;
  past: boolean;
  rank: number;
};

/** 提供元ごとに、いちばん使った枠を1本の棒にする。全部の枠は「提供元の内訳」に出す。 */
function providerMeters(limits: Limits): ProviderMeter[] {
  const meters: ProviderMeter[] = [];
  for (const provider of limits.providers) {
    if (provider.status === 'not_configured') continue;
    const snap = resolveProviderSnapshot(provider);
    let top: { window: Window; percent: number | null } | undefined;
    for (const window of snap.windows) {
      const percent = windowPercent(window);
      if (!top || (percent ?? -1) > (top.percent ?? -1)) top = { window, percent };
    }
    const label = top ? `${provider.label}（${formatWindowLabel(top.window).title}）` : provider.label;
    if (provider.status !== 'ok') {
      const when = snap.observedAt ? `${dateTime(snap.observedAt)} 時点` : '取得時刻未記録';
      meters.push({
        label,
        percent: top?.percent ?? null,
        detail: top
          ? `前回残り ${quantity(top.window, top.window.remaining)}（${when}）`
          : provider.detail_message || when,
        status: { label: statusLabel[provider.status], tone: toneForStatus(provider.status) },
        past: true,
        rank: top?.percent == null ? 3 : 2,
      });
      continue;
    }
    const status = top && usageStatus(top.percent, top.window.remaining);
    meters.push({
      label,
      percent: top?.percent ?? null,
      detail: top
        ? [`残り ${quantity(top.window, top.window.remaining)}`, top.window.resets_at && `更新 ${shortDateTime(top.window.resets_at)}`]
          .filter(Boolean).join(' ・ ')
        : '残量は未確認です。',
      status,
      past: false,
      rank: status?.tone === 'error' ? 0 : top?.percent == null ? 3 : 1,
    });
  }
  return meters.sort((a, b) => a.rank - b.rank || (b.percent ?? 0) - (a.percent ?? 0));
}

function resolveProviderSnapshot(provider: ProviderLimit): {
  windows: Window[];
  observedAt: string | null;
  fromCache: boolean;
} {
  const currentWindows = provider.windows ?? [];
  if (provider.status === 'ok' && currentWindows.length > 0) {
    lastKnownByProvider.set(provider.id, {
      windows: currentWindows,
      observed_at: provider.observed_at ?? null,
    });
    return { windows: currentWindows, observedAt: provider.observed_at ?? null, fromCache: false };
  }
  if (currentWindows.length > 0) {
    return { windows: currentWindows, observedAt: provider.observed_at ?? null, fromCache: false };
  }
  const cached = lastKnownByProvider.get(provider.id);
  if (cached && cached.windows.length > 0) {
    return { windows: cached.windows, observedAt: cached.observed_at, fromCache: true };
  }
  return { windows: [], observedAt: provider.observed_at ?? null, fromCache: false };
}

function toneForStatus(s: ProviderLimit['status']): 'ok' | 'warn' | 'error' | 'neutral' {
  if (s === 'ok') return 'ok';
  if (s === 'error' || s === 'auth_required') return 'error';
  if (s === 'stale' || s === 'unavailable') return 'warn';
  return 'neutral';
}

const KNOWN_WINDOW_KINDS: Record<string, string> = {
  rpd: '1日の回数',
  rpm: '1分の回数',
  tpd: '1日のトークン',
  tpm: '1分のトークン',
  daily: '1日枠',
  weekly: '週次枠',
  monthly: '月次枠',
  '5h': '5時間枠',
};

const KNOWN_FREE_TIER_GROUPS: Record<string, string> = {
  '1m': 'Sol 枠',
  '10m': 'Luna 枠',
};

const MODEL_WORD_CASE: Record<string, string> = {
  gemini: 'Gemini',
  gpt: 'GPT',
  claude: 'Claude',
  llama: 'Llama',
  qwen: 'Qwen',
  gemma: 'Gemma',
  pro: 'Pro',
  flash: 'Flash',
  lite: 'Lite',
  mini: 'Mini',
  nano: 'Nano',
  opus: 'Opus',
  sonnet: 'Sonnet',
  haiku: 'Haiku',
  duet: 'Duet',
  hydrogen: 'Hydrogen',
  helium: 'Helium',
  carbon: 'Carbon',
  oxygen: 'Oxygen',
};

const hasJapanese = (value: string) => /[\u3040-\u30ff\u3400-\u9fff]/.test(value);

function humanizeModelSlug(slug: string): string {
  const parts = slug
    .trim()
    .split(/[-_]+/)
    .filter(Boolean);
  if (!parts.length) return '';
  return parts
    .map(part => {
      const lower = part.toLowerCase();
      if (MODEL_WORD_CASE[lower]) return MODEL_WORD_CASE[lower];
      if (/^\d+(\.\d+)?$/.test(part)) return part;
      return part.charAt(0).toUpperCase() + part.slice(1);
    })
    .join(' ');
}

export function formatFreeTierGroupLabel(raw: string): { title: string; raw?: string } {
  const trimmed = (raw ?? '').trim();
  if (!trimmed) return { title: '無料枠' };
  if (hasJapanese(trimmed)) return { title: trimmed };
  const lower = trimmed.toLowerCase();
  if (KNOWN_FREE_TIER_GROUPS[lower]) {
    return { title: KNOWN_FREE_TIER_GROUPS[lower]!, raw: trimmed };
  }
  if (KNOWN_WINDOW_KINDS[lower]) {
    return { title: KNOWN_WINDOW_KINDS[lower]!, raw: trimmed };
  }
  return { title: '無料枠', raw: trimmed };
}

const POOL_STATUS_LABELS: Record<string, string> = {
  active: '有効',
  exhausted: '枠切れ',
  cooldown: '冷却中',
  blocked: '停止中',
  disabled: '無効',
  unknown: '未確認',
};

const POOL_STOP_REASON_LABELS: Record<string, string> = {
  gemini_credential_unverified: 'Gemini 認証情報が未確認',
  gemini_promo_ledger_unverified: 'プロモーション台帳が未確認',
  budget_exhausted: '上限に到達',
  provider_disabled: '提供元が無効',
  complimentary_unverified: '無料枠の適用確認が未完了',
  complimentary_not_enabled: '無料枠設定が無効',
  billing_scope_unverified: '課金範囲が未確認',
  complimentary_tier_unverified: '対象ティアが未確認',
  complimentary_verification_expired: '適用確認の有効期限切れ',
  complimentary_endpoint_unverified: '接続先が未確認',
  credential_project_unverified: 'プロジェクト認証情報が未確認',
  billing_scope_unmapped_usage: '未分類の使用量あり',
  billing_scope_mismatch: '課金範囲の不一致',
  billing_scope_unbound_usage: '課金範囲未紐付けの使用量あり',
};

export function formatWindowNote(note: string | null | undefined): { text: string; rawCodes: string[] } {
  const raw = (note ?? '').trim();
  if (!raw) return { text: '', rawCodes: [] };
  const parts = raw.split(/\s*\/\s*/).filter(Boolean);
  const display: string[] = [];
  const rawCodes: string[] = [];
  for (const part of parts) {
    const statusMatch = /^状態:\s*([a-z0-9_]+)$/i.exec(part);
    if (statusMatch) {
      const code = statusMatch[1]!.toLowerCase();
      const label = POOL_STATUS_LABELS[code];
      if (label) display.push(`状態: ${label}`);
      else rawCodes.push(code);
      continue;
    }
    if (/^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/.test(part)) {
      const label = POOL_STOP_REASON_LABELS[part];
      if (label) display.push(label);
      else rawCodes.push(part);
      continue;
    }
    display.push(part);
  }
  return { text: display.join(' / '), rawCodes };
}

export function formatWindowLabel(w: Window): { title: string; raw?: string } {
  const candidate = (w.label || w.key || '').trim();
  if (!candidate) return { title: '利用枠' };
  if (hasJapanese(candidate) && !candidate.includes(':')) {
    return { title: candidate };
  }
  if (candidate.includes(':')) {
    const parts = candidate.split(':').map(p => p.trim()).filter(Boolean);
    const kindKey = parts.at(-1)?.toLowerCase() ?? '';
    const kindLabel = KNOWN_WINDOW_KINDS[kindKey];
    const modelPart = parts.length >= 2 ? parts.at(-2)! : '';
    const modelName = modelPart && !/^(gemini-free-model|free-model|model|quota)$/i.test(modelPart)
      ? humanizeModelSlug(modelPart)
      : '';
    if (modelName && kindLabel) {
      return { title: `${modelName} の${kindLabel}`, raw: candidate };
    }
    if (kindLabel) {
      return { title: kindLabel, raw: candidate };
    }
    return { title: w.unit === 'requests' ? '回数枠' : w.unit === 'usd' ? '金額枠' : '利用枠', raw: candidate };
  }
  if (KNOWN_WINDOW_KINDS[candidate.toLowerCase()]) {
    return { title: KNOWN_WINDOW_KINDS[candidate.toLowerCase()]!, raw: candidate };
  }
  if (/^[a-z0-9._-]+$/i.test(candidate)) {
    return { title: w.unit === 'requests' ? '回数枠' : w.unit === 'usd' ? '金額枠' : '利用枠', raw: candidate };
  }
  return { title: candidate };
}

export default function Quotas(props: { screen: ScreenProps }) {
  const sharedSources = useSources();
  // edition:personal begin free-team
  const [creditProvider, setCreditProvider] = createSignal<string>('openai');
  // edition:personal end free-team

  return (
    <Sources value={sharedSources}>
      <div>
        <div class={css.rows}>
          <Source<FreeTier> path="/api/usage/free-tier" label="日次無料枠" rows={1}>
            {tier => (
              <Row
                label="日次無料枠"
                setting="日次無料枠 日次無料トークン"
                top
              >
                <Show
                  when={tier.success && tier.enabled}
                  fallback={
                    <StatusBadge tone="neutral">
                      {tier.success && tier.enabled === false ? '無効' : '確認できません'}
                    </StatusBadge>
                  }
                >
                  <Show
                    when={tier.groups.length > 0}
                    fallback={<span class={css.unit}>対象グループなし（{tier.utc_date} UTC）</span>}
                  >
                    <div class={styles.meterStack}>
                      <For each={tier.groups}>{group => {
                        const percent = usedPercent(group.used_tokens, group.limit_tokens);
                        return (
                          <UsageMeter
                            label={formatFreeTierGroupLabel(group.group).title}
                            percent={percent}
                            status={usageStatus(percent, group.remaining_tokens)}
                            detail={`残り ${number.format(group.remaining_tokens)} / ${number.format(group.limit_tokens)} トークン`}
                          />
                        );
                      }}</For>
                    </div>
                    <span class={styles.summaryMeta}>{tier.utc_date}（UTC）</span>
                  </Show>
                </Show>
              </Row>
            )}
          </Source>

          {/* edition:personal begin free-team */}
          <CreditAllowanceSummaryRow provider={creditProvider()} onProviderChange={setCreditProvider} />
          {/* edition:personal end free-team */}

          <Source<Limits> path="/api/provider-usage/limits" label="提供元の利用枠" rows={1}>
            {(limits, refresh) => {
              const meters = createMemo(() => providerMeters(limits));
              const okCount = () => limits.providers.filter(p => p.status === 'ok').length;

              return (
                <div class={styles.usageBlock} data-setting="提供元の残り 利用枠">
                  <div class={styles.usageHead}>
                    <h4>提供元</h4>
                    <span class={styles.summaryMeta}>{`取得済み ${okCount()} / ${limits.providers.length}件 ・ 更新 ${dateTime(limits.generated_at)}`}</span>
                    <button type="button" class="outline" onClick={refresh}>利用枠を再確認</button>
                  </div>
                  <Show
                    when={meters().length > 0}
                    fallback={<span class={styles.summaryMeta}>対象となる提供元の利用枠はありません</span>}
                  >
                    <div class={styles.meters}>
                      <For each={meters()}>{item => (
                        <UsageMeter
                          label={item.label}
                          percent={item.percent}
                          status={item.status}
                          past={item.past}
                          detail={item.detail}
                        />
                      )}</For>
                    </div>
                  </Show>
                </div>
              );
            }}
          </Source>
        </div>

        <Source<FreeTier> path="/api/usage/free-tier" label="日次無料枠" rows={1}>
          {tier => (
            <Show when={tier.success && tier.enabled && tier.groups.length > 0}>
              <Disclosure
                title="日次無料枠の内訳"
                summary={`${tier.groups.length}グループ ・ ${tier.utc_date}（UTC）`}
                setting="日次無料枠の内訳 日次無料トークン"
              >
                <Table
                  headings={['枠', '使用率', '使用', '上限', '残り']}
                  columns="minmax(4.5rem,1fr) 5rem minmax(8.5rem,auto) minmax(9rem,auto) minmax(8.5rem,auto)"
                >
                  <For each={tier.groups}>{group => {
                    const labelInfo = () => formatFreeTierGroupLabel(group.group);
                    const percent = usedPercent(group.used_tokens, group.limit_tokens);
                    return (
                    <div class={css.tr}>
                      <span>
                        <strong>{labelInfo().title}</strong>
                        <Show when={labelInfo().raw}>
                          <small>区分: {labelInfo().raw}</small>
                        </Show>
                      </span>
                      <span data-l="使用率">{percent == null ? '不明' : percentText(percent)}</span>
                      <span class={[css.r, styles.numCell]} data-l="使用">{number.format(group.used_tokens)} トークン</span>
                      <span class={[css.r, styles.numCell]} data-l="上限">{number.format(group.limit_tokens)} トークン</span>
                      <span class={[css.r, styles.numCell]} data-l="残り">{number.format(group.remaining_tokens)} トークン</span>
                    </div>
                  ); }}</For>
                </Table>
              </Disclosure>
            </Show>
          )}
        </Source>

        <Source<Limits> path="/api/provider-usage/limits" label="提供元の内訳" rows={2}>
          {(limits, refresh) => {
            const activeCount = () => limits.providers.filter(p => p.status === 'ok').length;
            return (
              <>
                <Disclosure
                  title="提供元の内訳"
                  summary={`取得済み ${activeCount()} / ${limits.providers.length}件 ・ 更新 ${dateTime(limits.generated_at)}`}
                  setting="提供元ごとの利用枠 プロバイダー別の利用枠 残量 更新予定"
                >
                  <Show
                    when={limits.providers.length > 0}
                    fallback={<Empty title="表示できる利用枠はありません" />}
                  >
                    <Table
                      xl
                      columns="minmax(9rem,1.1fr) 6.5rem minmax(8rem,1.2fr) 7rem 7rem 7rem 8.5rem"
                      headings={['提供元', '状態', '枠', '使用', '上限', '残り', '更新予定']}
                    >
                      <For each={limits.providers}>{provider => {
                        const snap = resolveProviderSnapshot(provider);
                        const rows = snap.windows.length ? snap.windows : [null];
                        const isStaleOrError = provider.status !== 'ok';
                        const observedText = snap.observedAt
                          ? `${dateTime(snap.observedAt)}${isStaleOrError ? ' 時点の値' : ''}`
                          : (isStaleOrError ? '前回取得時刻なし' : '');
                        return (
                          <For each={rows}>{meter => (
                            <div class={css.tr}>
                              <span>
                                <strong>{provider.label}</strong>
                                <small>{[provider.source, observedText].filter(Boolean).join(' ・ ')}</small>
                              </span>
                              <span data-l="状態">
                                <StatusBadge tone={toneForStatus(provider.status)}>
                                  {statusLabel[provider.status]}
                                </StatusBadge>
                                <Show when={provider.detail_message}><small>{provider.detail_message}</small></Show>
                              </span>
                              <span data-l="枠" class={styles.metricCell}>
                                <Show
                                  when={meter}
                                  fallback={isStaleOrError ? '前回の値はありません。' : '残量は未確認です。'}
                                >
                                  {item => {
                                    const info = () => formatWindowLabel(item());
                                    const noteInfo = () => formatWindowNote(item().note);
                                    return (
                                      <>
                                        <span>{info().title}</span>
                                        <Show when={noteInfo().text}><small>{noteInfo().text}</small></Show>
                                        <Show when={info().raw || noteInfo().rawCodes.length > 0}>
                                          <details class={styles.inlineDetails}>
                                            <summary>詳細</summary>
                                            <div class={styles.inlineDetailsBody}>
                                              <Show when={info().raw}><span>識別子: {info().raw}</span></Show>
                                              <Show when={noteInfo().rawCodes.length > 0}>
                                                <span>状態コード: {noteInfo().rawCodes.join(', ')}</span>
                                              </Show>
                                            </div>
                                          </details>
                                        </Show>
                                      </>
                                    );
                                  }}
                                </Show>
                              </span>
                              <span class={css.r} data-l="使用">{meter
                                ? meter.used == null && meter.used_percent != null ? percentText(meter.used_percent) : quantity(meter, meter.used)
                                : '—'}</span>
                              <span class={css.r} data-l="上限">{meter ? quantity(meter, meter.limit) : '—'}</span>
                              <span class={css.r} data-l="残り">{meter ? quantity(meter, meter.remaining) : '—'}</span>
                              <span data-l="更新予定">{dateTime(meter?.resets_at)}</span>
                            </div>
                          )}</For>
                        );
                      }}</For>
                    </Table>
                  </Show>
                </Disclosure>

                {/* edition:personal begin personal-ai */}
                <Show when={props.screen.user?.role === 'admin' && limits.providers.some(p => p.id === 'claude_duet' && p.status !== 'not_configured')}>
                  <Disclosure
                    title="Claude Duet の残高"
                    setting="Duet 残高 確認記録"
                  >
                    <DuetCreditForm online={props.screen.online} refresh={refresh} />
                  </Disclosure>
                </Show>
                {/* edition:personal end personal-ai */}
              </>
            );
          }}
        </Source>

        {/* edition:personal begin free-team */}
        <CreditAllowanceDisclosures provider={creditProvider()} screen={props.screen} />
        {/* edition:personal end free-team */}
      </div>
    </Sources>
  );
}
