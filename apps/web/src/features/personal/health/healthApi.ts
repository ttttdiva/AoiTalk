import type { components } from '../../../openapi';
import { api, apiUrl, json, type RequestOptions } from '../../../platform';

type Schemas = components['schemas'];
type Defined<T> = { [K in keyof T]-?: T[K] };

export type HealthDomain = 'wearable' | 'checkups' | 'meals' | 'logs' | 'plans';
export type CheckupFlag = 'normal' | 'high' | 'low' | 'abnormal' | 'recheck' | 'unknown';

export type CheckupItem = Defined<Schemas['CheckupItemOut']>;
export type CheckupRecord = Defined<Omit<Schemas['CheckupOut'], 'items'>> & {
  items: CheckupItem[];
};
export type CheckupTrendPoint = Defined<Schemas['CheckupTrendPoint']>;
export type CheckupTrendSeries = Defined<Omit<Schemas['CheckupTrendSeries'], 'points'>> & {
  points: CheckupTrendPoint[];
};
export type CheckupHistoryResponse = Defined<Omit<Schemas['CheckupHistoryResponse'], 'checkups' | 'series'>> & {
  checkups: CheckupRecord[];
  series: CheckupTrendSeries[];
};
export type NutritionValues = Defined<Schemas['NutritionValues']>;
export type MealRecord = Defined<Omit<Schemas['MealOut'], 'items' | 'estimated' | 'edited' | 'effective'>> & {
  items: Array<Defined<Schemas['MealItemSchema']>>;
  estimated: NutritionValues;
  edited: NutritionValues | null;
  effective: NutritionValues;
};
export type MealListResponse = Defined<Omit<Schemas['MealListResponse'], 'meals'>> & {
  meals: MealRecord[];
};
export type HealthLogRecord = Defined<Schemas['HealthLogOut']>;
export type HealthPlanRecord = Defined<Schemas['HealthPlanOut']>;
export type HealthPreferences = Defined<Schemas['HealthPreferencesOut']>;
export type HealthInsightItem = Defined<Schemas['HealthInsightItem']>;
export type HealthBaselineHighlight = Defined<Schemas['HealthBaselineHighlight']>;
export type HealthOverviewResponse = Defined<
  Omit<
    Schemas['HealthOverviewResponse'],
    | 'highlights'
    | 'latest_checkup'
    | 'checkup_abnormal_items'
    | 'recent_meals'
    | 'recent_logs'
    | 'upcoming_care_plans'
    | 'active_goals'
    | 'insights'
  >
> & {
  highlights: HealthBaselineHighlight[];
  latest_checkup: CheckupRecord | null;
  checkup_abnormal_items: CheckupItem[];
  recent_meals: MealRecord[];
  recent_logs: HealthLogRecord[];
  upcoming_care_plans: HealthPlanRecord[];
  active_goals: HealthPlanRecord[];
  insights: HealthInsightItem[];
};
export type VisitSummaryResponse = Defined<
  Omit<
    Schemas['VisitSummaryResponse'],
    | 'latest_checkup'
    | 'abnormal_or_rising_series'
    | 'recent_symptoms_and_notes'
    | 'medications'
    | 'blood_pressure_logs'
    | 'weight_logs'
    | 'upcoming_care_plans'
  >
> & {
  latest_checkup: CheckupRecord | null;
  abnormal_or_rising_series: CheckupTrendSeries[];
  recent_symptoms_and_notes: HealthLogRecord[];
  medications: HealthLogRecord[];
  blood_pressure_logs: HealthLogRecord[];
  weight_logs: HealthLogRecord[];
  upcoming_care_plans: HealthPlanRecord[];
};

export interface DriveHealthSettings {
  configured: boolean;
  connected: boolean;
  email: string | null;
  folder_ids: string[];
  enabled: boolean;
  imported_files: number;
  last_sync_at: string | null;
  sync_status: string;
}

export interface DriveHealthSummaryRow {
  start: string;
  end: string;
  metric: string;
  unit: string;
  count: number;
  days: number;
  missing_days: number;
  partial: boolean;
  min: string;
  max: string;
  mean: string;
  total: string | null;
  completed_mean: string | null;
}

export interface DriveHealthCoverage {
  metric: string;
  recorded_days: number;
  missing_days: number;
  today_recorded: boolean | null;
}

export interface DriveHealthSummary {
  status: string;
  period: string;
  start: string;
  end: string;
  skipped_files: number;
  rows: DriveHealthSummaryRow[];
  coverage: DriveHealthCoverage[];
  conflict_metrics: string[];
  synced_at: string | null;
  unknown_columns: string[];
}

export interface DriveFolderItem {
  id: string;
  name: string;
}

export interface HealthImageUploadResponse {
  kind: 'checkup' | 'meal';
  checkup: CheckupRecord | null;
  meal: MealRecord | null;
  provider: string | null;
  fallback_reason: string | null;
  unread_pages: number[];
}

export interface PlanTaskLinkResponse {
  plan_id: string;
  task_id: string;
  created: boolean;
  title: string;
  due_date: string | null;
}

const H = '/api/personal-health';
const D = '/api/personal-health-drive';

function req<T>(path: string, opts?: RequestOptions): Promise<T> {
  return api<T>(path, opts);
}

export const healthApi = {
  overview: () => req<HealthOverviewResponse>(`${H}/overview`),
  visitSummary: (days = 90) => req<VisitSummaryResponse>(`${H}/visit-summary?days=${days}`),

  checkupHistory: () => req<CheckupHistoryResponse>(`${H}/checkups/history`),
  createCheckup: (body: Record<string, unknown>) =>
    req<CheckupRecord>(`${H}/checkups`, json('POST', body)),
  updateCheckup: (id: string, body: Record<string, unknown>) =>
    req<CheckupRecord>(`${H}/checkups/${id}`, json('PATCH', body)),
  deleteCheckup: (id: string) =>
    req<{ deleted: boolean }>(`${H}/checkups/${id}`, { method: 'DELETE' }),
  uploadCheckup: (file: File, examDate?: string) => {
    const form = new FormData();
    form.append('file', file);
    if (examDate) form.append('exam_date', examDate);
    return req<HealthImageUploadResponse>(`${H}/checkups/upload`, { method: 'POST', body: form });
  },

  listMeals: (start?: string, end?: string) => {
    const qs = new URLSearchParams();
    if (start) qs.set('start', start);
    if (end) qs.set('end', end);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return req<MealListResponse>(`${H}/meals${suffix}`);
  },
  createMeal: (body: Record<string, unknown>) =>
    req<MealRecord>(`${H}/meals`, json('POST', body)),
  updateMeal: (id: string, body: Record<string, unknown>) =>
    req<MealRecord>(`${H}/meals/${id}`, json('PATCH', body)),
  deleteMeal: (id: string) =>
    req<{ deleted: boolean }>(`${H}/meals/${id}`, { method: 'DELETE' }),
  uploadMeal: (file: File, slot: string, dateJst?: string) => {
    const form = new FormData();
    form.append('file', file);
    form.append('meal_slot', slot);
    if (dateJst) form.append('eaten_date_jst', dateJst);
    return req<HealthImageUploadResponse>(`${H}/meals/upload`, { method: 'POST', body: form });
  },
  mealPhotoUrl: (id: string) => apiUrl(`${H}/meals/${id}/photo`),

  listLogs: () => req<{ logs: HealthLogRecord[] }>(`${H}/logs`),
  createLog: (body: Record<string, unknown>) =>
    req<HealthLogRecord>(`${H}/logs`, json('POST', body)),
  deleteLog: (id: string) =>
    req<{ deleted: boolean }>(`${H}/logs/${id}`, { method: 'DELETE' }),

  listPlans: () => req<{ plans: HealthPlanRecord[] }>(`${H}/plans`),
  createPlan: (body: Record<string, unknown>) =>
    req<HealthPlanRecord>(`${H}/plans`, json('POST', body)),
  updatePlan: (id: string, body: Record<string, unknown>) =>
    req<HealthPlanRecord>(`${H}/plans/${id}`, json('PATCH', body)),
  deletePlan: (id: string) =>
    req<{ deleted: boolean }>(`${H}/plans/${id}`, { method: 'DELETE' }),
  createPlanTask: (id: string) =>
    req<PlanTaskLinkResponse>(`${H}/plans/${id}/task`, { method: 'POST' }),

  getPreferences: () => req<HealthPreferences>(`${H}/preferences`),
  updatePreferences: (body: Partial<HealthPreferences>) =>
    req<HealthPreferences>(`${H}/preferences`, json('PATCH', body)),

  driveSettings: () => req<DriveHealthSettings>(`${D}/settings`),
  driveConnect: () => req<{ authorization_url: string }>(`${D}/connect`, { method: 'POST' }),
  driveFolders: () => req<DriveFolderItem[]>(`${D}/folders`),
  driveConfig: (folder_ids: string[], enabled: boolean) =>
    req<DriveHealthSettings>(`${D}/config`, json('PUT', { folder_ids, enabled })),
  driveSync: () => req<DriveHealthSettings>(`${D}/sync`, { method: 'POST' }),
  driveDisconnect: (delete_history = false) =>
    req<DriveHealthSettings>(`${D}/disconnect`, json('POST', { delete_history })),
  driveSummary: (period: 'day' | 'week' | 'month' = 'day') =>
    req<DriveHealthSummary>(`${D}/summary?period=${period}`),
};
