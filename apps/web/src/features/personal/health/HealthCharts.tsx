import { For, Show } from 'solid-js';
import type { CheckupTrendSeries, DriveHealthSummaryRow } from './healthApi';
import h from './Health.module.css';

export function TrendSparkChart(props: { series: CheckupTrendSeries }) {
  const numericPoints = () =>
    props.series.points.filter((p): p is typeof p & { value_numeric: number } => p.value_numeric !== null);

  const bounds = () => {
    const pts = numericPoints();
    const vals = pts.map((p) => p.value_numeric);
    const refLow = pts.find((p) => p.ref_low !== null)?.ref_low ?? null;
    const refHigh = pts.find((p) => p.ref_high !== null)?.ref_high ?? null;
    if (refLow !== null) vals.push(refLow);
    if (refHigh !== null) vals.push(refHigh);
    const min = vals.length ? Math.min(...vals) : 0;
    const max = vals.length ? Math.max(...vals) : 100;
    const pad = Math.max((max - min) * 0.15, 1);
    return { min: min - pad, max: max + pad, refLow, refHigh };
  };

  const W = 320;
  const H = 110;
  const PX = 20;
  const PY = 14;

  const yFor = (val: number) => {
    const { min, max } = bounds();
    const ratio = (val - min) / Math.max(max - min, 0.0001);
    return H - PY - ratio * (H - PY * 2);
  };

  const xFor = (index: number, count: number) => {
    if (count <= 1) return W / 2;
    return PX + (index / (count - 1)) * (W - PX * 2);
  };

  const polyline = () => {
    const pts = numericPoints();
    return pts.map((p, idx) => `${xFor(idx, pts.length).toFixed(1)},${yFor(p.value_numeric).toFixed(1)}`).join(' ');
  };

  const refBand = () => {
    const { refLow, refHigh } = bounds();
    if (refLow === null && refHigh === null) return null;
    const top = refHigh !== null ? yFor(refHigh) : PY;
    const bottom = refLow !== null ? yFor(refLow) : H - PY;
    return { y: Math.min(top, bottom), height: Math.max(Math.abs(bottom - top), 2) };
  };

  return (
    <div class={h.chartWrap}>
      <div class={h.between}>
        <strong>
          {props.series.display_name}
          <Show when={props.series.unit}>
            <span class={h.muted}> ({props.series.unit})</span>
          </Show>
        </strong>
        <div class={h.row}>
          <Show when={props.series.consecutive_rise_count >= 2}>
            <span class={`${h.badge} ${h.badgeDanger}`}>連続上昇 ({props.series.consecutive_rise_count + 1}回)</span>
          </Show>
          <Show when={props.series.latest_flag !== 'normal' && props.series.latest_flag !== 'unknown'}>
            <span class={`${h.badge} ${h.badgeDanger}`}>{props.series.latest_flag}</span>
          </Show>
        </div>
      </div>

      <Show
        when={numericPoints().length > 0}
        fallback={<p class={h.muted}>数値以外の結果（{props.series.points.map((p) => `${p.exam_date}: ${p.raw_value}`).join(' / ')}）</p>}
      >
        <svg class={h.chartSvg} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${props.series.display_name}の経年推移`}>
          <Show when={refBand()}>
            {(band) => (
              <rect
                x={PX}
                y={band().y}
                width={W - PX * 2}
                height={band().height}
                fill="var(--accent)"
                opacity="0.45"
                rx="3"
              />
            )}
          </Show>
          <Show when={numericPoints().length > 1}>
            <polyline
              fill="none"
              stroke="var(--primary)"
              stroke-width="2.2"
              stroke-linejoin="round"
              stroke-linecap="round"
              points={polyline()}
            />
          </Show>
          <For each={numericPoints()}>
            {(pt, idx) => (
              <g>
                <circle
                  cx={xFor(idx(), numericPoints().length)}
                  cy={yFor(pt.value_numeric)}
                  r="4"
                  fill={
                    pt.flag === 'high' || pt.flag === 'low' || pt.flag === 'abnormal' || pt.flag === 'recheck'
                      ? 'var(--destructive)'
                      : 'var(--primary)'
                  }
                  stroke="var(--background)"
                  stroke-width="1.5"
                />
                <title>{`${pt.exam_date}: ${pt.raw_value} ${pt.unit}`}</title>
              </g>
            )}
          </For>
        </svg>
        <div class={h.between}>
          <span class={`${h.muted} ${h.num}`}>
            最古: {numericPoints()[0]?.exam_date} ({numericPoints()[0]?.raw_value})
          </span>
          <span class={`${h.muted} ${h.num}`}>
            最新: {numericPoints()[numericPoints().length - 1]?.exam_date} ({numericPoints()[numericPoints().length - 1]?.raw_value})
          </span>
        </div>
      </Show>
    </div>
  );
}

export function MetricBarChart(props: {
  title: string;
  unit: string;
  rows: DriveHealthSummaryRow[];
  useTotal: boolean;
}) {
  const values = () =>
    props.rows.map((r) => {
      const raw = props.useTotal ? r.total ?? r.mean : r.mean;
      const num = Number(raw);
      return { row: r, val: Number.isFinite(num) ? num : 0 };
    });

  const maxVal = () => Math.max(...values().map((v) => v.val), 1);
  const W = 320;
  const H = 104;
  const PY = 10;

  const barGeom = (index: number, val: number) => {
    const count = values().length;
    const slotW = (W - 12) / Math.max(count, 1);
    const barW = Math.max(Math.min(slotW * 0.72, 22), 3);
    const x = 6 + index * slotW + (slotW - barW) / 2;
    const barH = Math.max((val / maxVal()) * (H - PY * 2), 2);
    const y = H - PY - barH;
    return { x, y, barW, barH };
  };

  return (
    <div class={h.chartWrap}>
      <div class={h.between}>
        <strong>{props.title}</strong>
        <span class={h.muted}>{props.unit}</span>
      </div>
      <Show when={values().length > 0} fallback={<p class={h.muted}>この期間の記録はありません。</p>}>
        <svg class={h.chartSvg} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${props.title}の推移`}>
          <For each={values()}>
            {(item, idx) => (
              <rect
                x={barGeom(idx(), item.val).x}
                y={barGeom(idx(), item.val).y}
                width={barGeom(idx(), item.val).barW}
                height={barGeom(idx(), item.val).barH}
                rx="2"
                fill={item.row.partial ? 'var(--muted-foreground)' : 'var(--primary)'}
                opacity={item.row.partial ? '0.6' : '0.9'}
              >
                <title>{`${item.row.start}: ${item.val} ${props.unit}${item.row.partial ? '（集計中）' : ''}`}</title>
              </rect>
            )}
          </For>
        </svg>
        <div class={h.between}>
          <span class={`${h.muted} ${h.num}`}>{values()[0]?.row.start}</span>
          <span class={`${h.muted} ${h.num}`}>
            最新: {values()[values().length - 1]?.val} {props.unit}
          </span>
        </div>
      </Show>
    </div>
  );
}
