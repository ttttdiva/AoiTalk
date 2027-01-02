import React from "react";
import { StyleSheet, View } from "react-native";
import { Text } from "react-native-paper";
import { formatSlots, states } from "./resource-display";
import type { Resource } from "./resources-api";

export const resourceColors = {
  text: "#cdd6f4",
  muted: "#a6adc8",
  link: "#89b4fa",
  card: "#313244",
  yellow: "#f9e2af",
};
const stateColors: Record<Resource["state"], [string, string]> = {
  free: ["#a6e3a1", "#3d5143"],
  in_use: ["#89b4fa", "#3e506e"],
  full: ["#f9e2af", "#595242"],
  stale: ["#f38ba8", "#593b4b"],
  offline: ["#bac2de", "#45475a"],
};
export function ResourceState({ state }: { state: Resource["state"] }) {
  const [color, backgroundColor] = stateColors[state];
  return (
    <View style={[styles.pill, { backgroundColor }]}>
      <Text style={[styles.pillText, { color }]}>{states[state]}</Text>
    </View>
  );
}
export function ResourceCapacity({ resource }: { resource: Resource }) {
  const c = resource.capacity;
  if (!c) return null;
  const gpu = resource.kind === "gpu";
  return (
    <View style={styles.capacity}>
      <Text style={styles.muted}>
        {gpu ? "演算" : "枠"} {c.slots_used == null ? "未測定" : formatSlots(c.slots_used)}/{c.slots_total}
      </Text>
      {c.slots_used != null && c.slots_total > 0 ? (
        <View
          style={styles.bar}
          accessible
          accessibilityRole="progressbar"
          accessibilityValue={{ min: 0, max: 100, now: Math.round(Math.min(1, Math.max(0, c.slots_used / c.slots_total)) * 100) }}
        >
          <View style={[styles.barFill, { width: `${Math.min(1, Math.max(0, c.slots_used / c.slots_total)) * 100}%` }]} />
        </View>
      ) : null}
      {gpu && c.vram_total_mb != null ? (
        <>
          <Text style={styles.muted}>
            VRAM {c.vram_used_mb ?? "未測定"}/{c.vram_total_mb} MB
          </Text>
          {c.vram_used_mb != null && c.vram_total_mb > 0 ? (
            <View
              style={styles.stack}
              accessibilityLabel={`VRAM ${c.vram_used_mb}/${c.vram_total_mb} MB`}
            >
              {(() => {
                let remaining = Math.min(c.vram_used_mb, c.vram_total_mb!);
                return (
                  <>
                    {c.vram_parts.map((part, i) => {
                      const amount = Math.max(0, Math.min(part.mb, remaining));
                      remaining -= amount;
                      return (
                        <View
                          key={`${part.label}:${i}`}
                          style={{
                            width: `${(amount / c.vram_total_mb!) * 100}%`,
                            backgroundColor:
                              part.kind === "model_resident"
                                ? "#5b82bd"
                                : part.kind === "work"
                                  ? "#94e2d5"
                                  : "#b4befe",
                          }}
                        />
                      );
                    })}
                    <View
                      style={{
                        width: `${(Math.max(0, remaining) / c.vram_total_mb!) * 100}%`,
                        backgroundColor: "#89b4fa",
                      }}
                    />
                  </>
                );
              })()}
            </View>
          ) : null}
          {c.vram_parts.map((part, i) => (
            <Text key={`${part.label}:${i}`} style={styles.muted}>
              {part.label} · {part.mb} MB ·{" "}
              {part.kind === "model_resident"
                ? "常駐"
                : part.kind === "work"
                  ? "作業内"
                  : "その他"}
              {part.reusable ? "・再利用" : ""}
            </Text>
          ))}
        </>
      ) : null}
    </View>
  );
}
const styles = StyleSheet.create({
  pill: {
    borderRadius: 999,
    paddingHorizontal: 8,
    paddingVertical: 2,
    flexShrink: 1,
  },
  pillText: { fontSize: 11, fontWeight: "700" },
  capacity: { gap: 3 },
  muted: { color: resourceColors.muted, fontSize: 12 },
  stack: {
    height: 8,
    borderRadius: 4,
    backgroundColor: "#45475a",
    flexDirection: "row",
    overflow: "hidden",
  },
  bar: { height: 8, borderRadius: 4, backgroundColor: "#45475a", overflow: "hidden" },
  barFill: { height: "100%", backgroundColor: "#89b4fa" },
});
