/**
 * 用途ごとに、使えるモデルだけを選択肢に出すための判定。
 *
 * バックエンドのカタログは、モデルごとに `purposes`（出力の種類: "chat" | "image_generation" |
 * "video_generation" | "audio" | "transcription" | "embedding" | "moderation"）を返す。在ればそれを最優先で使い、
 * 無い古い応答では名前の区切られた語で判定する。
 * 画像・音声の「認識」（入力の種類）は `purposes` には入っていないので、会話に使えるモデルのうち、
 * カタログの `media.image` / `media.audio` が true / false ならそれに従い、分からないものは残す。
 */
export type ModelPurpose = "chat" | "vision" | "audio" | "video" | "image_generation" | "site_analysis" | "project_automation" | "clip_ingest";

type PurposeModel = { id: string; purposes?: readonly string[] | null; media?: { image?: boolean; audio?: boolean } | null };

const NON_CHAT_TOKEN = /(^|[-/_.:])(image|images|realtime|audio|transcribe|tts|whisper|embedding|embeddings|moderation|dall-e|sora)(?=$|[-/_.:]|\d)/i;
const IMAGE_GENERATION_TOKEN = /(^|[-/_.:])(image|images|dall-e|imagen)(?=$|[-/_.:]|\d)/i;

/**
 * 暫定: バックエンドの `purposes_for_name`（src/services/model_purpose.py）の語に無いため "chat" 扱いのまま来る、
 * 会話に使えないモデルの名前（nano-banana・lyria・veo・imagen・deep-research と、安全判定用の safety / guard）。
 * バックエンドがこれらを chat 以外に分類したら、この判定は不要になる。
 */
const EXTRA_NON_CHAT_TOKEN = /(^|[-/_.:])(nano-banana|lyria|veo|imagen|deep-research|content-safety|safety|guard)(?=$|[-/_.:]|\d)/i;

export function isChatUsableModel(model: { id: string; purposes?: readonly string[] | null }): boolean {
  if (EXTRA_NON_CHAT_TOKEN.test(model.id)) return false;
  return Array.isArray(model.purposes) ? model.purposes.includes("chat") : !NON_CHAT_TOKEN.test(model.id);
}

export function isModelUsableFor(model: PurposeModel, purpose: ModelPurpose): boolean {
  const purposes = Array.isArray(model.purposes) ? model.purposes : null;
  if (purpose === "image_generation") return purposes ? purposes.includes("image_generation") : IMAGE_GENERATION_TOKEN.test(model.id);
  if (purpose === "audio") {
    if (typeof model.media?.audio === "boolean") return model.media.audio;
    if (purposes) return purposes.some((item) => item === "audio" || item === "transcription" || item === "chat");
    return isChatUsableModel(model);
  }
  if (!isChatUsableModel(model)) return false;
  if ((purpose === "vision" || purpose === "video") && typeof model.media?.image === "boolean") return model.media.image;
  return true;
}

/**
 * The models of one provider usable for `purpose`. When no model of the provider claims image (or
 * audio) input, its `media` flags are a provider-wide default rather than per-model knowledge
 * (the catalog gives every OpenRouter model `{ image: false }`: src/services/llm_model_catalog.py
 * builds them without OpenRouter's input modalities and fills in a provider default), so they are
 * ignored and the other checks decide. A backend `purposes` array still wins.
 */
export function modelsUsableFor<T extends PurposeModel>(models: T[], purpose: ModelPurpose): T[] {
  const mediaKey = purpose === "audio" ? "audio" : purpose === "vision" || purpose === "video" ? "image" : null;
  const mediaKnown = mediaKey ? models.some((model) => model.media?.[mediaKey] === true) : true;
  return models.filter((model) => isModelUsableFor(mediaKnown ? model : { ...model, media: undefined }, purpose));
}

/** Keep the first of each key, preserving order. */
export function uniqueBy<T>(items: T[], keyOf: (item: T) => string): T[] {
  const seen = new Set<string>();
  return items.filter(item => { const key = keyOf(item); if (seen.has(key)) return false; seen.add(key); return true; });
}
