import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import Screen from '../index';

const ok = (body: unknown, status = 200) => Response.json(body, { status });

const SAMPLE_OVERVIEW = {
  generated_at: '2026-12-23T10:00:00+09:00',
  today_jst: '2026-12-23',
  today_summary_lines: ['直近7日の平均歩数は7,800歩（4週基準比 -8%）です。'],
  highlights: [
    { metric: 'steps', label: '歩数', summary: '7,800歩 / 日', status: 'normal' },
    { metric: 'sleep_minutes', label: '睡眠', summary: '6.1時間（基準比 -35分）', status: 'attention' },
  ],
  wearable_status: 'fresh',
  wearable_synced_at: '2026-12-23T09:30:00+09:00',
  unknown_csv_columns: [],
  latest_checkup: {
    id: 'ck-1',
    exam_date: '2026-10-15',
    exam_type: 'annual',
    facility_name: '東京健診センター',
    notes: '',
    extraction_status: 'verified',
    extraction_provider: null,
    has_attachment: false,
    source_docs_node_id: null,
    unread_pages: [],
    items: [],
    abnormal_count: 1,
    unconfirmed_count: 0,
    created_at: '2026-10-15T00:00:00Z',
    updated_at: '2026-10-15T00:00:00Z',
  },
  checkup_abnormal_items: [
    {
      id: 'it-1',
      raw_name: 'LDLコレステロール',
      item_key: 'ldl_cholesterol',
      category: 'lipid',
      raw_value: '148',
      value_numeric: 148,
      unit: 'mg/dL',
      ref_low: 60,
      ref_high: 119,
      ref_text: '60-119',
      printed_flag: 'high',
      computed_flag: 'high',
      confirmed: true,
      needs_review: false,
    },
  ],
  recent_meals: [],
  meal_recorded_days_30d: 4,
  recent_logs: [],
  upcoming_care_plans: [
    {
      id: 'pl-1',
      kind: 'recheck',
      title: '脂質再検査',
      status: 'active',
      due_date: '2027-01-20',
      remind_days_before: 7,
      metric_key: null,
      target_value: null,
      target_min: null,
      target_max: null,
      unit: '',
      cadence: '',
      related_checkup_id: 'ck-1',
      related_item_key: 'ldl_cholesterol',
      linked_task_id: null,
      notes: '',
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-01T00:00:00Z',
    },
  ],
  active_goals: [],
  insights: [
    {
      kind: 'checkup_trend',
      severity: 'caution',
      title: 'LDLコレステロールが連続上昇中',
      detail: '3回連続で上昇しています。',
      disclaimer: '医療診断ではありません。',
    },
  ],
  medical_disclaimer: '本画面は個人の健康管理・記録整理を目的とした情報であり、医療診断・治療の代替ではありません。',
};

const SAMPLE_PREFS = {
  ai_chat_enabled: true,
  allowed_domains: ['wearable', 'checkups', 'meals', 'logs', 'plans'],
  require_privacy_guard: true,
  insights_notifications_enabled: true,
  updated_at: '2026-12-23T09:00:00Z',
  privacy_notice: 'プライベートチャットのみ参照可能です。',
};

function mountHealth(
  handler: (url: string, method: string, body: unknown) => Response | Promise<Response>,
  profile = 'personal',
) {
  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    const method = init?.method ?? 'GET';
    const raw = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
    return handler(String(url), method, raw);
  });
  vi.stubGlobal('fetch', fetcher);
  const navigate = vi.fn();
  const user = { id: 'owner-1', role: 'user', display_name: 'Owner', username: 'owner', auth_source: 'local' };
  render(() => (
    <Screen
      route={{ section: 'personal', id: 'health' }}
      user={user}
      capabilities={{ profile, features: {} }}
      navigate={navigate}
      registerGuard={() => () => {}}
      online
    />
  ));
  return { fetcher, navigate };
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test('Enterprise プロファイルでは健康管理APIを呼ばずアクセスを拒否する', () => {
  const { fetcher } = mountHealth(() => ok({}), 'enterprise');
  flush();
  expect(fetcher).not.toHaveBeenCalled();
  expect(screen.getByRole('alert')).toHaveTextContent('本人用の画面を開けません');
});

test('健康管理ダッシュボードの概要・AI設定トグル・タスク作成が動作する', async () => {
  const calls: Array<{ url: string; method: string; body: unknown }> = [];
  mountHealth((url, method, body) => {
    calls.push({ url, method, body });
    if (url.endsWith('/api/personal-health/overview')) return ok(SAMPLE_OVERVIEW);
    if (url.endsWith('/api/personal-health/preferences') && method === 'GET') return ok(SAMPLE_PREFS);
    if (url.endsWith('/api/personal-health/preferences') && method === 'PATCH') {
      return ok({ ...SAMPLE_PREFS, ...(body as Record<string, unknown>) });
    }
    if (url.endsWith('/api/personal-health/plans/pl-1/task') && method === 'POST') {
      return ok({ plan_id: 'pl-1', task_id: 'task-99', created: true, title: '脂質再検査', due_date: '2027-01-20' });
    }
    return ok({}, 404);
  });

  await screen.findByText('今日の一枚（2026-12-23）');
  expect(screen.getByText('LDLコレステロールが連続上昇中')).toBeInTheDocument();
  expect(screen.getByRole('note')).toHaveTextContent('医療診断・治療の代替ではありません');

  const taskBtn = screen.getByRole('button', { name: 'AoiTalkタスク作成' });
  fireEvent.click(taskBtn);
  flush();
  await waitFor(() =>
    expect(calls.some((c) => c.url.endsWith('/api/personal-health/plans/pl-1/task') && c.method === 'POST')).toBe(true),
  );

  const aiToggle = screen.getByLabelText('プライベートチャットからの健康データ参照を許可');
  fireEvent.click(aiToggle);
  flush();
  await waitFor(() =>
    expect(calls.some((c) => c.url.endsWith('/api/personal-health/preferences') && c.method === 'PATCH')).toBe(true),
  );
});

test('健診・食事・受診用サマリーの各タブが正常に描画される', async () => {
  mountHealth((url) => {
    if (url.endsWith('/api/personal-health/overview')) return ok(SAMPLE_OVERVIEW);
    if (url.endsWith('/api/personal-health/preferences')) return ok(SAMPLE_PREFS);
    if (url.endsWith('/api/personal-health/checkups/history')) {
      return ok({
        checkups: [SAMPLE_OVERVIEW.latest_checkup],
        series: [
          {
            item_key: 'ldl_cholesterol',
            display_name: 'LDLコレステロール',
            category: 'lipid',
            unit: 'mg/dL',
            consecutive_rise_count: 2,
            latest_flag: 'high',
            points: [
              { checkup_id: 'c1', exam_date: '2024-10-01', raw_value: '115', value_numeric: 115, unit: 'mg/dL', ref_low: 60, ref_high: 119, ref_text: '60-119', flag: 'normal' },
              { checkup_id: 'c2', exam_date: '2025-10-01', raw_value: '132', value_numeric: 132, unit: 'mg/dL', ref_low: 60, ref_high: 119, ref_text: '60-119', flag: 'high' },
              { checkup_id: 'ck-1', exam_date: '2026-10-15', raw_value: '148', value_numeric: 148, unit: 'mg/dL', ref_low: 60, ref_high: 119, ref_text: '60-119', flag: 'high' },
            ],
          },
        ],
        excluded_unconfirmed_checkups: 1,
      });
    }
    if (url.includes('/api/personal-health/meals')) {
      return ok({
        meals: [],
        recorded_days: 4,
        unrecorded_days: 26,
        window_days: 30,
        note: '未記録の日は欠食や0kcalとして扱いません。',
      });
    }
    if (url.includes('/api/personal-health/visit-summary')) {
      return ok({
        generated_at: '2026-12-23T10:00:00+09:00',
        window_days: 90,
        latest_checkup: SAMPLE_OVERVIEW.latest_checkup,
        abnormal_or_rising_series: [],
        recent_symptoms_and_notes: [],
        medications: [],
        blood_pressure_logs: [],
        weight_logs: [],
        upcoming_care_plans: SAMPLE_OVERVIEW.upcoming_care_plans,
        medical_disclaimer: SAMPLE_OVERVIEW.medical_disclaimer,
      });
    }
    return ok({}, 404);
  });

  await screen.findByText('今日の一枚（2026-12-23）');

  fireEvent.click(screen.getByRole('button', { name: '健診・検査' }));
  flush();
  await screen.findByText('経年推移グラフ（確認済み項目）');
  expect(screen.getByRole('img', { name: 'LDLコレステロールの経年推移' })).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '食事' }));
  flush();
  await screen.findByText(/未記録の日は欠食や0kcalとして扱いません/);

  fireEvent.click(screen.getByRole('button', { name: '受診用サマリー' }));
  flush();
  await screen.findByText('受診前 1ページサマリー');
});
