import { describe, expect, it } from "vitest";
import { isChatUsableModel, isModelUsableFor, modelsUsableFor, uniqueBy } from "@/lib/model-purpose";

describe("isChatUsableModel", () => {
  it("画像・音声・realtime・文字起こし・埋め込みを外し、会話モデルは残す", () => {
    for (const id of ["gpt-image-1", "gpt-realtime-mini", "gpt-audio-1.5", "gpt-4o-transcribe", "gpt-4o-mini-tts", "text-embedding-3-large", "gpt-4o-audio-preview"]) {
      expect(isChatUsableModel({ id }), id).toBe(false);
    }
    for (const id of ["gpt-6.1-sol", "gpt-5.6-luna", "o3", "codex-mini", "vendor/paid-model", "gpt-4o-search-preview"]) {
      expect(isChatUsableModel({ id }), id).toBe(true);
    }
  });
  it("purposes（出力の種類）を名前より優先し、認識は media で決める", () => {
    expect(isModelUsableFor({ id: "gpt-image-1", purposes: ["chat"] }, "chat")).toBe(true);
    expect(isModelUsableFor({ id: "gpt-6", purposes: ["chat"] }, "vision")).toBe(true);
    expect(isModelUsableFor({ id: "gpt-6", purposes: ["chat"], media: { image: false } }, "vision")).toBe(false);
    expect(isModelUsableFor({ id: "x", purposes: ["image_generation"], media: { image: true } }, "vision")).toBe(false);
    expect(isModelUsableFor({ id: "a", media: { image: true } }, "vision")).toBe(true);
    expect(isModelUsableFor({ id: "a", media: { image: false } }, "vision")).toBe(false);
    expect(isModelUsableFor({ id: "nvidia/nemotron-3.5-super-vl:free" }, "vision")).toBe(true);
    expect(isModelUsableFor({ id: "gpt-image-1" }, "vision")).toBe(false);
    expect(isModelUsableFor({ id: "gpt-image-1" }, "image_generation")).toBe(true);
    expect(isModelUsableFor({ id: "x", purposes: ["image_generation"] }, "image_generation")).toBe(true);
    expect(isModelUsableFor({ id: "gpt-image-1", purposes: ["chat"] }, "image_generation")).toBe(false);
    expect(isModelUsableFor({ id: "x", purposes: ["transcription"] }, "audio")).toBe(true);
    expect(isModelUsableFor({ id: "x", purposes: ["embedding"] }, "audio")).toBe(false);
    expect(isModelUsableFor({ id: "x", purposes: ["chat"] }, "site_analysis")).toBe(true);
    expect(isModelUsableFor({ id: "x", purposes: ["video_generation"] }, "project_automation")).toBe(false);
  });
  it("用途が指定されていれば名前より優先する", () => {
    expect(isChatUsableModel({ id: "gpt-image-1", purposes: ["chat", "image_generation"] })).toBe(true);
    expect(isChatUsableModel({ id: "unknown", purposes: ["video_generation"] })).toBe(false);
    expect(isChatUsableModel({ id: "unknown", purposes: [] })).toBe(false);
  });
  it("uniqueBy は最初の1件を残す", () => {
    expect(uniqueBy([1, 2, 1, 3, 2], String)).toEqual([1, 2, 3]);
  });
});

describe("modelsUsableFor", () => {
  it("ignores a provider-wide image:false default and keeps purposes first", () => {
    const models = [
      { id: "nvidia/nemotron-3.5-super-vl:free", media: { image: false, audio: false } },
      { id: "openai/gpt-image-1", media: { image: false, audio: false } },
      { id: "x/text-only", media: { image: false, audio: false }, purposes: ["chat"] },
    ];
    // 提供元全体の既定（image:false）は無視する。入力の種類が分からない会話モデルは残し、画像生成用のモデルは名前で外す。
    expect(modelsUsableFor(models, "vision").map((model) => model.id)).toEqual(["nvidia/nemotron-3.5-super-vl:free", "x/text-only"]);
  });

  it("follows per-model media flags when the provider marks some models", () => {
    const models = [
      { id: "gpt-6.1-sol", media: { image: true } },
      { id: "gpt-6.1-text", media: { image: false } },
    ];
    expect(modelsUsableFor(models, "vision").map((model) => model.id)).toEqual(["gpt-6.1-sol"]);
  });
});
