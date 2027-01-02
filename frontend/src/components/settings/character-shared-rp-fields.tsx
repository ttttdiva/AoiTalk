"use client";

import { useId } from "react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";

/** リンク中の会話キャラが保存している、適用中の共有版（不変snapshot）。 */
export type SharedProfileSnapshot = {
  owner_user_id?: string;
  revision?: number;
  profile?: {
    kind?: string;
    management_name?: string;
    name?: string;
    description?: string;
    personality_summary?: string;
    tone?: string;
    example_messages?: string;
  };
};

type SharedLinkedCharacter = {
  shared_character_id?: string | null;
  shared_profile_snapshot?: SharedProfileSnapshot | null;
};

/**
 * リンク中で、適用版の内容を読めるときだけ snapshot を返す。
 * snapshot が読めないリンクはローカルの値を編集できる通常表示に任せる。
 */
export function appliedSharedSnapshot(
  character: SharedLinkedCharacter | null | undefined,
): SharedProfileSnapshot | null {
  if (!character?.shared_character_id) return null;
  const snapshot = character.shared_profile_snapshot;
  return snapshot && typeof snapshot.profile === "object" && snapshot.profile
    ? snapshot
    : null;
}

const FIELDS = [
  ["description", "キャラクター設定", 6],
  ["personality_summary", "性格要約", 3],
  ["tone", "口調", 3],
  ["example_messages", "会話例", 8],
] as const;

function rowsFor(value: string, minRows: number): number {
  const lines = value.split("\n").length;
  return Math.min(14, Math.max(minRows, lines + 1));
}

/**
 * RP設定タブの説明・性格・口調・会話例。会話で実際に使われる適用中の共有版の内容を
 * 読み取り専用で示し、変更は共有キャラクター画面で新しい版として登録する。
 */
export function CharacterSharedRpFields({
  snapshot,
  onOpenSharedCharacters,
  managedByOtherUser = false,
}: {
  snapshot: SharedProfileSnapshot;
  onOpenSharedCharacters: () => void;
  /** 別のユーザーが管理するリンクのとき true。確認のみで、版の登録・適用は管理者が行う。 */
  managedByOtherUser?: boolean;
}) {
  const baseId = useId();
  const profile = snapshot.profile ?? {};
  const sharedName = profile.management_name || profile.name || "共有キャラクター";
  return (
    <section
      aria-label="共有キャラクターの適用版"
      data-testid="character-shared-rp-fields"
      className="space-y-3 rounded-md border p-2.5"
    >
      <div role="note" className="space-y-1.5 text-xs">
        <p className="font-medium">
          {`共有キャラクター「${sharedName}」${
            snapshot.revision != null ? `の版 ${snapshot.revision} ` : ""
          }を会話に使っています`}
        </p>
        {managedByOtherUser ? (
          <p className="text-muted-foreground">
            この共有キャラクターは別のユーザーが管理しています。説明・性格・口調・会話例はここでは確認のみできます。
            新しい版の登録・適用・リンク解除は、管理しているユーザーが行ってください。
          </p>
        ) : (
          <>
            <p className="text-muted-foreground">
              説明・性格・口調・会話例は共有キャラクター側で管理され、ここでは編集できません。
              変更するときは共有キャラクター画面で新しい版を登録し、基本情報タブの「共有キャラクター連携」から適用してください。
              リンクを解除すると、この内容を引き継いでここで編集できます。
            </p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={onOpenSharedCharacters}
            >
              共有キャラクター画面を開く
            </Button>
          </>
        )}
      </div>
      {FIELDS.map(([key, label, minRows]) => {
        const value = typeof profile[key] === "string" ? profile[key] : "";
        const id = `${baseId}-${key}`;
        return (
          <div key={key} className="space-y-1">
            <Label htmlFor={id} className="text-xs">
              {label}
            </Label>
            <textarea
              id={id}
              readOnly
              value={value}
              rows={rowsFor(value, minRows)}
              placeholder="（この版には設定されていません）"
              className={`block w-full resize-none rounded-md border bg-muted/40 p-2 text-xs ${
                key === "description" || key === "example_messages"
                  ? "font-mono"
                  : ""
              }`}
            />
          </div>
        );
      })}
    </section>
  );
}
