import { File } from "expo-file-system";

/** Expo fetch serializes objects with bytes(); preserve the selected filename. */
export function clipIngestUploadPart(image: { uri: string; name: string; mimeType?: string | null }) {
  const file = new File(image.uri);
  return { name: image.name, type: image.mimeType || file.type || "application/octet-stream", bytes: () => file.bytes() };
}
