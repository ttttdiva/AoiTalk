/**
 * 共通ヘッダーの AoiDots ボタン（Web のヘッダーの AoiDots ボタンと同じ入口）。
 * どの画面からでも AoiDots の常駐会話を開く。注意が必要なときは印を出す。
 */

import React, { useCallback, useRef } from "react";
import { StyleSheet, View } from "react-native";
import { useFocusEffect, useRouter } from "expo-router";
import { IconButton } from "react-native-paper";
import { useAoiDotsIndicatorStore } from "../stores/aoidots";

const MUTED = "#a6adc8";
const ACCENT = "#cba6f7";

export function AoiDotsHeaderButton() {
  const router = useRouter();
  const attention = useAoiDotsIndicatorStore((state) => state.attention);
  const pendingRef = useRef(false);

  useFocusEffect(
    useCallback(() => {
      pendingRef.current = false;
    }, []),
  );

  const open = () => {
    // 二重タップで AoiDots を 2 枚積まない。戻ってきたら再び押せる。
    if (pendingRef.current) return;
    pendingRef.current = true;
    try {
      router.push("/aoidots");
    } catch (error) {
      pendingRef.current = false;
      throw error;
    }
  };

  return (
    <View testID="screen-header-aoidots-slot" style={styles.slot}>
      <IconButton
        testID="screen-header-aoidots"
        icon="robot-outline"
        size={22}
        iconColor={MUTED}
        style={styles.button}
        onPress={open}
        accessibilityLabel={attention ? "AoiDotsを開く（新しい知らせあり）" : "AoiDotsを開く"}
      />
      {attention ? (
        <View testID="screen-header-aoidots-attention" pointerEvents="none" style={styles.dot} />
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  slot: { width: 44, height: 44, minWidth: 44, minHeight: 44 },
  button: { width: 44, height: 44, minWidth: 44, minHeight: 44, margin: 0 },
  dot: {
    position: "absolute",
    top: 9,
    right: 9,
    width: 8,
    height: 8,
    borderRadius: 4,
    backgroundColor: ACCENT,
  },
});
