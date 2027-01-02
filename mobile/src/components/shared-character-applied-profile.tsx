import React from "react";
import { StyleSheet, View } from "react-native";
import { Button, Text } from "react-native-paper";
import type { ManagedCharacter, SharedProfileSnapshotView } from "../types/api";

type AppliedProfile = NonNullable<SharedProfileSnapshotView["profile"]>;

/**
 * リンク中で、適用中の共有版の内容を読めるときだけ profile を返す。
 * 読めないリンクは行の値を表示する通常の扱いにする。
 */
export function appliedSharedProfile(
  character: Pick<ManagedCharacter, "shared_character_id" | "shared_profile_snapshot"> | null | undefined,
): AppliedProfile | null {
  if (!character?.shared_character_id) return null;
  const profile = character.shared_profile_snapshot?.profile;
  return profile && typeof profile === "object" ? profile : null;
}

const FIELDS = [
  ["description", "キャラクター設定"],
  ["personality_summary", "性格要約"],
  ["tone", "口調"],
  ["example_messages", "会話例"],
] as const;

type Props = {
  character: Pick<ManagedCharacter, "shared_character_id" | "shared_profile_snapshot"> & Partial<Pick<ManagedCharacter, "shared_link">>;
  onOpenSharedCharacters: () => void;
};

/**
 * 設定→キャラクターで選択中の会話キャラが共有版にリンクしているとき、
 * 会話で実際に使われる適用中の説明・性格・口調・会話例を読み取り専用で示す。
 */
export function SharedCharacterAppliedProfile({ character, onOpenSharedCharacters }: Props) {
  const profile = appliedSharedProfile(character);
  if (!profile) return null;
  const revision = character.shared_profile_snapshot?.revision;
  const sharedName = profile.management_name || profile.name || "共有キャラクター";
  const managedByOther = character.shared_link?.managed_by_other_user === true;
  return (
    <View style={styles.card} accessibilityLabel="共有キャラクターの適用版">
      <Text style={styles.title}>適用中の共有版の内容</Text>
      <Text style={styles.note}>
        {`共有キャラクター「${sharedName}」${revision != null ? `の版 ${revision} ` : ""}を会話に使っています。`}
        {managedByOther
          ? "この共有キャラクターは別のユーザーが管理しています。説明・性格・口調・会話例はここでは確認のみできます。新しい版の登録・適用・リンク解除は、管理しているユーザーが行ってください。"
          : "説明・性格・口調・会話例は共有キャラクター側で管理され、ここでは編集できません。 変更するときは共有キャラクター画面で新しい版を登録し、下の「共有キャラクター連携」から適用してください。 リンクを解除すると、この内容を引き継いでローカルで編集できます。"}
      </Text>
      {managedByOther ? null : (
        <Button mode="outlined" onPress={onOpenSharedCharacters}>
          共有キャラクター画面を開く
        </Button>
      )}
      {FIELDS.map(([key, label]) => {
        const raw = profile[key];
        const value = typeof raw === "string" ? raw : "";
        return (
          <View key={key} style={styles.field}>
            <Text style={styles.label}>{label}</Text>
            <Text selectable accessibilityLabel={`${label}（読み取り専用）`} style={value ? styles.value : styles.empty}>
              {value || "（この版には設定されていません）"}
            </Text>
          </View>
        );
      })}
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    backgroundColor: "#1e1e2e",
    borderRadius: 12,
    padding: 16,
    marginHorizontal: 16,
    marginTop: 16,
    gap: 8,
  },
  title: { color: "#7c3aed", fontSize: 13, fontWeight: "700" },
  note: { color: "#a6adc8", fontSize: 13, lineHeight: 19 },
  field: { gap: 4, marginTop: 4 },
  label: { color: "#cdd6f4", fontSize: 12, fontWeight: "700" },
  value: {
    color: "#cdd6f4",
    fontSize: 13,
    lineHeight: 19,
    backgroundColor: "#11111b",
    borderRadius: 8,
    padding: 10,
  },
  empty: {
    color: "#6c7086",
    fontSize: 13,
    lineHeight: 19,
    backgroundColor: "#11111b",
    borderRadius: 8,
    padding: 10,
  },
});
