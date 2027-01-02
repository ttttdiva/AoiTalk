import React from "react";
import { Pressable, StyleSheet } from "react-native";
import { Text } from "react-native-paper";
import type { DocsNode } from "../../types/api";

/** A placement opens its canonical node; it never edits or moves that node. */
export function OutlineReferenceRow({ node, depth, onOpen }: { node: DocsNode; depth: number; onOpen: (id: string) => void }) {
  return (
    <Pressable testID={`outline-reference-${node.id}`} accessibilityRole="link"
      accessibilityLabel={`参照先を開く: ${node.title || "空のノード"}`}
      style={[styles.row, { paddingLeft: 16 + Math.min(depth, 8) * 14 }]}
      onPress={() => onOpen(node.id)}>
      <Text style={styles.text}>🔗 {node.title || "メモ"}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  row: { minHeight: 42, justifyContent: "center" },
  text: { color: "#89b4fa", fontSize: 16 },
});
