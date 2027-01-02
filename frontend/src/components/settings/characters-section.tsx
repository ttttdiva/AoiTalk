"use client";

import { describeSettingsSaveError } from "./settings-connection";
import { CharacterSharedLink } from "@/components/settings/character-shared-link";
import {
  appliedSharedSnapshot,
  CharacterSharedRpFields,
  type SharedProfileSnapshot,
} from "@/components/settings/character-shared-rp-fields";
import { openSettingsTarget } from "@/components/settings/settings-target-navigation";
import { AppSelect } from "@/components/ui/app-select";
import { isChatUsableModel } from "@/lib/model-purpose";
import { SearchableSelect, groupSearchableOptions } from "@/components/ui/searchable-select";
import { useProviderBilling } from "@/hooks/use-provider-billing";
import { useFreeTeamBillingContext } from "@/hooks/use-free-team-billing-context";
import type { BillingContext, ProviderBilling } from "@/lib/model-role-billing";
import { pickerGroups, providerPickerModels, type PickerModel } from "@/lib/model-picker";

import { useEffect, useMemo, useState, useCallback } from "react";
import useSWR from "swr";
import { useRouter } from "next/navigation";
import { SettingsDisclosure } from "./settings-disclosure";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { LongTextEditor } from "@/components/editor/long-text-editor";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import {
  Users,
  Plus,
  Pencil,
  Trash2,
  Loader2,
  Download,
  Upload,
  ExternalLink,
  MessageCircle,
} from "lucide-react";
import { Checkbox } from "@/components/ui/checkbox";
import { useConfirm } from "@/hooks/use-confirm";
import { getLlmModelCatalog } from "@/lib/chat-api";
import { IrodoriVoiceSettings } from "@/components/settings/irodori-voice-settings";
import { GeminiVoiceSettings } from "@/components/settings/gemini-voice-settings";
import { Drama3VoiceSettings } from "@/components/settings/drama3-voice-settings";
import { CharacterAnimationSettings } from "@/components/settings/character-animation-settings";
import type {
  LlmCatalogModelOption,
  LlmCatalogProvider,
} from "@/lib/chat-api";

interface Character {
  shared_character_id?: string | null;
  shared_profile_snapshot?: SharedProfileSnapshot | null;
  shared_link?: { has_update?: boolean | null; managed_by_other_user?: boolean | null } | null;
  id: string;
  name: string;
  slug: string;
  character_type: string;
  system_prompt: string;
  model: string;
  allowed_tools: string[];
  is_enabled: boolean;
  // 音声
  voice_engine: string;
  voice_name: string;
  voice_id: string;
  speaker_id: number | null;
  // TTS parameters are JSON values. Irodori stores caption and reference asset
  // metadata here while the existing engines continue to use numeric values.
  voice_parameters: Record<string, unknown>;
  // 性格
  greeting: string;
  invalid_content_reply: string;
  fallback_reply: string;
  goodbye_reply: string;
  recognition_aliases: string[];
  // ロールプレイ
  description: string;
  personality_summary: string;
  first_message: string;
  alternate_greetings: string[];
  example_messages: string;
  scenario: string;
  // 外見
  appearance_tags: string;
  negative_tags: string;
  image_gen_engine: string;
  comfyui_config: Record<string, unknown>;
  avatar_image_path: string;
  // RP画像自動生成
  auto_image_gen: boolean;
  image_gen_trigger: string;
  image_gen_interval: number;
}

type CharacterModelOption = {
  value: string;
  label: string;
  group: string;
  /** A catalog model: shown under 「提供元 · 区分」 as a bare model name. */
  picker?: PickerModel;
};

function buildCharacterModelOptions(
  providers: LlmCatalogProvider[],
  currentValue: string,
  pickerOptions: { permissions: ProviderBilling | null; context: BillingContext | null },
): CharacterModelOption[] {
  const options: CharacterModelOption[] = [{ value: "", label: "デフォルト", group: "既定" }];
  const seen = new Set([""]);

  const add = (
    provider: LlmCatalogProvider,
    modelId: string | undefined,
    model: LlmCatalogModelOption | undefined,
  ) => {
    const value = modelId?.trim();
    if (!value || seen.has(value)) return;
    seen.add(value);
    options.push({
      value,
      label: `${provider.label || provider.id} / ${model?.label || value}`,
      group: provider.label || provider.id,
      picker: providerPickerModels(provider, [{ id: value, label: model?.label }], pickerOptions)[0],
    });
  };

  for (const provider of providers) {
    if (provider.selection_kind === "routing_profile") continue;
    const configuredModel = provider.configured_model?.trim();
    if (configuredModel) {
      add(
        provider,
        configuredModel,
        provider.models.find((model) => model.id === configuredModel),
      );
    }
    for (const model of provider.models) {
      if (!isChatUsableModel(model)) continue;
      add(provider, model.id, model);
    }
  }

  const current = currentValue.trim();
  if (current && !seen.has(current)) {
    options.push({ value: current, label: current, group: "現在の設定" });
  }

  return options;
}

const TYPE_OPTIONS = [
  { value: "assistant", label: "アシスタント" },
  { value: "roleplay", label: "ロールプレイ" },
];

const TOOL_OPTIONS = [
  { value: "web_search", label: "Web検索" },
  { value: "read_file", label: "ファイル読込" },
  { value: "search_files", label: "ファイル検索" },
  { value: "execute_command", label: "コマンド実行" },
  { value: "list_project_information", label: "案件情報参照" },
  { value: "organize_project_information_from_folder", label: "案件情報Docs更新" },
  { value: "create_task", label: "タスク作成" },
  { value: "media_assistant", label: "メディア" },
  { value: "utility_assistant", label: "ユーティリティ" },
  // Spotify is a shared integration capability.  It is not a delegated
  // Spotify agent, so keep the persisted logical value independent of the
  // retired ``spotify_assistant`` runner.
  { value: "spotify", label: "Spotify" },
];

const LEGACY_SPOTIFY_TOOL = "spotify_assistant";

/**
 * Normalize character tool permissions at the UI boundary.
 *
 * Character runtime remains independent from Execution Team runtime, but old
 * character records may still contain the former Spotify specialist name.
 * Mapping it on read and on write makes the migration safe without exposing
 * the legacy value in the editor or writing it back to the API.
 */
function normalizeAllowedTools(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const normalized = value
    .filter((tool): tool is string => typeof tool === "string")
    .map((tool) => (tool === LEGACY_SPOTIFY_TOOL ? "spotify" : tool));
  return [...new Set(normalized)];
}

function normalizeCharacter(character: Character): Character {
  return {
    ...character,
    allowed_tools: normalizeAllowedTools(character.allowed_tools),
    voice_parameters:
      character.voice_parameters && typeof character.voice_parameters === "object"
        ? character.voice_parameters
        : {},
  };
}

const VOICE_ENGINE_OPTIONS = [
  { value: "", label: "なし" },
  { value: "voicevox", label: "VOICEVOX" },
  { value: "voiceroid", label: "VOICEROID" },
  { value: "cevio", label: "CeVIO AI" },
  { value: "aivoice", label: "A.I.VOICE" },
  { value: "aivisspeech", label: "AivisSpeech" },
  { value: "nijivoice", label: "NijiVoice" },
  { value: "miotts", label: "MioTTS" },
  { value: "irodori_tts", label: "Irodori-TTS" },
  { value: "gemini_tts", label: "Gemini TTS" },
  { value: "drama3_tts", label: "Drama3-Japanese" },
];

const DEFAULT_VOICE_PARAMETER_FIELDS = [
  "volume",
  "pitch",
  "speed",
  "intonation",
] as const;

const MIOTTS_VOICE_PARAMETER_FIELDS = [
  "temperature",
  "top_p",
  "max_tokens",
  "repetition_penalty",
  "presence_penalty",
  "frequency_penalty",
  "best_of_n_n",
] as const;

const getVoiceParameterFields = (engine: string) =>
  engine === "miotts"
    ? MIOTTS_VOICE_PARAMETER_FIELDS
    : DEFAULT_VOICE_PARAMETER_FIELDS;

const IMAGE_GEN_OPTIONS = [
  { value: "", label: "なし" },
  { value: "comfyui", label: "ComfyUI" },
];

async function pyFetch<T = unknown>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const headers = new Headers(init?.headers);
  // The browser must set the multipart boundary for FormData. Explicitly
  // adding application/json here breaks voice asset uploads.
  if (
    init?.body !== undefined &&
    !(init.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(`/api/python-proxy${path}`, {
    ...init,
    credentials: "include",
    headers,
  });
  if (!res.ok) throw new Error(`API Error: ${res.status}`);
  return res.json();
}

const EMPTY_CHAR: Character = {
  id: "",
  name: "",
  slug: "",
  character_type: "assistant",
  system_prompt: "",
  model: "",
  allowed_tools: [],
  is_enabled: true,
  description: "",
  personality_summary: "",
  first_message: "",
  alternate_greetings: [],
  example_messages: "",
  scenario: "",
  voice_engine: "",
  voice_name: "",
  voice_id: "",
  speaker_id: null,
  voice_parameters: {},
  greeting: "",
  invalid_content_reply: "",
  fallback_reply: "",
  goodbye_reply: "",
  recognition_aliases: [],
  appearance_tags: "",
  negative_tags: "",
  image_gen_engine: "",
  comfyui_config: {},
  avatar_image_path: "",
  auto_image_gen: false,
  image_gen_trigger: "scene_change",
  image_gen_interval: 5,
};

const EMPTY_MODEL_PROVIDERS: LlmCatalogProvider[] = [];

export function CharactersSection() {
  const confirm = useConfirm();
  const router = useRouter();
  // キャラクター一覧（サーバー状態）は SWR で管理。取得タイミングは従来どおり
  // 呼び出し側（トグル/更新/保存・削除・トグル・インポート後）で駆動するため
  // 自動 revalidation は無効化する。
  const { data: characters = [], mutate: mutateCharacters } = useSWR<Character[]>(
    "settings/characters",
    async () => {
      try {
        const payload = await pyFetch<{
          success: boolean;
          characters: Character[];
        }>("/characters/manage");
        return (payload.characters || []).map(normalizeCharacter);
      } catch {
        return [];
      }
    },
    {
      revalidateOnMount: false,
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      revalidateIfStale: false,
      keepPreviousData: true,
      dedupingInterval: 0,
    },
  );
  const [expanded, setExpanded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [editChar, setEditChar] = useState<Character | null>(null);
  const [isNew, setIsNew] = useState(false);
  const [editorTab, setEditorTab] = useState("basic");
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [toggling, setToggling] = useState<string | null>(null);

  const [importing, setImporting] = useState(false);
  const [importDialogOpen, setImportDialogOpen] = useState(false);
  // フォーム状態
  const [form, setForm] = useState<Character>({ ...EMPTY_CHAR });
  const [aliasInput, setAliasInput] = useState("");
  const [greetingInput, setGreetingInput] = useState("");
  // モデルカタログ（サーバー状態）も SWR で管理。従来どおりマウント時に取得する。
  const { data: modelProviders = EMPTY_MODEL_PROVIDERS, mutate: mutateModelProviders } =
    useSWR<LlmCatalogProvider[]>(
      "settings/character-model-catalog",
      async () => {
        try {
          return (await getLlmModelCatalog()).providers;
        } catch {
          return EMPTY_MODEL_PROVIDERS;
        }
      },
      {
        revalidateOnMount: false,
        revalidateOnFocus: false,
        revalidateOnReconnect: false,
        revalidateIfStale: false,
        keepPreviousData: true,
        dedupingInterval: 0,
      },
    );

  const enabledCount = characters.filter((c) => c.is_enabled).length;
  // リンクの有無と適用版は、編集中のformではなく最新の一覧から読む。
  // 編集画面でリンク・解除・版適用をした直後も、RP設定タブが実際の状態に追従する。
  const sharedCharacter = isNew ? null : characters.find((c) => c.id === form.id) ?? form;
  const sharedSnapshot = appliedSharedSnapshot(sharedCharacter);
  const sharedManagedByOther = sharedCharacter?.shared_link?.managed_by_other_user === true;
  const { permissions: providerPermissions } = useProviderBilling();
  const billingContext = useFreeTeamBillingContext();
  const modelOptions = useMemo(
    () => buildCharacterModelOptions(modelProviders, form.model, { permissions: providerPermissions, context: billingContext }),
    [billingContext, form.model, modelProviders, providerPermissions],
  );

  useEffect(() => {
    void mutateModelProviders();
  }, [mutateModelProviders]);

  const fetchCharacters = useCallback(async () => {
    setLoading(true);
    try {
      await mutateCharacters();
    } finally {
      setLoading(false);
    }
  }, [mutateCharacters]);

  const handleOpenChange = useCallback(
    (next: boolean) => {
      if (next && characters.length === 0) void fetchCharacters();
      setExpanded(next);
    },
    [characters.length, fetchCharacters],
  );

  const openEditor = useCallback((char: Character | null) => {
    if (char) {
      setIsNew(false);
      setForm(normalizeCharacter(char));
    } else {
      setIsNew(true);
      setForm({ ...EMPTY_CHAR });
    }
    setAliasInput("");
    setGreetingInput("");
    setEditorTab("basic");
    setEditChar(char || ({ id: "" } as Character));
  }, []);

  const updateForm = useCallback(
    <K extends keyof Character>(key: K, value: Character[K]) => {
      setForm((prev) => ({ ...prev, [key]: value }));
    },
    [],
  );

  const handleSave = useCallback(async () => {
    if (!form.name.trim() || !form.slug.trim()) return;
    setSaving(true);
    try {
      const body = {
        ...form,
        // リンク中の説明・性格・会話例は適用中の共有版が正本。編集画面を開いた後に
        // 版を適用した場合でも、古いformの値を送らず最新の適用版を送る。
        ...(sharedSnapshot?.profile
          ? {
              description: sharedSnapshot.profile.description ?? "",
              personality_summary: sharedSnapshot.profile.personality_summary ?? "",
              example_messages: sharedSnapshot.profile.example_messages ?? "",
            }
          : {}),
        // Persist the shared Spotify capability name, not the retired
        // spotify_assistant specialist value.
        allowed_tools: normalizeAllowedTools(form.allowed_tools),
      };
      if (isNew) {
        await pyFetch("/characters/manage", {
          method: "POST",
          body: JSON.stringify(body),
        });
      } else {
        await pyFetch(
          `/characters/manage/${encodeURIComponent(editChar?.id || "")}`,
          {
            method: "PUT",
            body: JSON.stringify(body),
          },
        );
      }
      setEditChar(null);
      await fetchCharacters();
    } catch (err) {
      alert(describeSettingsSaveError(err, "保存に失敗しました"));
    } finally {
      setSaving(false);
    }
  }, [form, isNew, editChar, fetchCharacters, sharedSnapshot]);

  const handleDelete = useCallback(
    async (char: Character) => {
      if (
        !(await confirm({
          description: `キャラクター「${char.name}」を削除しますか？`,
          destructive: true,
        }))
      )
        return;
      setDeleting(char.id);
      try {
        await pyFetch(`/characters/manage/${encodeURIComponent(char.id)}`, {
          method: "DELETE",
        });
        await fetchCharacters();
      } catch {
        /* ignore */
      } finally {
        setDeleting(null);
      }
    },
    [fetchCharacters, confirm],
  );

  const handleToggleEnabled = useCallback(
    async (char: Character) => {
      setToggling(char.id);
      try {
        await pyFetch(
          `/characters/manage/${encodeURIComponent(char.id)}/toggle`,
          {
            method: "POST",
          },
        );
        await fetchCharacters();
      } catch {
        /* ignore */
      } finally {
        setToggling(null);
      }
    },
    [fetchCharacters],
  );

  const handleStartRoleplay = useCallback(
    async (char: Character) => {
      try {
        const res = await fetch("/api/conversations", {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ character_name: char.slug }),
        });
        if (!res.ok) throw new Error(`API Error: ${res.status}`);
        const data = (await res.json()) as { session?: { id?: string } };
        if (data.session?.id) {
          router.push(`/chat?s=${data.session.id}`);
        }
      } catch (err) {
        alert(describeSettingsSaveError(err, "ロールプレイ開始に失敗しました"));
      }
    },
    [router],
  );

  const toggleTool = useCallback((tool: string) => {
    setForm((prev) => ({
      ...prev,
      allowed_tools: normalizeAllowedTools(prev.allowed_tools).includes(tool)
        ? normalizeAllowedTools(prev.allowed_tools).filter((t) => t !== tool)
        : [...normalizeAllowedTools(prev.allowed_tools), tool],
    }));
  }, []);

  const addAlias = useCallback(() => {
    const alias = aliasInput.trim();
    if (!alias) return;
    setForm((prev) => ({
      ...prev,
      recognition_aliases: [...prev.recognition_aliases, alias],
    }));
    setAliasInput("");
  }, [aliasInput]);

  const removeAlias = useCallback((index: number) => {
    setForm((prev) => ({
      ...prev,
      recognition_aliases: prev.recognition_aliases.filter(
        (_, i) => i !== index,
      ),
    }));
  }, []);

  const addGreeting = useCallback(() => {
    const text = greetingInput.trim();
    if (!text) return;
    setForm((prev) => ({
      ...prev,
      alternate_greetings: [...prev.alternate_greetings, text],
    }));
    setGreetingInput("");
  }, [greetingInput]);

  const removeGreeting = useCallback((index: number) => {
    setForm((prev) => ({
      ...prev,
      alternate_greetings: prev.alternate_greetings.filter(
        (_, i) => i !== index,
      ),
    }));
  }, []);

  // ─── エクスポート ───
  const handleExportJson = useCallback(async (char: Character) => {
    try {
      const res = await fetch(
        `/api/python-proxy/characters/manage/${encodeURIComponent(char.id)}/export`,
        { credentials: "include" },
      );
      if (!res.ok) throw new Error("Export failed");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${char.slug}.json`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      alert(describeSettingsSaveError(err, "エクスポートに失敗しました"));
    }
  }, []);

  const handleExportPng = useCallback(async (char: Character) => {
    try {
      const res = await fetch(
        `/api/python-proxy/characters/manage/${encodeURIComponent(char.id)}/export-png`,
        { credentials: "include" },
      );
      if (!res.ok) throw new Error("Export PNG failed");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${char.slug}.png`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      alert(
        describeSettingsSaveError(err, "PNGエクスポートに失敗しました"),
      );
    }
  }, []);

  // ─── インポート ───
  const handleImport = useCallback(
    async (file: File) => {
      setImporting(true);
      try {
        const formData = new FormData();
        formData.append("file", file);
        const res = await fetch("/api/python-proxy/characters/manage/import", {
          method: "POST",
          credentials: "include",
          body: formData,
        });
        if (!res.ok) throw new Error("Import failed");
        await fetchCharacters();
        setImportDialogOpen(false);
      } catch (err) {
        alert(describeSettingsSaveError(err, "インポートに失敗しました"));
      } finally {
        setImporting(false);
      }
    },
    [fetchCharacters],
  );

  const selectClass =
    "h-8 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 dark:bg-input/30";

  return (
    <>
      <SettingsDisclosure
        title="キャラクター"
        icon={<Users className="size-4" />}
        id="characters"
        targetId="characters"
        help="会話Characterの外見・音声・応答設定を管理します。発信活動のPersonaはOperationsで管理します。"
        summary={
          characters.length > 0 ? (
            <Badge variant="secondary" className="text-[10px]">
              {enabledCount}/{characters.length}件 有効
            </Badge>
          ) : undefined
        }
        open={expanded}
        onOpenChange={handleOpenChange}
        contentClassName="space-y-3"
      >
            <div className="flex items-center justify-between">
              <div className="flex gap-1.5">
                <Button variant="outline" size="sm" onClick={fetchCharacters}>
                  更新
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={importing}
                  onClick={() => setImportDialogOpen(true)}
                >
                  {importing ? (
                    <Loader2 className="size-3 animate-spin mr-1" />
                  ) : (
                    <Upload className="size-3 mr-1" />
                  )}
                  インポート
                </Button>
              </div>
              <Button size="sm" onClick={() => openEditor(null)}>
                <Plus className="size-3 mr-1" />
                新規作成
              </Button>
            </div>
            {loading ? (
              <div className="flex items-center gap-2 text-sm text-muted-foreground">
                <Loader2 className="size-3 animate-spin" />
                取得中...
              </div>
            ) : characters.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                キャラクターが登録されていません
              </p>
            ) : (
              <div className="max-h-80 space-y-2 overflow-auto">
                {characters.map((char) => (
                  <div
                    key={char.id}
                    className="flex items-start justify-between rounded-md border p-2.5"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <span className="text-sm font-medium">{char.name}</span>
                        <Badge variant="outline" className="text-[10px]">
                          {TYPE_OPTIONS.find(
                            (o) => o.value === char.character_type,
                          )?.label || char.character_type}
                        </Badge>
                        {char.shared_character_id && <Badge variant="secondary">{char.shared_profile_snapshot?.profile?.kind === "u1" ? "独自版_U1" : "一般版"}{char.shared_link?.has_update && "・更新あり"}</Badge>}
                        {char.voice_engine && (
                          <Badge variant="outline" className="text-[10px]">
                            {VOICE_ENGINE_OPTIONS.find(
                              (o) => o.value === char.voice_engine,
                            )?.label || char.voice_engine}
                          </Badge>
                        )}
                        <Badge
                          variant={char.is_enabled ? "default" : "secondary"}
                          className="text-[10px]"
                        >
                          {char.is_enabled ? "有効" : "無効"}
                        </Badge>
                      </div>
                      <div className="text-xs text-muted-foreground mt-0.5">
                        {char.slug}
                        {char.model && ` / ${char.model}`}
                      </div>
                    </div>
                    <div className="flex gap-1 shrink-0">
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => handleStartRoleplay(char)}
                        disabled={!char.is_enabled}
                        title="ロールプレイ開始"
                      >
                        <MessageCircle className="size-3" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => handleToggleEnabled(char)}
                        disabled={toggling === char.id}
                        title={char.is_enabled ? "無効にする" : "有効にする"}
                      >
                        {toggling === char.id ? (
                          <Loader2 className="size-3 animate-spin" />
                        ) : (
                          <span
                            className={`size-3 rounded-full border-2 ${
                              char.is_enabled
                                ? "bg-green-500 border-green-500"
                                : "border-muted-foreground"
                            }`}
                          />
                        )}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => handleExportJson(char)}
                        title="JSONエクスポート"
                      >
                        <Download className="size-3" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => handleExportPng(char)}
                        title="PNGエクスポート"
                      >
                        <Download className="size-3 text-blue-500" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        aria-label={`${char.name}を編集`}
                        onClick={() => openEditor(char)}
                      >
                        <Pencil className="size-3" />
                      </Button>
                      <Button
                        variant="ghost"
                        aria-label={`${char.name}を削除`}
                        size="sm"
                        onClick={() => handleDelete(char)}
                        disabled={deleting === char.id}
                      >
                        {deleting === char.id ? (
                          <Loader2 className="size-3 animate-spin" />
                        ) : (
                          <Trash2 className="size-3" />
                        )}
                      </Button>
                    </div>
                  </div>
                ))}
              </div>
            )}
      </SettingsDisclosure>

      {/* インポートダイアログ */}
      <Dialog open={importDialogOpen} onOpenChange={setImportDialogOpen}>
        <DialogContent size="md">
          <DialogHeader>
            <DialogTitle>キャラクターをインポート</DialogTitle>
          </DialogHeader>
          <div className="space-y-4">
            <div className="space-y-2">
              <Label className="text-xs text-muted-foreground">
                ローカルファイルから
              </Label>
              <Button
                variant="outline"
                className="w-full justify-start"
                disabled={importing}
                onClick={() => {
                  const input = document.createElement("input");
                  input.type = "file";
                  input.accept = ".json,.png";
                  input.onchange = (e) => {
                    const file = (e.target as HTMLInputElement).files?.[0];
                    if (file) handleImport(file);
                  };
                  input.click();
                }}
              >
                {importing ? (
                  <Loader2 className="size-4 animate-spin mr-2" />
                ) : (
                  <Upload className="size-4 mr-2" />
                )}
                ファイルを選択 (.json / .png)
              </Button>
              <p className="text-[11px] text-muted-foreground">
                対応形式: Character Card V2
              </p>
            </div>

            <div className="space-y-2">
              <Label className="text-xs text-muted-foreground">
                キャラクターを探す
              </Label>
              <div className="flex flex-col gap-1.5">
                <a
                  href="https://chub.ai/characters"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="flex items-center justify-between rounded-md border px-3 py-2 text-sm hover:bg-accent transition-colors"
                >
                  <span className="flex flex-col">
                    <span className="font-medium">Chub.ai</span>
                    <span className="text-[11px] text-muted-foreground">
                      CC V2カード配布の最大手
                    </span>
                  </span>
                  <ExternalLink className="size-3.5 text-muted-foreground" />
                </a>
                <a
                  href="https://character-tavern.com/"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="flex items-center justify-between rounded-md border px-3 py-2 text-sm hover:bg-accent transition-colors"
                >
                  <span className="flex flex-col">
                    <span className="font-medium">Character Tavern</span>
                    <span className="text-[11px] text-muted-foreground">
                      SillyTavern系キャラクター共有
                    </span>
                  </span>
                  <ExternalLink className="size-3.5 text-muted-foreground" />
                </a>
              </div>
              <p className="text-[11px] text-muted-foreground">
                外部サイトでDLしたファイルを上から読み込んでください
              </p>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* 編集ダイアログ */}
      <Dialog open={!!editChar} onOpenChange={(v) => !v && setEditChar(null)}>
        <DialogContent
          size="2xl"
          className={`max-h-[85vh] overflow-y-auto ${editorTab === "appearance" ? "sm:max-w-[min(90rem,calc(100vw-2rem))]" : ""}`}
        >
          <DialogHeader>
            <DialogTitle>
              {isNew ? "キャラクター作成" : `キャラクター編集: ${form.name}`}
            </DialogTitle>
          </DialogHeader>
          <Tabs value={editorTab} onValueChange={(value) => setEditorTab(String(value))} className="min-w-0">
            <TabsList className="max-w-full flex-wrap group-data-horizontal/tabs:h-auto">
              <TabsTrigger value="basic">基本情報</TabsTrigger>
              <TabsTrigger value="roleplay">RP設定</TabsTrigger>
              <TabsTrigger value="voice">音声</TabsTrigger>
              <TabsTrigger value="appearance">外見</TabsTrigger>
              <TabsTrigger value="personality">性格</TabsTrigger>
            </TabsList>

            {/* ── 基本情報 ── */}
            <TabsContent value="basic" className="space-y-3 mt-3">
              {sharedSnapshot && <p>説明・性格・口調・会話例は共有キャラクターの適用版が会話で使われます。内容はRP設定タブで確認できます。</p>}
              {!isNew && <CharacterSharedLink key={form.id} characterId={form.id} characterName={form.name} initial={form} linked={!!form.shared_character_id} onChange={() => { void fetchCharacters(); }} />}
              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1">
                  <Label className="text-xs">表示名</Label>
                  <Input
                    value={form.name}
                    onChange={(e) => updateForm("name", e.target.value)}
                    placeholder="琴葉葵"
                  />
                </div>
                <div className="space-y-1">
                  <Label className="text-xs">slug（ID）</Label>
                  <Input
                    value={form.slug}
                    onChange={(e) => updateForm("slug", e.target.value)}
                    disabled={!isNew}
                    placeholder="kotonoha_aoi"
                  />
                </div>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1">
                  <Label className="text-xs">タイプ</Label>
                  <AppSelect
                    value={form.character_type}
                    onChange={(e) =>
                      updateForm("character_type", e.target.value)
                    }
                    className={selectClass}
                  >
                    {TYPE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </AppSelect>
                </div>
                <div className="space-y-1">
                  <Label className="text-xs">モデル</Label>
                  <SearchableSelect
                    aria-label="キャラクターのモデル"
                    value={form.model}
                    onValueChange={(value) => updateForm("model", value)}
                    className="w-full"
                    groups={[...groupSearchableOptions(modelOptions.filter((opt) => !opt.picker && opt.group === "既定"), (opt) => opt.group, (opt) => ({ value: opt.value, label: opt.label })), ...pickerGroups(modelOptions.flatMap((opt) => (opt.picker ? [opt.picker] : []))), ...groupSearchableOptions(modelOptions.filter((opt) => !opt.picker && opt.group !== "既定"), (opt) => opt.group, (opt) => ({ value: opt.value, label: opt.label }))]}
                  />
                </div>
              </div>
              <div className="space-y-1">
                <Label className="text-xs">システムプロンプト</Label>
                <LongTextEditor
                  value={form.system_prompt}
                  onChange={(value) => updateForm("system_prompt", value)}
                  minHeight={180}
                  maxHeight={420}
                  placeholder="キャラクターの性格、口調、役割などを記述..."
                  fontFamily="monospace"
                  fontSize={12}
                />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">使用可能ツール</Label>
                <div className="flex flex-wrap gap-1.5">
                  {TOOL_OPTIONS.map((tool) => (
                    <button
                      key={tool.value}
                      type="button"
                      onClick={() => toggleTool(tool.value)}
                      className={`rounded-md border px-2 py-0.5 text-xs transition-colors ${
                        form.allowed_tools.includes(tool.value)
                          ? "border-primary bg-primary text-primary-foreground"
                          : "border-input bg-transparent hover:bg-muted"
                      }`}
                    >
                      {tool.label}
                    </button>
                  ))}
                </div>
              </div>
            </TabsContent>

            {/* ── RP設定 ── */}
            <TabsContent value="roleplay" className="space-y-3 mt-3">
              {sharedSnapshot ? (
                <CharacterSharedRpFields
                  snapshot={sharedSnapshot}
                  managedByOtherUser={sharedManagedByOther}
                  onOpenSharedCharacters={() => {
                    setEditChar(null);
                    openSettingsTarget("shared-characters");
                  }}
                />
              ) : (
                <>
                  <div className="space-y-1">
                    <Label className="text-xs">キャラクター設定</Label>
                    <LongTextEditor
                      value={form.description}
                      onChange={(value) => updateForm("description", value)}
                      minHeight={140}
                      maxHeight={320}
                      placeholder="キャラクターの性格、外見、バックストーリーなど..."
                      fontFamily="monospace"
                      fontSize={12}
                    />
                  </div>
                  <div className="space-y-1">
                    <Label className="text-xs">性格要約</Label>
                    <LongTextEditor
                      value={form.personality_summary}
                      onChange={(value) => updateForm("personality_summary", value)}
                      minHeight={96}
                      maxHeight={220}
                      placeholder="明るく元気、ツンデレ、冷静沈着..."
                      fontSize={12}
                    />
                  </div>
                </>
              )}
              <div className="space-y-1">
                <Label className="text-xs">シナリオ</Label>
                <LongTextEditor
                  value={form.scenario}
                  onChange={(value) => updateForm("scenario", value)}
                  minHeight={96}
                  maxHeight={220}
                  placeholder="舞台設定や状況の説明..."
                  fontSize={12}
                />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">初回メッセージ</Label>
                <LongTextEditor
                  value={form.first_message}
                  onChange={(value) => updateForm("first_message", value)}
                  minHeight={96}
                  maxHeight={220}
                  placeholder="チャット開始時にキャラクターが最初に送るメッセージ..."
                  fontSize={12}
                />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">代替グリーティング</Label>
                <div className="space-y-1.5 mb-1.5">
                  {form.alternate_greetings.map((g, i) => (
                    <div key={i} className="flex items-start gap-1.5">
                      <div className="flex-1 rounded-md border p-2 text-xs whitespace-pre-wrap">
                        {g}
                      </div>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => removeGreeting(i)}
                        className="shrink-0 mt-0.5"
                      >
                        <Trash2 className="size-3" />
                      </Button>
                    </div>
                  ))}
                </div>
                <div className="flex gap-1.5">
                  <LongTextEditor
                    value={greetingInput}
                    onChange={setGreetingInput}
                    placeholder="代替グリーティングを追加..."
                    minHeight={68}
                    maxHeight={160}
                    className="flex-1"
                    fontSize={12}
                  />
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={addGreeting}
                    className="shrink-0 self-end"
                  >
                    追加
                  </Button>
                </div>
              </div>
              {!sharedSnapshot && (
                <div className="space-y-1">
                  <Label className="text-xs">会話例</Label>
                  <LongTextEditor
                    value={form.example_messages}
                    onChange={(value) => updateForm("example_messages", value)}
                    minHeight={220}
                    maxHeight={440}
                    placeholder={
                      "{{char}}: こんにちは！今日はいい天気ですね。\n{{user}}: そうだね、散歩でも行こうか。\n{{char}}: いいですね！*嬉しそうに微笑む*"
                    }
                    fontFamily="monospace"
                    fontSize={12}
                  />
                </div>
              )}

              {/* RP画像自動生成設定 */}
              <div className="space-y-2 rounded-md border p-2.5">
                <Label className="text-xs font-medium">画像自動生成</Label>
                <div className="flex items-center gap-2">
                  <Checkbox
                    checked={form.auto_image_gen}
                    onCheckedChange={(checked) => {
                      const enabled = !!checked;
                      updateForm("auto_image_gen", enabled);
                      if (enabled && !form.image_gen_engine) {
                        updateForm("image_gen_engine", "comfyui");
                      }
                    }}
                  />
                  <Label className="text-xs cursor-pointer">
                    RP中に画像を自動生成する
                  </Label>
                </div>
                {form.auto_image_gen && (
                  <div className="space-y-2 mt-1.5">
                    <div className="space-y-1">
                      <Label className="text-[10px] text-muted-foreground">
                        トリガー
                      </Label>
                      <AppSelect
                        value={form.image_gen_trigger}
                        onChange={(e) =>
                          updateForm("image_gen_trigger", e.target.value)
                        }
                        className={selectClass}
                      >
                        <option value="scene_change">シーン変更時</option>
                        <option value="every_n">N回ごと</option>
                        <option value="emotion_change">感情変化時</option>
                      </AppSelect>
                    </div>
                    {form.image_gen_trigger === "every_n" && (
                      <div className="space-y-1">
                        <Label className="text-[10px] text-muted-foreground">
                          間隔（メッセージ数）
                        </Label>
                        <Input
                          type="number"
                          min={1}
                          max={100}
                          value={form.image_gen_interval}
                          onChange={(e) =>
                            updateForm(
                              "image_gen_interval",
                              Number(e.target.value) || 5,
                            )
                          }
                          placeholder="5"
                        />
                      </div>
                    )}
                  </div>
                )}
              </div>
            </TabsContent>

            {/* ── 音声 ── */}
            <TabsContent value="voice" className="space-y-3 mt-3">
              <div className={`grid gap-3 ${form.voice_engine === "drama3_tts" ? "grid-cols-1" : "grid-cols-2"}`}>
                <div className="space-y-1">
                  <Label className="text-xs">音声エンジン</Label>
                  <AppSelect
                    value={form.voice_engine}
                    onChange={(e) => updateForm("voice_engine", e.target.value)}
                    className={selectClass}
                  >
                    {VOICE_ENGINE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </AppSelect>
                </div>
                {form.voice_engine !== "drama3_tts" && <div className="space-y-1">
                  <Label className="text-xs">ボイス名</Label>
                  <Input
                    value={form.voice_name}
                    onChange={(e) => updateForm("voice_name", e.target.value)}
                    placeholder="Kotonoha Aoi"
                  />
                </div>}
              </div>
              {form.voice_engine !== "gemini_tts" && form.voice_engine !== "drama3_tts" && (
                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-1">
                    <Label className="text-xs">
                      {form.voice_engine === "miotts" ? "プリセットID" : "ボイスID"}
                    </Label>
                    <Input
                      value={form.voice_id}
                      onChange={(e) => updateForm("voice_id", e.target.value)}
                      placeholder={
                        form.voice_engine === "miotts" ? "jp_female" : "aoi_emo_44"
                      }
                    />
                  </div>
                  <div className="space-y-1">
                    <Label className="text-xs">スピーカーID</Label>
                    <Input
                      type="number"
                      value={form.speaker_id ?? ""}
                      onChange={(e) =>
                        updateForm(
                          "speaker_id",
                          e.target.value ? Number(e.target.value) : null,
                        )
                      }
                      placeholder="3"
                    />
                  </div>
                </div>
              )}
              {form.voice_engine === "gemini_tts" ? (
                <GeminiVoiceSettings
                  voiceId={form.voice_id}
                  voiceParameters={form.voice_parameters}
                  onVoiceIdChange={(value) => updateForm("voice_id", value)}
                  onParametersChange={(value) =>
                    updateForm("voice_parameters", value)
                  }
                />
              ) : form.voice_engine === "irodori_tts" ? (
                <IrodoriVoiceSettings
                  characterId={isNew ? "" : form.id}
                  voiceParameters={form.voice_parameters}
                  onChange={(value) => updateForm("voice_parameters", value)}
                />
              ) : form.voice_engine === "drama3_tts" ? (
                <Drama3VoiceSettings
                  key={isNew ? "new-character" : form.id}
                  characterId={isNew ? "" : form.id}
                  voiceParameters={form.voice_parameters}
                  onChange={(value) => updateForm("voice_parameters", value)}
                />
              ) : (
                <div className="space-y-1">
                  <Label className="text-xs">音声パラメータ</Label>
                  <div className="grid grid-cols-2 gap-3">
                    {getVoiceParameterFields(form.voice_engine).map(
                      (param) => (
                        <div key={param} className="space-y-1">
                          <Label className="text-[10px] text-muted-foreground">
                            {param}
                          </Label>
                          <Input
                            type="number"
                            step={
                              param === "max_tokens" || param === "best_of_n_n"
                                ? "1"
                                : "0.1"
                            }
                            value={
                              typeof form.voice_parameters[param] === "number" ||
                              typeof form.voice_parameters[param] === "string"
                                ? String(form.voice_parameters[param])
                                : ""
                            }
                            onChange={(e) => {
                              const newParams = { ...form.voice_parameters };
                              if (e.target.value) {
                                newParams[param] = Number(e.target.value);
                              } else {
                                delete newParams[param];
                              }
                              updateForm("voice_parameters", newParams);
                            }}
                            placeholder="1.0"
                          />
                        </div>
                      ),
                    )}
                  </div>
                </div>
              )}
            </TabsContent>

            {/* ── 外見 ── */}
            <TabsContent value="appearance" className="space-y-3 mt-3">
              <CharacterAnimationSettings characterId={isNew ? "" : form.id} characterName={form.slug} />
              <div className="space-y-1">
                <Label className="text-xs">画像生成エンジン</Label>
                <AppSelect
                  value={form.image_gen_engine}
                  onChange={(e) =>
                    updateForm("image_gen_engine", e.target.value)
                  }
                  className={selectClass}
                >
                  {IMAGE_GEN_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </AppSelect>
              </div>
              <div className="space-y-1">
                <Label className="text-xs">外見タグ（Danbooruタグ形式）</Label>
                <LongTextEditor
                  value={form.appearance_tags}
                  onChange={(value) => updateForm("appearance_tags", value)}
                  minHeight={88}
                  maxHeight={180}
                  placeholder="1girl, blue_hair, short_hair, blue_eyes, school_uniform"
                  fontFamily="monospace"
                  fontSize={12}
                />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">ネガティブタグ</Label>
                <LongTextEditor
                  value={form.negative_tags}
                  onChange={(value) => updateForm("negative_tags", value)}
                  minHeight={68}
                  maxHeight={160}
                  placeholder="low quality, blurry, worst quality"
                  fontFamily="monospace"
                  fontSize={12}
                />
              </div>
              {form.image_gen_engine === "comfyui" && (
                <div className="space-y-2 rounded-md border p-2.5">
                  <Label className="text-xs font-medium">ComfyUI設定</Label>
                  <div className="grid grid-cols-2 gap-2">
                    <div className="space-y-1">
                      <Label className="text-[10px] text-muted-foreground">
                        チェックポイント
                      </Label>
                      <Input
                        value={(form.comfyui_config.checkpoint as string) || ""}
                        onChange={(e) =>
                          updateForm("comfyui_config", {
                            ...form.comfyui_config,
                            checkpoint: e.target.value,
                          })
                        }
                        placeholder="waiNSFWIllustrious_v150.safetensors"
                        className="text-xs"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label className="text-[10px] text-muted-foreground">
                        LoRA
                      </Label>
                      <Input
                        value={(form.comfyui_config.lora as string) || ""}
                        onChange={(e) =>
                          updateForm("comfyui_config", {
                            ...form.comfyui_config,
                            lora: e.target.value,
                          })
                        }
                        placeholder="ChuugokuUsagi.safetensors"
                        className="text-xs"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label className="text-[10px] text-muted-foreground">
                        幅
                      </Label>
                      <Input
                        type="number"
                        value={(form.comfyui_config.width as number) || ""}
                        onChange={(e) =>
                          updateForm("comfyui_config", {
                            ...form.comfyui_config,
                            width: Number(e.target.value) || undefined,
                          })
                        }
                        placeholder="1280"
                        className="text-xs"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label className="text-[10px] text-muted-foreground">
                        高さ
                      </Label>
                      <Input
                        type="number"
                        value={(form.comfyui_config.height as number) || ""}
                        onChange={(e) =>
                          updateForm("comfyui_config", {
                            ...form.comfyui_config,
                            height: Number(e.target.value) || undefined,
                          })
                        }
                        placeholder="1536"
                        className="text-xs"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label className="text-[10px] text-muted-foreground">
                        ステップ数
                      </Label>
                      <Input
                        type="number"
                        value={(form.comfyui_config.steps as number) || ""}
                        onChange={(e) =>
                          updateForm("comfyui_config", {
                            ...form.comfyui_config,
                            steps: Number(e.target.value) || undefined,
                          })
                        }
                        placeholder="25"
                        className="text-xs"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label className="text-[10px] text-muted-foreground">
                        CFG
                      </Label>
                      <Input
                        type="number"
                        step="0.5"
                        value={(form.comfyui_config.cfg as number) || ""}
                        onChange={(e) =>
                          updateForm("comfyui_config", {
                            ...form.comfyui_config,
                            cfg: Number(e.target.value) || undefined,
                          })
                        }
                        placeholder="8.0"
                        className="text-xs"
                      />
                    </div>
                  </div>
                </div>
              )}
            </TabsContent>

            {/* ── 性格 ── */}
            <TabsContent value="personality" className="space-y-3 mt-3">
              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1">
                  <Label className="text-xs">挨拶</Label>
                  <Input
                    value={form.greeting}
                    onChange={(e) => updateForm("greeting", e.target.value)}
                    placeholder="どうしたの？"
                  />
                </div>
                <div className="space-y-1">
                  <Label className="text-xs">お別れ</Label>
                  <Input
                    value={form.goodbye_reply}
                    onChange={(e) =>
                      updateForm("goodbye_reply", e.target.value)
                    }
                    placeholder="バイバイ！"
                  />
                </div>
              </div>
              <div className="space-y-1">
                <Label className="text-xs">不適切コンテンツ時の返答</Label>
                <Input
                  value={form.invalid_content_reply}
                  onChange={(e) =>
                    updateForm("invalid_content_reply", e.target.value)
                  }
                  placeholder="そういうことを言うと..."
                />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">エラー時の返答</Label>
                <Input
                  value={form.fallback_reply}
                  onChange={(e) => updateForm("fallback_reply", e.target.value)}
                  placeholder="エラーが起きちゃったみたい！"
                />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">認識エイリアス</Label>
                <div className="flex gap-1.5 flex-wrap mb-1.5">
                  {form.recognition_aliases.map((alias, i) => (
                    <Badge
                      key={i}
                      variant="secondary"
                      className="text-[10px] cursor-pointer hover:bg-destructive/20"
                      onClick={() => removeAlias(i)}
                    >
                      {alias} ×
                    </Badge>
                  ))}
                </div>
                <div className="flex gap-1.5">
                  <Input
                    value={aliasInput}
                    onChange={(e) => setAliasInput(e.target.value)}
                    placeholder="エイリアスを追加..."
                    onKeyDown={(e) =>
                      e.key === "Enter" && (e.preventDefault(), addAlias())
                    }
                    className="flex-1"
                  />
                  <Button variant="outline" size="sm" onClick={addAlias}>
                    追加
                  </Button>
                </div>
              </div>
            </TabsContent>
          </Tabs>

          <div className="flex items-center justify-end gap-2 mt-3">
            <Button
              variant="outline"
              size="sm"
              onClick={() => setEditChar(null)}
            >
              キャンセル
            </Button>
            <Button
              size="sm"
              onClick={handleSave}
              disabled={saving || !form.name.trim() || !form.slug.trim()}
            >
              {saving && <Loader2 className="size-3 animate-spin mr-1" />}
              保存
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
