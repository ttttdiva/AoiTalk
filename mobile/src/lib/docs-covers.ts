import AsyncStorage from "@react-native-async-storage/async-storage";
import * as Crypto from "expo-crypto";
import { fetchApi, getCredentialIdentityRevision } from "./api-client";
import { getApiUrl, getTokenAuthScope, getTokenSnapshot } from "./auth";

export type DocsCover = { attachment_id: string; mime_type: string } | null;

/** Covers are scoped to the configured server and account; offline reads never call the API. */
export async function getDocsCovers(nodeIds: string[], online: boolean): Promise<Record<string, DocsCover>> {
  const ids = [...new Set(nodeIds.filter(Boolean))];
  if (!ids.length) return {};
  const revision = await getCredentialIdentityRevision();
  const [server, token] = await Promise.all([getApiUrl(), getTokenSnapshot()]);
  const scope = await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256, `${server}:${getTokenAuthScope(token.token)}`);
  const keys = ids.map((id) => `docs-cover:${scope}:${id}`);
  const cached = await AsyncStorage.multiGet(keys);
  const covers: Record<string, DocsCover> = {};
  cached.forEach(([, value], index) => {
    if (!value) return;
    try {
      const cover: unknown = JSON.parse(value);
      if (cover === null || (typeof cover === "object" && cover !== null && typeof (cover as { attachment_id?: unknown }).attachment_id === "string" && typeof (cover as { mime_type?: unknown }).mime_type === "string")) covers[ids[index]] = cover as DocsCover;
    } catch { /* Ignore corrupt cache entries. */ }
  });
  if (revision !== await getCredentialIdentityRevision()) return {};
  if (!online) return covers;
  for (let offset = 0; offset < ids.length; offset += 200) {
    const chunk = ids.slice(offset, offset + 200);
    try {
      const response = await fetchApi<{ covers: Record<string, DocsCover> }>("/api/docs/attachments/covers", { method: "POST", body: JSON.stringify({ node_ids: chunk }) });
      if (revision !== await getCredentialIdentityRevision()) return {};
      const entries: [string, string][] = [];
      for (const id of chunk) {
        if (!Object.prototype.hasOwnProperty.call(response.covers ?? {}, id)) continue;
        const value = response.covers[id];
        if (value !== null && (!value || typeof value.attachment_id !== "string" || typeof value.mime_type !== "string")) continue;
        covers[id] = value;
        entries.push([`docs-cover:${scope}:${id}`, JSON.stringify(value)]);
      }
      if (entries.length) await AsyncStorage.multiSet(entries);
      if (revision !== await getCredentialIdentityRevision()) return {};
    } catch {
      if (revision !== await getCredentialIdentityRevision()) return {};
      // Cached values remain usable if the server is unreachable.
    }
  }
  return covers;
}
