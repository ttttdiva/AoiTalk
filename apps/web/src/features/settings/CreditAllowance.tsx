import { createMemo, createSignal, For, Show } from 'solid-js';
import { SingleDateField } from '../../DateField';
import type { components } from '../../openapi';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { createDraft, DraftNotice } from '../../shell/draft';
import { dateTime } from '../../shell/Read';
import { Disclosure, Empty, Row, Source, StatusBadge, Switch } from './Section';
import { UsageMeter, usedPercent } from './UsageMeter';
import css from './page.module.css';
import styles from './settings.module.css';

export type CreditAllowanceView = components['schemas']['CreditAllowanceView'] & {
  owner_observation?: {
    planned_usd?: string | null;
    reported_spend_usd?: string | null;
    reported_balance_usd?: string | null;
  } | null;
};
type ReservationItem = components['schemas']['CreditAllowanceReservationSchema'];

export const CREDIT_PROVIDERS = [
  { id: 'openai', label: 'OpenAI' },
  { id: 'anthropic', label: 'Claude (Anthropic)' },
  { id: 'vercel', label: 'Vercel' },
] as const;

const BINDING_LABELS: Record<string, string> = {
  budget: '当期予算枠',
  effective_cap: '動的実効上限',
  balance: '確認済み配布残高',
  external: '外部 Enforce Limit 余力',
  external_limit: '外部 Enforce Limit 余力',
  allowance_disabled: 'クレジット枠が無効',
  funding_class_invalid: '配布クレジット対象外',
  settings_corrupted: '設定の読み込みエラー',
  legacy_fixed_cap_unsupported: '旧固定上限設定は非対応',
  safety_offset_must_be_non_positive: '安全補正値が0超',
  auto_recharge_unconfirmed: '自動チャージOFF未確認',
  auto_recharge_enabled: '自動チャージ有効',
  grant_unconfirmed: '当期配布額未確認',
  grant_exhausted: '当期配布額を使い切り',
  grant_expired: '配布の有効期限切れ',
  balance_unconfirmed: '配布残高未確認',
  balance_predates_grant: '配布残高の更新日時が古い',
  balance_exhausted: '配布残高を使い切り',
  external_limit_unconfirmed: '外部 Enforce Limit 未確認',
  external_limit_month_mismatch: '外部上限の対象月不一致',
  external_limit_exhausted: '外部 Enforce Limit 余力なし',
  effective_cap_exhausted: '実効上限に到達',
  budget_exhausted: '当期予算枠を使い切り',
  usage_unpriced: '使用量の単価未確定',
  grant_only_unconfirmed: '配布分のみ残高の未確認',
  sync_stale: '同期記録の期限切れ',
  epoch_unconfirmed: '周期 ID 未確認',
  credential_mismatch: '認証情報の不一致',
  organization_mismatch: '組織 ID の不一致',
  price_unknown: 'モデル単価不明',
  model_not_eligible: '対象外モデル',
  request_exceeds_allowance: '残高不足',
  ledger_unavailable: '台帳未接続',
};

export function formatBindingLabel(binding: string | null | undefined): string {
  if (!binding) return '';
  return BINDING_LABELS[binding] ?? '';
}

const SOURCE_LABELS: Record<string, string> = {
  owner_declared: '本人申告',
  provider_dashboard: '公式ダッシュボード確認',
  provider_api: 'プロバイダーAPI確認',
};

const LEGACY_HISTORY_LABELS: Record<string, string> = {
  historical_grant_usd: '過去の配布額参考',
  historical_cap_usd: '過去の上限参考',
};

const usdFormatter = new Intl.NumberFormat('ja-JP', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 6,
});

export function formatUsdValue(raw: string | null | undefined, fallback = '未確認'): string {
  if (raw == null || raw === '') return fallback;
  const parsed = Number(raw);
  if (!Number.isFinite(parsed)) return raw + ' USD';
  return usdFormatter.format(parsed) + ' USD';
}

/** 空文字や null を 0 と扱わない。 */
function usdNumber(raw: string | null | undefined): number | null {
  return raw == null || raw.trim() === '' ? null : Number(raw);
}

export function formatSignedOffset(raw: string | null | undefined): string {
  if (raw == null || raw === '') return '-1.2 USD';
  const trimmed = raw.trim();
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) return trimmed + ' USD';
  if (parsed === 0) return '0 USD';
  return trimmed + ' USD';
}

function formatLegacyHistory(history: Record<string, unknown>): string {
  return Object.entries(history)
    .map(([key, val]) => {
      const label = LEGACY_HISTORY_LABELS[key] ?? key;
      if (key.endsWith('_usd') && (typeof val === 'string' || typeof val === 'number')) {
        return `${label}: ${formatUsdValue(String(val))}`;
      }
      return `${label}: ${String(val ?? '未記録')}`;
    })
    .join(' ・ ');
}

export function validateSignedSafetyOffset(raw: string): { ok: true; value: string } | { ok: false; message: string } {
  const trimmed = raw.trim();
  if (!trimmed || !/^-?\d+(?:\.\d{1,6})?$/.test(trimmed)) {
    return { ok: false, message: '安全補正値は 0 以下の符号付き数値（例: -1.2）で入力してください。' };
  }
  const num = Number(trimmed);
  if (!Number.isFinite(num) || num > 0) {
    return {
      ok: false,
      message: '安全補正値（safety_offset_usd）は 0 以下の符号付き数値のみ保存できます（正の値や固定上限は不可）。',
    };
  }
  if (num < -1_000_000) {
    return { ok: false, message: '安全補正値の範囲を超えています。' };
  }
  return { ok: true, value: num === 0 ? '0' : trimmed };
}

function nextObservedAt(previous: string | null | undefined, nowIso: string): string {
  if (!previous) return nowIso;
  const prevMs = Date.parse(previous);
  const nowMs = Date.parse(nowIso);
  if (Number.isFinite(prevMs) && Number.isFinite(nowMs) && nowMs < prevMs) {
    return previous;
  }
  return nowIso;
}

export interface CreditAllowanceDraft {
  enabled: boolean;
  safetyOffsetUsd: string;
  planMonthlyFeeUsd: string;
  planBillingDay: string;
  planNextRenewalOn: string;
  autoRechargeOff: boolean;
  grantAmountUsd: string;
  grantId: string;
  grantExpiresAt: string;
  balanceAmountUsd: string;
  periodUsageAmountUsd: string;
  externalEnforceLimitUsd: string;
  externalMonth: string;
  externalMonthSpendUsd: string;
  epochId: string;
  observationSource: 'owner_declared' | 'provider_dashboard';
}

export function draftFromView(view: CreditAllowanceView): CreditAllowanceDraft {
  const source =
    view.grant?.source === 'provider_dashboard' || view.balance?.source === 'provider_dashboard'
      ? 'provider_dashboard'
      : 'owner_declared';
  return {
    enabled: view.enabled,
    safetyOffsetUsd: view.safety_offset_usd ?? '-1.2',
    planMonthlyFeeUsd: view.plan?.monthly_fee_usd ?? '',
    planBillingDay: view.plan?.billing_day_of_month != null ? String(view.plan.billing_day_of_month) : '',
    planNextRenewalOn: view.plan?.next_renewal_on ?? '',
    autoRechargeOff: view.auto_recharge?.off === true,
    grantAmountUsd: view.grant?.amount_usd ?? '',
    grantId: view.grant?.grant_id ?? '',
    grantExpiresAt: view.grant?.expires_at ?? '',
    balanceAmountUsd: view.balance?.amount_usd ?? '',
    periodUsageAmountUsd: view.period_usage?.amount_usd ?? '',
    externalEnforceLimitUsd: view.external_limit?.enforce_limit_usd ?? '',
    externalMonth: view.external_limit?.month ?? '',
    externalMonthSpendUsd: view.external_limit?.month_spend_usd ?? '',
    epochId: view.epoch?.id ?? '',
    observationSource: source,
  };
}

export function buildCreditAllowancePayload(
  initial: CreditAllowanceView,
  draft: CreditAllowanceDraft,
  nowIso: string = new Date().toISOString(),
): Record<string, unknown> {
  const checkedOffset = validateSignedSafetyOffset(draft.safetyOffsetUsd);
  if (!checkedOffset.ok) {
    throw new Error(checkedOffset.message);
  }

  // 固定 cap_usd / 正の safety_margin_usd は一切生成・送信しない。
  const payload: Record<string, unknown> = {
    expected_config_version: initial.config_version ?? 0,
    enabled: draft.enabled,
    funding_class: 'granted_credit',
    safety_offset_usd: checkedOffset.value,
  };

  if (initial.organization_id) payload.organization_id = initial.organization_id;
  if (initial.external_reserve_usd) payload.external_reserve_usd = initial.external_reserve_usd;
  if (initial.eligible_models && initial.eligible_models.length > 0) {
    payload.eligible_models = initial.eligible_models;
  }

  const plan: Record<string, unknown> = {};
  if (draft.planMonthlyFeeUsd.trim()) plan.monthly_fee_usd = draft.planMonthlyFeeUsd.trim();
  if (draft.planBillingDay.trim()) {
    const day = Number(draft.planBillingDay.trim());
    if (!Number.isInteger(day) || day < 1 || day > 31) {
      throw new Error('毎月更新日は 1〜31 の整数で入力してください。');
    }
    plan.billing_day_of_month = day;
  }
  if (draft.planNextRenewalOn.trim()) plan.next_renewal_on = draft.planNextRenewalOn.trim();
  if (initial.plan?.plan_name) plan.plan_name = initial.plan.plan_name;
  if (Object.keys(plan).length > 0) payload.plan = plan;

  // 補正値などの変更だけで別の観測の確認元や日時を更新しない。
  if (draft.autoRechargeOff || initial.auto_recharge) {
    const unchanged = initial.auto_recharge != null && initial.auto_recharge.off === draft.autoRechargeOff;
    payload.auto_recharge = unchanged ? initial.auto_recharge : {
      off: draft.autoRechargeOff,
      observed_at: nextObservedAt(initial.auto_recharge?.observed_at, nowIso),
    };
  }

  if (draft.grantAmountUsd.trim() || draft.grantId.trim() || draft.grantExpiresAt.trim()) {
    if (!draft.grantAmountUsd.trim() || !draft.grantId.trim() || !draft.grantExpiresAt.trim()) {
      throw new Error('当期の実配布額を記録する場合は「実配布額」「配布 ID」「有効期限」をすべて入力してください。');
    }
    const unchanged =
      initial.grant != null &&
      initial.grant.amount_usd === draft.grantAmountUsd.trim() &&
      initial.grant.grant_id === draft.grantId.trim() &&
      initial.grant.expires_at === draft.grantExpiresAt.trim();
    payload.grant = unchanged ? initial.grant : {
      amount_usd: draft.grantAmountUsd.trim(),
      grant_id: draft.grantId.trim(),
      expires_at: draft.grantExpiresAt.trim(),
      source: draft.observationSource,
      observed_at: nextObservedAt(initial.grant?.observed_at, nowIso),
    };
  }

  if (draft.balanceAmountUsd.trim()) {
    const balance = initial.balance;
    const unchanged = balance != null && balance.amount_usd === draft.balanceAmountUsd.trim();
    payload.balance = {
      amount_usd: draft.balanceAmountUsd.trim(),
      source: unchanged ? balance.source : draft.observationSource,
      target: initial.balance?.target ?? 'openai_org_credit_balance',
      observed_at: unchanged ? balance.observed_at : nextObservedAt(balance?.observed_at, nowIso),
    };
  }

  if (draft.periodUsageAmountUsd.trim()) {
    const unchanged = initial.period_usage?.amount_usd === draft.periodUsageAmountUsd.trim();
    payload.period_usage = unchanged ? initial.period_usage : {
      amount_usd: draft.periodUsageAmountUsd.trim(),
      source: draft.observationSource,
      ...(draft.epochId.trim() ? { epoch_id: draft.epochId.trim() } : {}),
      observed_at: nextObservedAt(initial.period_usage?.observed_at, nowIso),
    };
  }

  if (draft.externalEnforceLimitUsd.trim() || draft.externalMonth.trim() || draft.externalMonthSpendUsd.trim()) {
    const unchanged =
      initial.external_limit != null &&
      (initial.external_limit.enforce_limit_usd ?? '') === draft.externalEnforceLimitUsd.trim() &&
      (initial.external_limit.month ?? '') === draft.externalMonth.trim() &&
      (initial.external_limit.month_spend_usd ?? '') === draft.externalMonthSpendUsd.trim();
    const ext: Record<string, unknown> = {
      read_only: true,
      source: unchanged ? initial.external_limit.source : draft.observationSource,
      observed_at: unchanged
        ? initial.external_limit.observed_at
        : nextObservedAt(initial.external_limit?.observed_at, nowIso),
    };
    if (unchanged && initial.external_limit.actor) ext.actor = initial.external_limit.actor;
    if (draft.externalEnforceLimitUsd.trim()) ext.enforce_limit_usd = draft.externalEnforceLimitUsd.trim();
    if (draft.externalMonth.trim()) ext.month = draft.externalMonth.trim();
    if (draft.externalMonthSpendUsd.trim()) ext.month_spend_usd = draft.externalMonthSpendUsd.trim();
    payload.external_limit = ext;
  }

  if (draft.epochId.trim()) {
    const unchanged = initial.epoch?.id === draft.epochId.trim();
    payload.epoch = {
      id: draft.epochId.trim(),
      confirmed_at:
        unchanged
          ? initial.epoch?.confirmed_at
          : nextObservedAt(initial.epoch?.confirmed_at, nowIso),
    };
  }

  return payload;
}

export function CreditAllowanceSummaryRow(props: {
  provider: string;
  onProviderChange: (id: string) => void;
}) {
  return (
    <Source<CreditAllowanceView> path={'/api/credit-allowance/' + props.provider} label="月次配布クレジット" rows={1}>
      {(data, refresh) => {
        const bindingLabel = () => formatBindingLabel(data.binding);
        const creditState = () => {
          if (data.open) {
            return bindingLabel() ? `基準: ${bindingLabel()}` : '';
          }
          return data.reason_label || '確認が必要です';
        };
        const used = () => data.period_used_usd ?? data.period_usage?.amount_usd;
        const percent = () => usedPercent(usdNumber(used()), usdNumber(data.effective_cap_usd));
        return (
          <Row label="月のクレジット" setting="月のクレジット 月次配布クレジット" top>
            <select
              aria-label="配布クレジットの対象プロバイダー"
              value={props.provider}
              onChange={e => props.onProviderChange(e.currentTarget.value)}
            >
              <For each={CREDIT_PROVIDERS}>{item => <option value={item.id}>{item.label}</option>}</For>
            </select>
            <StatusBadge tone={data.open ? 'ok' : data.ledger_available === false ? 'error' : 'warn'}>
              {data.open ? '利用可能' : '停止中'}
            </StatusBadge>
            <Show when={creditState()}>{value => <span>{value()}</span>}</Show>
            <Show when={data.ledger_available === false}>
              <StatusBadge tone="error">台帳未接続</StatusBadge>
            </Show>
            <strong class={styles.value}>残り {formatUsdValue(data.limit_usd)}</strong>
            <span class={styles.summaryMeta}>補正 {formatSignedOffset(data.safety_offset_usd)}</span>
            <button type="button" class="outline" onClick={() => refresh()}>月のクレジットを再確認</button>
            <div class={styles.meterStack}>
              <UsageMeter
                label="当期"
                percent={percent()}
                detail={`使用 ${formatUsdValue(used())} / 上限 ${formatUsdValue(data.effective_cap_usd)}`}
              />
            </div>
          </Row>
        );
      }}
    </Source>
  );
}

export function CreditAllowanceDisclosures(props: {
  provider: string;
  screen?: ScreenProps | undefined;
}) {
  const admin = () => props.screen?.user?.role === 'admin';
  const online = () => props.screen?.online ?? true;

  return (
    <Source<CreditAllowanceView> path={'/api/credit-allowance/' + props.provider} label="月次配布クレジットの詳細" rows={1}>
      {(data, refresh) => {
        const external = () => data.external_limit;
        const reported = () => {
          const obs = data.owner_observation;
          return admin() && obs && (obs.planned_usd || obs.reported_spend_usd || obs.reported_balance_usd) ? obs : null;
        };
        const ledger = () => data.ledger;
        const plan = () => data.plan;
        const uncertainHolds = () => ledger()?.uncertain_holds ?? [];
        const bindingLabel = () => formatBindingLabel(data.binding);

        const detailSummary = () => [
          data.open ? '利用可能' : '停止中',
          `実効上限 ${formatUsdValue(data.effective_cap_usd)}`,
          `残高 ${formatUsdValue(data.balance?.amount_usd)}`,
        ].join(' ・ ');

        return (
          <>
            <Disclosure
              title="月のクレジットの詳細"
              summary={detailSummary()}
              setting="月次配布クレジット 契約プラン 確認状態 外部上限"
            >
              <div class={css.rows}>
                <Row label="利用状態">
                  <span class={css.tag}>月のクレジット</span>
                  <span class={css.tag}>設定 {data.enabled ? '有効' : '無効'}</span>
                  <Show when={bindingLabel()}>
                    <span class={css.unit}>基準: {bindingLabel()}</span>
                  </Show>
                  <Show when={data.binding || data.reason}>
                    <details class={styles.inlineDetails}>
                      <summary>詳細</summary>
                      <div class={styles.inlineDetailsBody}>
                        <Show when={data.binding}><span>基準コード: {data.binding}</span></Show>
                        <Show when={data.reason && data.reason !== data.binding}><span>停止理由コード: {data.reason}</span></Show>
                      </div>
                    </details>
                  </Show>
                </Row>

                <Row label="当期の実配布額">
                  <strong class={styles.value}>{formatUsdValue(data.grant?.amount_usd)}</strong>
                </Row>

                <Row label="符号付き安全補正値">
                  <strong class={styles.value}>{formatSignedOffset(data.safety_offset_usd)}</strong>
                </Row>

                <Row label="動的実効上限">
                  <strong class={styles.value}>{formatUsdValue(data.effective_cap_usd)}</strong>
                </Row>

                <Row label="利用可能残額と消費額">
                  <strong class={styles.value}>残額 {formatUsdValue(data.limit_usd)}</strong>
                  <span class={styles.summaryMeta}>
                    当期消費額 {formatUsdValue(data.period_used_usd ?? data.period_usage?.amount_usd)}
                    {' ・ '}確認済み配布残高 {formatUsdValue(data.balance?.amount_usd)}
                  </span>
                </Row>

                <Row label="実行中予約・未確定保留">
                  <span class={styles.value}>
                    予約額 {formatUsdValue(ledger()?.reserved_usd)}
                    <Show when={(ledger()?.active_reservations_count ?? 0) > 0}>
                      <span>（{ledger()?.active_reservations_count}件）</span>
                    </Show>
                  </span>
                  <span class={styles.summaryMeta}>
                    未確定保留額 {formatUsdValue(ledger()?.uncertain_usd)}
                    <Show when={(ledger()?.uncertain_count ?? 0) > 0}>
                      <span>（{ledger()?.uncertain_count}件）</span>
                    </Show>
                  </span>
                </Row>

                <Row label="契約プラン・更新予定">
                  <span class={styles.value}>
                    契約月額 {formatUsdValue(plan()?.monthly_fee_usd, '未記録')}
                    {' ・ '}更新日 {plan()?.billing_day_of_month != null ? `毎月${plan()?.billing_day_of_month}日` : '未記録'}
                    {' ・ '}次回更新予定 {plan()?.next_renewal_on || '未記録'}
                  </span>
                </Row>

                <Show when={reported()}>{record => (
                  <Row label="本人申告（未確認・送信許可の判定対象外）">
                    <span class={styles.value}>
                      当期消費額 {formatUsdValue(record().reported_spend_usd)}
                      {' ・ '}配布残高 {formatUsdValue(record().reported_balance_usd)}
                      {' ・ '}外部 Enforce Limit 設定予定額 {formatUsdValue(record().planned_usd)}
                    </span>
                  </Row>
                )}</Show>

                <Row label="外部上限（読取表示のみ）">
                  <StatusBadge tone={external()?.confirmed ? 'ok' : 'warn'}>
                    {external()?.confirmed ? '確認済み' : '未確認'}
                  </StatusBadge>
                  <span class={styles.value}>
                    Enforce Limit {formatUsdValue(external()?.enforce_limit_usd)}
                    {' ・ '}暦月（UTC） {external()?.month || '未確認'}
                    {' ・ '}当月暦月 Spend {formatUsdValue(external()?.month_spend_usd)}
                    <Show when={external()?.recommended_usd}>
                      {rec => <span> ・ 推奨参考値 {formatUsdValue(rec())}</span>}
                    </Show>
                  </span>
                </Row>

                <Row
                  label="確認条件チェック"
                  top
                >
                  <ul class={styles.checkList}>
                    <li>
                      自動チャージ OFF:{' '}
                      {data.auto_recharge
                        ? data.auto_recharge.off
                          ? `確認済み（OFF / ${dateTime(data.auto_recharge.observed_at)}）`
                          : `有効のため停止（${dateTime(data.auto_recharge.observed_at)}）`
                        : '未確認'}
                    </li>
                    <li>
                      当期実配布額・有効期限:{' '}
                      {data.grant
                        ? `確認済み（${formatUsdValue(data.grant.amount_usd)} / 期限 ${dateTime(data.grant.expires_at)} / ${SOURCE_LABELS[data.grant.source] ?? '記録済み'}）`
                        : '未確認'}
                    </li>
                    <li>
                      配布残高:{' '}
                      {data.balance
                        ? `確認済み（${formatUsdValue(data.balance.amount_usd)} / ${dateTime(data.balance.observed_at)}）`
                        : '未確認'}
                    </li>
                    <li>
                      外部 Enforce Limit・暦月 Spend:{' '}
                      {external()?.confirmed
                        ? `確認済み（${external()?.month} / ${dateTime(external()?.observed_at)}）`
                        : '未確認'}
                    </li>
                  </ul>
                </Row>

                <Show when={(data.eligible_models?.length ?? 0) > 0}>
                  <Row label="対象モデル">
                    <span class="muted">{data.eligible_models?.join('、')}</span>
                  </Row>
                </Show>

                <Show when={data.legacy_history && Object.keys(data.legacy_history).length > 0}>
                  <Row label="過去の参考記録">
                    <span class="muted">{formatLegacyHistory(data.legacy_history as Record<string, unknown>)}</span>
                  </Row>
                </Show>
              </div>
            </Disclosure>

            <Show when={uncertainHolds().length > 0}>
              <Disclosure
                title={`未確定保留の予約（${uncertainHolds().length}件）`}
                summary={`保留合計 ${formatUsdValue(ledger()?.uncertain_usd)}`}
                setting="未確定保留 精算"
              >
                <UncertainHoldsList
                  holds={uncertainHolds()}
                  provider={props.provider}
                  admin={admin()}
                  online={online()}
                  refresh={refresh}
                />
              </Disclosure>
            </Show>

            <Show when={admin() && props.screen}>
              {screen => (
                <Disclosure
                  title="確認記録と補正値"
                  summary={`補正値 ${formatSignedOffset(data.safety_offset_usd)}`}
                  setting="安全補正値 確認記録 契約プラン"
                >
                  <CreditAllowanceEditor
                    initial={data}
                    provider={props.provider}
                    screen={screen()}
                    refresh={refresh}
                  />
                </Disclosure>
              )}
            </Show>
          </>
        );
      }}
    </Source>
  );
}

export function CreditAllowanceSection(props: { screen?: ScreenProps | undefined }) {
  const [provider, setProvider] = createSignal<string>('openai');
  return (
    <section aria-label="月次配布クレジット">
      <div class={css.rows}>
        <CreditAllowanceSummaryRow provider={provider()} onProviderChange={setProvider} />
      </div>
      <CreditAllowanceDisclosures provider={provider()} screen={props.screen} />
    </section>
  );
}

function UncertainHoldsList(props: {
  holds: ReservationItem[];
  provider: string;
  admin: boolean;
  online: boolean;
  refresh: () => void;
}) {
  const [amounts, setAmounts] = createSignal<Record<string, string>>({});
  const [busyId, setBusyId] = createSignal('');
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');

  async function reconcile(item: ReservationItem) {
    if (!props.admin || !props.online || busyId()) return;
    const raw = (amounts()[item.id] ?? '').trim();
    if (!raw || !/^\d+(?:\.\d{1,6})?$/.test(raw)) {
      setError('実績額は 0 以上の数値（USD）で入力してください。');
      return;
    }
    setBusyId(item.id);
    setError('');
    setNotice('');
    try {
      await api<CreditAllowanceView>(
        `/api/credit-allowance/${encodeURIComponent(props.provider)}/reconcile/${encodeURIComponent(item.id)}`,
        json('POST', { actual_usd: raw, source: 'provider_dashboard', note: 'UIから実績精算' }),
      );
      setNotice(`保留予約 ${item.id} を実績 ${raw} USD で精算しました。`);
      props.refresh();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusyId('');
    }
  }

  return (
    <div>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <Show when={notice()}><p role="status">{notice()}</p></Show>
      <div class={css.rows}>
        <For
          each={props.holds}
          fallback={<Empty title="未確定保留はありません" />}
        >{item => (
          <Row label={item.model || '不明モデル'}>
            <span>{`経路: ${item.caller || '不明'} ・ 見積 ${formatUsdValue(item.estimate_usd)} ・ 作成 ${dateTime(item.created_at)}`}</span>
            <Show when={props.admin}>
              <input
                type="text"
                inputmode="decimal"
                class={css.num}
                aria-label={`${item.model || item.id} の確認済み実績額 (USD)`}
                placeholder="実績額"
                value={amounts()[item.id] ?? ''}
                disabled={busyId() === item.id || !props.online}
                onInput={e => setAmounts(prev => ({ ...prev, [item.id]: e.currentTarget.value }))}
              />
              <span class={css.unit}>USD</span>
              <button
                type="button"
                class="outline"
                disabled={busyId() !== '' || !props.online || !amounts()[item.id]?.trim()}
                onClick={() => { void reconcile(item); }}
              >
                {busyId() === item.id ? '精算中…' : '実績で精算'}
              </button>
            </Show>
          </Row>
        )}</For>
      </div>
    </div>
  );
}

function CreditAllowanceEditor(props: {
  initial: CreditAllowanceView;
  provider: string;
  screen: ScreenProps;
  refresh: () => void;
}) {
  const initialDraft = createMemo(() => draftFromView(props.initial));
  const draftState = createDraft<CreditAllowanceDraft>({
    key: () => `credit-allowance:${props.provider}`,
    actor: () => props.screen.user?.id,
    storage: 'memory',
    initial: initialDraft,
  });
  const [saving, setSaving] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');

  const draft = () => draftState.value();
  const dirty = () => draftState.dirty();
  const offsetCheck = createMemo(() => validateSignedSafetyOffset(draft().safetyOffsetUsd));
  const writable = () => props.screen.online && !saving() && props.screen.user?.role === 'admin';

  function patch(partial: Partial<CreditAllowanceDraft>) {
    draftState.set(prev => ({ ...prev, ...partial }));
  }

  async function submit() {
    if (!writable() || !dirty()) return;
    setError('');
    setNotice('');
    let payload: Record<string, unknown>;
    try {
      payload = buildCreditAllowancePayload(props.initial, draft());
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '入力内容を確認してください。');
      return;
    }

    setSaving(true);
    try {
      const updated = await api<CreditAllowanceView>(
        `/api/credit-allowance/${encodeURIComponent(props.provider)}`,
        json('PUT', payload),
      );
      if ((updated.config_version ?? 0) <= (props.initial.config_version ?? 0)) {
        throw new ApiError(502, '保存結果の版番号を確認できませんでした。');
      }
      draftState.clear();
      setNotice('配布クレジット設定を保存しました。');
      props.refresh();
    } catch (reason) {
      setError(
        reason instanceof ApiError && reason.status === 409
          ? '別の変更が先に保存されています。'
          : message(reason),
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <form
      onSubmit={e => {
        e.preventDefault();
        void submit();
      }}
    >
      <DraftNotice
        resumed={draftState.resumed()}
        disabled={saving()}
        onDiscard={() => {
          draftState.discard();
          setError('');
        }}
      />

      <div class={css.rows}>
        <Row label="月次配布クレジット枠を有効にする">
          <Switch
            label="月次配布クレジット枠を有効にする"
            checked={draft().enabled}
            disabled={!writable()}
            onChange={checked => patch({ enabled: checked })}
          />
        </Row>

        <Row label="符号付き安全補正値">
          <input
            name="safety_offset_usd"
            aria-label="符号付き安全補正値 (USD)"
            type="text"
            inputmode="decimal"
            class={css.num}
            value={draft().safetyOffsetUsd}
            disabled={!writable()}
            onInput={e => patch({ safetyOffsetUsd: e.currentTarget.value })}
          />
          <span class={css.unit}>USD</span>
        </Row>

        <Show when={!offsetCheck().ok}>
          <p role="alert" class={css.errc}>{(() => { const r = offsetCheck(); return r.ok ? '' : r.message; })()}</p>
        </Show>

        <Row label="記録の確認元">
          <select
            name="observation_source"
            aria-label="追加・変更した記録の確認元"
            value={draft().observationSource}
            disabled={!writable()}
            onChange={e =>
              patch({
                observationSource:
                  e.currentTarget.value === 'provider_dashboard' ? 'provider_dashboard' : 'owner_declared',
              })
            }
          >
            <option value="owner_declared">本人申告</option>
            <option value="provider_dashboard">公式ダッシュボード確認</option>
          </select>
        </Row>

        <Row label="契約プラン月額">
          <input
            name="plan_monthly_fee_usd"
            aria-label="契約プラン月額 (USD)"
            type="text"
            inputmode="decimal"
            class={css.num}
            value={draft().planMonthlyFeeUsd}
            disabled={!writable()}
            onInput={e => patch({ planMonthlyFeeUsd: e.currentTarget.value })}
          />
          <span class={css.unit}>USD</span>
        </Row>

        <Row label="毎月更新日">
          <input
            name="plan_billing_day"
            aria-label="毎月更新日 (1〜31)"
            type="number"
            min="1"
            max="31"
            step="1"
            value={draft().planBillingDay}
            disabled={!writable()}
            onInput={e => patch({ planBillingDay: e.currentTarget.value })}
          />
          <span class={css.unit}>日</span>
        </Row>

        <Row label="当期の開始日">
          <SingleDateField
            label="当期の開始日"
            readOnly
            value={props.initial.grant?.period_start?.slice(0, 10) ?? ''}
          />
        </Row>

        <Row label="次回更新予定日">
          <SingleDateField
            label="次回更新予定日"
            name="plan_next_renewal_on"
            value={draft().planNextRenewalOn}
            disabled={!writable()}
            onChange={planNextRenewalOn => patch({ planNextRenewalOn })}
          />
        </Row>

        <Row label="自動チャージ OFF を確認済み">
          <Switch
            label="自動チャージ OFF を確認済み"
            checked={draft().autoRechargeOff}
            disabled={!writable()}
            onChange={checked => patch({ autoRechargeOff: checked })}
          />
        </Row>

        <Row label="当期の実配布額">
          <Show when={props.initial.grant?.source === 'provider_api'}><StatusBadge>API 同期済み</StatusBadge></Show>
          <input
            name="grant_amount_usd"
            aria-label="当期の実配布額 (USD)"
            type="text"
            inputmode="decimal"
            class={css.num}
            value={draft().grantAmountUsd}
            readonly={props.initial.grant?.source === 'provider_api'}
            disabled={!writable()}
            onInput={e => patch({ grantAmountUsd: e.currentTarget.value })}
          />
          <span class={css.unit}>USD</span>
        </Row>

        <Row label="配布 ID">
          <input
            name="grant_id"
            aria-label="配布 ID"
            type="text"
            value={draft().grantId}
            readonly={props.initial.grant?.source === 'provider_api'}
            disabled={!writable()}
            onInput={e => patch({ grantId: e.currentTarget.value })}
          />
        </Row>

        <Row label="配布の有効期限（UTC）">
          <input
            name="grant_expires_at"
            aria-label="配布の有効期限（UTC）"
            type="text"
            placeholder="2027-01-20T00:00:00+00:00"
            value={draft().grantExpiresAt}
            readonly={props.initial.grant?.source === 'provider_api'}
            disabled={!writable()}
            onInput={e => patch({ grantExpiresAt: e.currentTarget.value })}
          />
        </Row>

        <Row label="確認済み配布残高">
          <Show when={props.initial.balance?.source === 'provider_api'}><StatusBadge>API 同期済み</StatusBadge></Show>
          <input
            name="balance_amount_usd"
            aria-label="確認済み配布残高 (USD)"
            type="text"
            inputmode="decimal"
            class={css.num}
            value={draft().balanceAmountUsd}
            readonly={props.initial.balance?.source === 'provider_api'}
            disabled={!writable()}
            onInput={e => patch({ balanceAmountUsd: e.currentTarget.value })}
          />
          <span class={css.unit}>USD</span>
        </Row>

        <Row label="当期累計使用額">
          <Show when={props.initial.period_usage?.source === 'provider_api'}><StatusBadge>API 同期済み</StatusBadge></Show>
          <input
            name="period_usage_amount_usd"
            aria-label="当期累計使用額 (USD)"
            type="text"
            inputmode="decimal"
            class={css.num}
            value={draft().periodUsageAmountUsd}
            readonly={props.initial.period_usage?.source === 'provider_api'}
            disabled={!writable()}
            onInput={e => patch({ periodUsageAmountUsd: e.currentTarget.value })}
          />
          <span class={css.unit}>USD</span>
        </Row>

        <Row label="周期 ID">
          <input
            name="epoch_id"
            aria-label="周期 ID"
            type="text"
            placeholder="2026-12-20-cycle"
            value={draft().epochId}
            disabled={!writable()}
            onInput={e => patch({ epochId: e.currentTarget.value })}
          />
        </Row>

        <Row label="外部 Enforce Limit 確認値">
          <input
            name="external_enforce_limit_usd"
            aria-label="外部 Enforce Limit 確認値 (USD)"
            type="text"
            inputmode="decimal"
            class={css.num}
            value={draft().externalEnforceLimitUsd}
            readonly={props.initial.external_limit?.source === 'provider_api'}
            disabled={!writable()}
            onInput={e => patch({ externalEnforceLimitUsd: e.currentTarget.value })}
          />
          <span class={css.unit}>USD</span>
        </Row>

        <Row label="対象暦月（UTC）">
          <input
            name="external_month"
            aria-label="対象暦月 (YYYY-MM UTC)"
            type="text"
            placeholder="2026-12"
            value={draft().externalMonth}
            readonly={props.initial.external_limit?.source === 'provider_api'}
            disabled={!writable()}
            onInput={e => patch({ externalMonth: e.currentTarget.value })}
          />
        </Row>

        <Row label="当月暦月 Spend">
          <input
            name="external_month_spend_usd"
            aria-label="当月暦月 Spend (USD)"
            type="text"
            inputmode="decimal"
            class={css.num}
            value={draft().externalMonthSpendUsd}
            readonly={props.initial.external_limit?.source === 'provider_api'}
            disabled={!writable()}
            onInput={e => patch({ externalMonthSpendUsd: e.currentTarget.value })}
          />
          <span class={css.unit}>USD</span>
        </Row>
      </div>

      <Show when={error()}><p role="alert" class={css.errc}>{error()}</p></Show>
      <Show when={notice() && !dirty()}><p role="status">{notice()}</p></Show>
      <div class={styles.toolbar}>
        <button type="submit" class="primary" disabled={!writable() || !dirty() || !offsetCheck().ok}>
          {saving() ? '保存中…' : '記録する'}
        </button>
        <button
          type="button"
          class="outline"
          disabled={saving() || !dirty()}
          onClick={() => {
            draftState.discard();
            setError('');
          }}
        >
          入力を戻す
        </button>
      </div>
    </form>
  );
}
