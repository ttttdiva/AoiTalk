import AsyncStorage from "@react-native-async-storage/async-storage";
import { ApiHttpError, fetchApi } from "../lib/api-client";
import { getToken, getTokenAuthScope, getApiUrl } from "../lib/auth";
import { canAttemptAoiTalkServer } from "../stores/network";
import type { components } from "../types/api-types.gen";

export type Repository = components["schemas"]["RepositoryResponse"];
export type Dashboard = components["schemas"]["Dashboard"];
export type RepositoryWork = components["schemas"]["RepositoryWork"];
export type Overview = components["schemas"]["Overview"];
export type ExternalWork = components["schemas"]["ExternalWorkResult"];
export type Read<T> =
  | { state: "fresh" | "cached"; data: T }
  | { state: "unavailable"; data: null };

const generations = new Map<string, number>();

async function read<T>(path: string): Promise<Read<T>> {
  const token = await getToken();
  if (!token) return { state: "unavailable", data: null };
  const server = await getApiUrl();
  const scope = `${getTokenAuthScope(token)}:${server ?? ""}`;
  const currentScope = async () =>
    `${getTokenAuthScope(await getToken())}:${(await getApiUrl()) ?? ""}`;
  const key = `aoitalk:repository-read:v1:${scope}:${path}`;
  const generation = generations.get(key) ?? 0;
  if (canAttemptAoiTalkServer()) {
    try {
      const data = await fetchApi<T>(path);
      if ((await currentScope()) !== scope || (generations.get(key) ?? 0) !== generation)
        return { state: "unavailable", data: null };
      await AsyncStorage.setItem(key, JSON.stringify(data));
      if ((generations.get(key) ?? 0) !== generation) {
        await AsyncStorage.removeItem(key);
        return { state: "unavailable", data: null };
      }
      if ((await currentScope()) !== scope) return { state: "unavailable", data: null };
      return { state: "fresh", data };
    } catch (error) {
      const status = error instanceof ApiHttpError ? error.status : undefined;
      if (status === 401 || status === 403 || status === 404) {
        generations.set(key, (generations.get(key) ?? 0) + 1);
        await AsyncStorage.removeItem(key);
        return { state: "unavailable", data: null };
      }
    }
  }
  try {
    const cached = await AsyncStorage.getItem(key);
    if (cached !== null && (await currentScope()) === scope && (generations.get(key) ?? 0) === generation)
      return { state: "cached", data: JSON.parse(cached) as T };
  } catch {
    /* no valid snapshot */
  }
  return { state: "unavailable", data: null };
}
const root = "/api/apps/repositories";
const repoPath = (id: string) => `${root}/${encodeURIComponent(id)}`;
async function post<T>(path: string, body?: unknown): Promise<T> {
  if (!(await getToken()) || !canAttemptAoiTalkServer())
    throw new Error("オフラインでは操作できません");
  return fetchApi<T>(path, {
    method: "POST",
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
}
export const repositoryReads = {
  list: () => read<Repository[]>(root),
  rescan: (id: string) => post<Repository>(`${repoPath(id)}/rescan`),
  dashboard: () => read<Dashboard>(`${root}/dashboard`),
  work: (id: string) => read<RepositoryWork>(`${repoPath(id)}/work-items`),
  branches: (id: string) => read<ExternalWork[]>(`${repoPath(id)}/branches`),
  overview: (id: string) => read<Overview>(`${repoPath(id)}/overview`),
  external: (id: string) =>
    read<ExternalWork[]>(`${repoPath(id)}/external-work`),
  create: (input: components["schemas"]["RepositoryCreate"]) =>
    post<Repository>(root, input),
  externalAction: (id: string, workId: string, action: "integrate" | "cleanup") =>
    post<components["schemas"]["OperationResult"]>(`${repoPath(id)}/external-work/${encodeURIComponent(workId)}/${action}`),
  document: (id: string, path: string, kind: "document" | "log") =>
    read<components["schemas"]["Content"]>(
      `${repoPath(id)}/${kind}?path=${encodeURIComponent(path)}`,
    ),
};
