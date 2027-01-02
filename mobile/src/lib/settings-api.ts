import { fetchApi } from './api-client';
import type { AppSettingsResponse } from '../types/api';

export type SettingPatchValue = boolean | string | number | string[];

export const settingsApi = {
  async get(): Promise<AppSettingsResponse> {
    return fetchApi<AppSettingsResponse>('/api/settings');
  },

  async update(key: string, value: SettingPatchValue, persist = true): Promise<{ success?: boolean }> {
    return fetchApi<{ success?: boolean }>('/api/settings', {
      method: 'PATCH',
      body: JSON.stringify({ key, value, persist }),
    });
  },

  async updateBatch(
    items: Array<{ key: string; value: SettingPatchValue }>,
    persist = true,
  ): Promise<{ success?: boolean }> {
    return fetchApi<{ success?: boolean }>('/api/settings/batch', {
      method: 'PATCH',
      body: JSON.stringify({ items, persist }),
    });
  },
};
