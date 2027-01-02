import * as FileSystem from "expo-file-system/legacy";
import { downloadFileToDevice } from "../../lib/files-download";
import { jobsApi, type Job } from "../../lib/jobs-api";

function bytesToBase64(value: ArrayBuffer): string {
  const bytes = new Uint8Array(value);
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  let result = "";
  for (let index = 0; index < bytes.length; index += 3) {
    const first = bytes[index];
    const second = bytes[index + 1];
    const third = bytes[index + 2];
    result += alphabet[first >> 2];
    result += alphabet[((first & 3) << 4) | ((second ?? 0) >> 4)];
    result += second === undefined ? "=" : alphabet[((second & 15) << 2) | ((third ?? 0) >> 6)];
    result += third === undefined ? "=" : alphabet[third & 63];
  }
  return result;
}

/** Always fetch the canonical artifact body, even if the projection has a preview. */
export async function saveJobArtifact(jobId: string, item: NonNullable<Job["artifacts"]>[number]): Promise<void> {
  const root = FileSystem.cacheDirectory;
  if (!root) throw new Error("一時保存先がありません");
  const name = (item.title || item.id).replace(/[\\/:*?"<>|]/g, "_");
  const uri = `${root}job-${Date.now()}-${name}`;
  try {
    const bytes = await jobsApi.artifact(jobId, item.id);
    await FileSystem.writeAsStringAsync(uri, bytesToBase64(bytes), { encoding: FileSystem.EncodingType.Base64 });
    await downloadFileToDevice({ name, path: uri, type: "file", source: "server" }, async () => uri);
  } finally {
    await FileSystem.deleteAsync(uri, { idempotent: true }).catch(() => undefined);
  }
}
