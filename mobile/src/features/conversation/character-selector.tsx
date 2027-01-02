import React, { useEffect, useMemo, useState } from "react";
import {
  Pressable,
  ScrollView,
  StyleSheet,
  View,
} from "react-native";
import {
  ActivityIndicator,
  Button,
  Dialog,
  Portal,
  Surface,
  Text,
} from "react-native-paper";
import { characterApi } from "../../lib/character-api";
import {
  isApiConnectionError,
  isApiHttpError,
} from "../../lib/api-client";
import type {
  ConversationSession,
  ManagedCharacter,
} from "../../types/api";
import type { RunState } from "./models";
import { getCharacterChangeAvailability } from "./character-session";

type CharacterSelectorProps = {
  session: ConversationSession | null;
  runState: RunState;
  onChange: (slug: string) => Promise<void>;
  locked?: boolean;
  compact?: boolean;
};

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message.trim()) {
    return `${fallback}: ${error.message.trim()}`;
  }
  return fallback;
}

function canKeepOfflineCharacters(error: unknown): boolean {
  if (isApiConnectionError(error)) return true;
  return isApiHttpError(error) && error.status >= 500 && error.status < 600;
}

export function CharacterSelector({
  session,
  runState,
  onChange,
  locked = false,
  compact = false,
}: CharacterSelectorProps) {
  const [visible, setVisible] = useState(false);
  const [characters, setCharacters] = useState<ManagedCharacter[]>([]);
  const [loading, setLoading] = useState(false);
  const [savingSlug, setSavingSlug] = useState<string | null>(null);
  const [dialogError, setDialogError] = useState<string | null>(null);
  const availability = locked
    ? { allowed: false, reason: "この会話の Character は変更できません。" }
    : getCharacterChangeAvailability(session, runState);
  const currentSlug = session?.character_name?.trim() || "";
  const currentCharacter = useMemo(
    () => characters.find((character) => character.slug === currentSlug),
    [characters, currentSlug],
  );
  const currentLabel = currentCharacter?.name || currentSlug || "未設定";
  useEffect(() => {
    let active = true;
    // Resolve the display name from the device cache without waiting for the
    // user to open the picker, and without a network round trip on navigation.
    void characterApi.getOfflineList(false, currentSlug).then((cached) => {
      if (active) setCharacters(cached);
    }).catch(() => undefined);
    return () => { active = false; };
  }, [currentSlug, session?.id]);


  const open = () => {
    setVisible(true);
    setDialogError(null);
    if (!availability.allowed) return;
    setLoading(true);
    void (async () => {
      let offlineCharacters: ManagedCharacter[];
      try {
        offlineCharacters = await characterApi.getOfflineList(
          false,
          currentSlug,
        );
        setCharacters(offlineCharacters);
        setLoading(false);
      } catch (error) {
        setLoading(false);
        setDialogError(
          errorMessage(error, "キャラクター一覧を取得できませんでした"),
        );
        return;
      }

      // 端末内の一覧を表示した後で、オンラインならサーバーの最新一覧へ更新する。
      try {
        const onlineCharacters = await characterApi.refreshCache();
        if (onlineCharacters.length > 0) setCharacters(onlineCharacters);
      } catch (error) {
        if (!canKeepOfflineCharacters(error)) {
          setDialogError(
            errorMessage(error, "キャラクター一覧を取得できませんでした"),
          );
        }
      }
    })();
  };

  const selectCharacter = async (character: ManagedCharacter) => {
    if (
      character.is_enabled === false ||
      character.slug === currentSlug ||
      savingSlug
    ) {
      return;
    }
    const latestAvailability = getCharacterChangeAvailability(session, runState);
    if (!latestAvailability.allowed) {
      setDialogError(latestAvailability.reason);
      return;
    }
    setDialogError(null);
    setSavingSlug(character.slug);
    try {
      await onChange(character.slug);
      setVisible(false);
    } catch (error) {
      setDialogError(
        errorMessage(error, "キャラクターを変更できませんでした"),
      );
    } finally {
      setSavingSlug(null);
    }
  };

  return (
    <>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={`キャラクターを選択。現在は${currentLabel}`}
        onPress={open}
        style={[
          styles.chip,
          compact && styles.compactChip,
          !availability.allowed ? styles.chipUnavailable : null,
        ]}
      >
        <Text
          testID="character-selector-label"
          style={[styles.chipLabel, compact && styles.compactChipLabel]}
          numberOfLines={compact ? 1 : undefined}
          ellipsizeMode={compact ? "tail" : undefined}
        >
          {currentLabel}
        </Text>
        <Text style={styles.chevron}>⌄</Text>
      </Pressable>

      <Portal>
        <Dialog
          visible={visible}
          onDismiss={() => {
            if (!savingSlug) setVisible(false);
          }}
          style={styles.dialog}
        >
          <Dialog.Title style={styles.dialogTitle}>
            キャラクターを変更
          </Dialog.Title>
          <Dialog.Content>
            {!availability.allowed ? (
              <Surface style={styles.reasonCard} elevation={0}>
                <Text style={styles.reasonText}>{availability.reason}</Text>
              </Surface>
            ) : null}
            {dialogError ? (
              <Text accessibilityRole="alert" style={styles.errorText}>
                {dialogError}
              </Text>
            ) : null}
            {availability.allowed && !loading ? (
              <Text style={styles.offlineHint}>
                サーバー未接続でも、端末内のキャラクターを選択できます。
              </Text>
            ) : null}
            {loading ? (
              <ActivityIndicator
                accessibilityLabel="キャラクター一覧を読み込み中"
                color="#7c3aed"
              />
            ) : null}
            {availability.allowed && !loading ? (
              <ScrollView
                style={styles.list}
                contentContainerStyle={styles.listContent}
              >
                {characters.map((character) => {
                  const selected = character.slug === currentSlug;
                  const enabled = character.is_enabled !== false;
                  const saving = savingSlug === character.slug;
                  return (
                    <Pressable
                      key={character.id}
                      accessibilityRole="radio"
                      accessibilityLabel={`${character.name} (${character.slug})${character.has_model ? "、モデルあり" : ""}`}
                      accessibilityState={{
                        selected,
                        disabled: !enabled || Boolean(savingSlug),
                      }}
                      disabled={!enabled || Boolean(savingSlug)}
                      onPress={() => void selectCharacter(character)}
                    >
                      <Surface
                        style={[
                          styles.characterCard,
                          selected ? styles.characterCardSelected : null,
                          !enabled ? styles.characterCardDisabled : null,
                        ]}
                        elevation={0}
                      >
                        <View style={styles.characterText}>
                          <Text style={styles.characterName} numberOfLines={1}>
                            {character.name}
                          </Text>
                          <Text style={styles.characterMeta} numberOfLines={1}>
                            {enabled ? character.slug : `${character.slug} · 利用不可`}
                          </Text>
                        </View>
                        {character.has_model ? (
                          <Text style={styles.modelBadge} numberOfLines={1}>モデル</Text>
                        ) : null}
                        <Text style={styles.selectionState}>
                          {saving ? "変更中…" : selected ? "✓ 使用中" : ""}
                        </Text>
                      </Surface>
                    </Pressable>
                  );
                })}
                {characters.length === 0 && !dialogError ? (
                  <Text style={styles.emptyText}>
                    選択できるキャラクターがありません。
                  </Text>
                ) : null}
              </ScrollView>
            ) : null}
          </Dialog.Content>
          <Dialog.Actions>
            <Button
              textColor="#a6adc8"
              disabled={Boolean(savingSlug)}
              onPress={() => setVisible(false)}
            >
              閉じる
            </Button>
          </Dialog.Actions>
        </Dialog>
      </Portal>
    </>
  );
}

const styles = StyleSheet.create({
  chip: {
    width: "100%",
    maxWidth: "100%",
    minWidth: 0,
    minHeight: 44,
    flexShrink: 1,
    flexDirection: "row",
    alignItems: "flex-start",
    borderRadius: 12,
    backgroundColor: "transparent",
    paddingHorizontal: 6,
    paddingVertical: 5,
  },
  compactChip: { alignItems: "center" },
  chipUnavailable: { opacity: 0.72 },
  chipLabel: {
    flex: 1,
    minWidth: 0,
    flexShrink: 1,
    color: "#cdd6f4",
    fontSize: 13,
    fontWeight: "600",
    paddingVertical: 4,
  },
  compactChipLabel: { fontSize: 12, paddingVertical: 0 },
  chevron: { color: "#a6adc8", fontSize: 12, marginLeft: 3, paddingTop: 4, flexShrink: 0 },
  dialog: { backgroundColor: "#1e1e2e" },
  dialogTitle: { color: "#cdd6f4" },
  reasonCard: {
    backgroundColor: "#2d2537",
    borderColor: "#c084fc",
    borderWidth: 1,
    borderRadius: 8,
    padding: 12,
  },
  reasonText: { color: "#e6d5f7", fontSize: 13, lineHeight: 18 },
  errorText: { color: "#f38ba8", fontSize: 12, marginBottom: 8 },
  offlineHint: { color: "#a6adc8", fontSize: 12, marginBottom: 8 },
  list: { maxHeight: 420 },
  listContent: { gap: 8, paddingVertical: 4 },
  characterCard: {
    minHeight: 58,
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: "#181825",
    borderColor: "#313244",
    borderWidth: 1,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 9,
  },
  characterCardSelected: {
    borderColor: "#89b4fa",
    backgroundColor: "#20283a",
  },
  characterCardDisabled: { opacity: 0.52 },
  characterText: { flex: 1 },
  characterName: { color: "#cdd6f4", fontSize: 14, fontWeight: "700" },
  characterMeta: { color: "#a6adc8", fontSize: 11, marginTop: 2 },
  modelBadge: {
    color: "#cdd6f4",
    borderColor: "#a6adc8",
    borderWidth: 1,
    borderRadius: 4,
    paddingHorizontal: 4,
    marginHorizontal: 6,
    fontSize: 11,
  },
  selectionState: { color: "#89b4fa", fontSize: 12, fontWeight: "700" },
  emptyText: { color: "#a6adc8", fontSize: 12, paddingVertical: 18 },
});
