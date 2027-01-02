import { Show } from 'solid-js';
import { StatusBadge } from './Section';
import styles from './settings.module.css';

type Status = { label: string; tone: 'ok' | 'warn' | 'error' | 'neutral' };

/** 上限に対する使用率（%）。どちらかが分からない時は 0 にせず null を返す。上限超過は 100 を超える。 */
export function usedPercent(used: number | null | undefined, limit: number | null | undefined): number | null {
  if (used == null || limit == null || !Number.isFinite(used) || !Number.isFinite(limit) || limit <= 0) return null;
  return Math.max(0, (used / limit) * 100);
}

/** 端数で「0%」「100%」に見せない。 */
export function percentText(percent: number): string {
  if (percent > 0 && percent < 1) return '1%未満';
  return `${percent < 100 ? Math.floor(percent) : Math.round(percent)}%`;
}

/** 残りが少ない（4分の3以上を使った）・使い切った、を色と言葉の両方で示すための段階。 */
export function usageStatus(percent: number | null, remaining?: number | null): Status | undefined {
  if (remaining === 0 || (percent != null && percent >= 100)) return { label: '枠切れ', tone: 'error' };
  if (percent != null && percent >= 75) return { label: '残り少', tone: 'warn' };
  return undefined;
}

/** 現在の使用率を表す1本の棒。分からない時は破線の枠と「使用率 不明」を出す。 */
export function UsageMeter(props: {
  label: string;
  percent: number | null;
  detail: string;
  status?: Status | undefined;
  /** 今の値ではない（前回値）時は、棒の色を弱める。 */
  past?: boolean | undefined;
}) {
  const text = () => props.percent == null ? '使用率 不明' : `使用 ${percentText(props.percent)}`;
  const filled = () => Math.min(100, props.percent ?? 0);
  const level = () => props.past ? 'past' : (props.status ?? usageStatus(props.percent))?.tone;
  return (
    <div class={styles.meter}>
      <span class={styles.meterName}>{props.label}</span>
      <Show when={props.status}>{status => <StatusBadge tone={status().tone}>{status().label}</StatusBadge>}</Show>
      <span class={styles.meterPercent}>{text()}</span>
      <Show
        when={props.percent != null}
        fallback={<span class={[styles.meterTrack, styles.meterUnknown]} aria-hidden="true" />}
      >
        <span
          class={styles.meterTrack}
          role="meter"
          aria-label={`${props.label}の使用率`}
          aria-valuemin="0"
          aria-valuemax="100"
          aria-valuenow={filled()}
          aria-valuetext={text()}
          title={`${props.label} ・ ${text()} ・ ${props.detail}`}
        >
          <i data-level={level()} style={{ width: filled() > 0 ? `max(3px, ${filled()}%)` : '0' }} />
        </span>
      </Show>
      <span class={styles.meterDetail}>{props.detail}</span>
    </div>
  );
}
