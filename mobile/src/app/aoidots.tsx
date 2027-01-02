import { workspacePalette } from "../components/workspace-palette";
import React from "react";
import { Redirect } from "expo-router";
import { ActivityIndicator, View } from "react-native";
import { useAuth } from "../contexts/AuthContext";
import { AoiDotsScreen } from "../features/aoidots/aoidots-screen";

/** AoiDots の常駐会話。入口は共通ヘッダーの AoiDots ボタン。 */
export default function AoiDotsRoute() {
  const { isLoading, isAuthenticated } = useAuth();
  if (isLoading) {
    return (
      <View style={{ flex: 1, justifyContent: "center", backgroundColor: workspacePalette.background }}>
        <ActivityIndicator accessibilityLabel="認証を確認中" />
      </View>
    );
  }
  if (!isAuthenticated) return <Redirect href="/(auth)/login" />;
  return <AoiDotsScreen />;
}
