/**
 * 組織図のオフライン表示用スナップショットキャッシュ。
 *
 * 接続先サーバー（server）と認証主体（identity）でキーを完全に分離し、
 * 別アカウント・別サーバーの組織図を混ぜない。
 */

import AsyncStorage from '@react-native-async-storage/async-storage';
import type { AgentTeam, ModelCatalog, ModelRoute, ModelPriorityRule, PriorityLedgerEntry, PriorityProvider } from '../../lib/agents-api';
import type { OrgAgent } from './agent-org-model';

const CACHE_PREFIX = 'aoitalk:agent-org-snapshot:v1:';

export type AgentOrgSnapshot = {
  agents: OrgAgent[];
  teams: AgentTeam[];
  canManage: boolean;
  savedAt: string;
  users?: Record<string, string>;
  modelCatalog?: ModelCatalog | null;
  specialtyTeamCount?: number | null;
  supervisorPreview?: ModelRoute | null;
  modelPriorities?: ModelPriorityRule[];
  modelLedger?: PriorityLedgerEntry[];
  modelProviders?: PriorityProvider[];
};

function cacheKey(server: string, identity: string): string {
  return `${CACHE_PREFIX}${encodeURIComponent(server)}::${encodeURIComponent(identity)}`;
}

export async function readAgentOrgSnapshot(
  server: string,
  identity: string,
): Promise<AgentOrgSnapshot | null> {
  try {
    const raw = await AsyncStorage.getItem(cacheKey(server, identity));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<AgentOrgSnapshot> | null;
    if (!parsed || !Array.isArray(parsed.agents) || !Array.isArray(parsed.teams)) {
      return null;
    }
    const users =
      parsed.users && typeof parsed.users === 'object' && !Array.isArray(parsed.users)
        ? Object.fromEntries(
            Object.entries(parsed.users).filter(
              (entry): entry is [string, string] =>
                typeof entry[0] === 'string' && typeof entry[1] === 'string',
            ),
          )
        : undefined;
    const modelCatalog =
      parsed.modelCatalog && Array.isArray(parsed.modelCatalog.providers)
        ? parsed.modelCatalog
        : null;
    const specialtyTeamCount =
      typeof parsed.specialtyTeamCount === 'number' && Number.isFinite(parsed.specialtyTeamCount)
        ? parsed.specialtyTeamCount
        : null;
    const modelPriorities = Array.isArray(parsed.modelPriorities)
      ? parsed.modelPriorities.filter(
          (item): item is ModelPriorityRule =>
            Boolean(item) && typeof item === 'object' && typeof item.id === 'string' && typeof item.ledger_id === 'string',
        )
      : [];
    return {
      agents: parsed.agents,
      teams: parsed.teams,
      canManage: Boolean(parsed.canManage),
      savedAt: typeof parsed.savedAt === 'string' ? parsed.savedAt : '',
      ...(users ? { users } : {}),
      modelCatalog,
      specialtyTeamCount,
      supervisorPreview: null,
      modelPriorities,
      modelLedger: Array.isArray(parsed.modelLedger) ? parsed.modelLedger : [],
      modelProviders: Array.isArray(parsed.modelProviders) ? parsed.modelProviders : [],
    };
  } catch {
    return null;
  }
}

export async function writeAgentOrgSnapshot(
  server: string,
  identity: string,
  snapshot: AgentOrgSnapshot,
): Promise<void> {
  try {
    await AsyncStorage.setItem(cacheKey(server, identity), JSON.stringify(snapshot));
  } catch {
    // キャッシュ書き込み失敗は表示・操作を妨げない
  }
}
