import React from "react";
import { View } from "react-native";
import { Button, Text } from "react-native-paper";
import type { Repository } from "../../repositories/repository-reads";

export function RepositoryPicker({
  repositories,
  value,
  onChange,
  disabled,
}: {
  repositories: Repository[];
  value: string | null;
  onChange: (id: string | null) => void;
  disabled: boolean;
}) {
  return (
    <View>
      <Text>登録済みリポジトリ</Text>
      {repositories
        .filter((r) => r.kind !== "parent" && !r.archived)
        .map((r) => (
          <Button
            key={r.id}
            mode={value === r.id ? "contained" : "text"}
            disabled={disabled}
            onPress={() => onChange(r.id)}
          >
            {r.name} — {r.path}
          </Button>
        ))}
      <Button disabled={disabled} onPress={() => onChange(null)}>
        選択を解除
      </Button>
    </View>
  );
}
