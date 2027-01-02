import { createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';
import type { ScreenProps } from '../../../platform';
import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { CheckupsTab } from './CheckupsTab';
import { healthApi, type HealthOverviewResponse, type HealthPreferences } from './healthApi';
import { LogsCareTab } from './LogsCareTab';
import { MealsTab } from './MealsTab';
import { OverviewTab } from './OverviewTab';
import { VisitSummaryPrint } from './VisitSummaryPrint';
import { WearableTab } from './WearableTab';
import h from './Health.module.css';

type HealthTab = 'overview' | 'wearable' | 'checkups' | 'meals' | 'logs' | 'visit';

const TABS: ReadonlyArray<readonly [HealthTab, string]> = [
  ['overview', '概要'],
  ['wearable', 'スマートウォッチ'],
  ['checkups', '健診・検査'],
  ['meals', '食事'],
  ['logs', '体調・予定'],
  ['visit', '受診用サマリー'],
];

export function HealthScreen(_props: { ctx: ScreenProps }) {
  const [tab, setTab] = createSignal<HealthTab>('overview');
  const [overview, setOverview] = createSignal<HealthOverviewResponse | null>(null);
  const [preferences, setPreferences] = createSignal<HealthPreferences | null>(null);
  const [error, setError] = createSignal<string | null>(null);

  async function loadOverview() {
    setError(null);
    try {
      const [ov, prefs] = await Promise.all([
        healthApi.overview(),
        healthApi.getPreferences(),
      ]);
      setOverview(ov);
      setPreferences(prefs);
    } catch (err) {
      setError(err instanceof Error ? err.message : '健康ダッシュボードの読み込みに失敗しました。');
    }
  }

  onSettled(() => {
    void loadOverview();
  });

  return (
    <div class={h.root}>
      <RefreshOnReturn run={() => void loadOverview()} />
      <nav class={`${h.subnav} ${h.noPrint}`} aria-label="健康管理タブ">
        <For each={TABS}>
          {([key, label]) => (
            <button
              type="button"
              aria-pressed={tab() === key ? 'true' : 'false'}
              onClick={() => setTab(key)}
            >
              {label}
            </button>
          )}
        </For>
      </nav>

      <Show when={error()}>
        <p class={h.disclaimer} role="alert">{error()}</p>
      </Show>

      <Switch>
        <Match when={tab() === 'overview'}>
          <OverviewTab
            overview={overview()}
            preferences={preferences()}
            onPreferencesChange={setPreferences}
            onRefresh={() => void loadOverview()}
            onJumpTab={(next) => setTab(next)}
          />
        </Match>
        <Match when={tab() === 'wearable'}>
          <WearableTab onRefresh={() => void loadOverview()} />
        </Match>
        <Match when={tab() === 'checkups'}>
          <CheckupsTab onRefresh={() => void loadOverview()} />
        </Match>
        <Match when={tab() === 'meals'}>
          <MealsTab onRefresh={() => void loadOverview()} />
        </Match>
        <Match when={tab() === 'logs'}>
          <LogsCareTab onRefresh={() => void loadOverview()} />
        </Match>
        <Match when={tab() === 'visit'}>
          <VisitSummaryPrint />
        </Match>
      </Switch>
    </div>
  );
}
