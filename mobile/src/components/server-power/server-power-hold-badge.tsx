import React from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";
import { useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useServerPowerHoldStore } from "../../lib/server-power/hold";

export const SERVER_POWER_ROUTE = "/(tabs)/settings/server-power";

/**
 * このアプリから停止した PC サーバーの表示。停止中は同期と自動接続を止めるため、
 * オフラインの理由が分かるようステータスバー直下に小さく出し、起動画面へ移れる。
 */
export function ServerPowerHoldBadge() {
  const held = useServerPowerHoldStore((state) => state.hold !== null);
  return held ? <HoldPill /> : null;
}

function HoldPill() {
  const insets = useSafeAreaInsets();
  const router = useRouter();
  return (
    <View
      testID="server-power-hold-badge"
      pointerEvents="box-none"
      style={[styles.wrap, { top: insets.top + 1 }]}
    >
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="PCサーバーを停止中。同期を止めています。起動画面を開く"
        hitSlop={8}
        onPress={() => router.push(SERVER_POWER_ROUTE as never)}
      >
        {/* 文字拡大に追従するとヘッダーと重なるため固定サイズにする。全文は読み上げる。 */}
        <Text allowFontScaling={false} style={styles.text}>PCサーバー停止中・同期停止</Text>
      </Pressable>
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: {
    position: "absolute",
    left: 0,
    right: 0,
    alignItems: "center",
    zIndex: 999,
    elevation: 999,
  },
  text: {
    backgroundColor: "#3730a3",
    color: "#eef2ff",
    fontSize: 9,
    lineHeight: 12,
    fontWeight: "600",
    paddingHorizontal: 8,
    borderRadius: 6,
    overflow: "hidden",
  },
});
