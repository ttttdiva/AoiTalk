import React from "react";
import { Stack } from "expo-router";
import type { NativeStackHeaderProps } from "@react-navigation/native-stack";
import { ScreenHeader } from "../../../components/screen-header";

function SettingsNativeHeader({
  title,
  navigation,
}: { title: string; navigation: NativeStackHeaderProps["navigation"] }) {
  return <ScreenHeader title={title} onBack={() => navigation.goBack()} />;
}

export default function SettingsLayout() {
  return (
    <Stack
      screenOptions={{
        headerStyle: { backgroundColor: '#1e1e2e' },
        headerTintColor: '#cdd6f4',
      }}
    >
      <Stack.Screen name="index" options={{ headerShown: false }} />
      <Stack.Screen name="profile" options={{ title: 'Profile', headerShown: false }} />
      <Stack.Screen
        name="audio"
        options={{
          title: "音声・再生",
          header: ({ navigation }) => (
            <SettingsNativeHeader title="音声・再生" navigation={navigation} />
          ),
        }}
      />
      <Stack.Screen name="appearance" options={{ title: '表示・外観', headerShown: false }} />
      <Stack.Screen name="provider-usage" options={{ title: "AI利用枠", header: ({ navigation }) => <SettingsNativeHeader title="AI利用枠" navigation={navigation} /> }} />
      <Stack.Screen name="ai-model" options={{ title: 'AIモデル', headerShown: false }} />
      <Stack.Screen name="web-search" options={{ title: 'Web検索・取得', headerShown: false }} />
      <Stack.Screen
        name="custom-instructions"
        options={{
          title: "会話カスタム指示",
          header: ({ navigation }) => (
            <SettingsNativeHeader title="会話カスタム指示" navigation={navigation} />
          ),
        }}
      />
      <Stack.Screen name="media-storage" options={{ title: "写真・動画の保存", header: ({ navigation }) => <SettingsNativeHeader title="写真・動画の保存" navigation={navigation} /> }} />
      <Stack.Screen
        name="docs-resync"
        options={{
          title: "Docs再同期",
          header: ({ navigation }) => (
            <SettingsNativeHeader title="Docs再同期" navigation={navigation} />
          ),
        }}
      />
      <Stack.Screen
        name="sync-status"
        options={{
          title: "同期の状態",
          header: ({ navigation }) => (
            <SettingsNativeHeader title="同期の状態" navigation={navigation} />
          ),
        }}
      />
      <Stack.Screen
        name="sync-conflicts"
        options={{
          title: "同期の競合",
          header: ({ navigation }) => (
            <SettingsNativeHeader title="同期の競合" navigation={navigation} />
          ),
        }}
      />
      <Stack.Screen name="connection" options={{ title: 'Server / Network', headerShown: false }} />
      <Stack.Screen name="server-power" options={{ title: 'PCサーバーの起動・停止', headerShown: false }} />
      <Stack.Screen name="remote-servers" options={{ title: '外部サーバー接続', headerShown: false }} />
      <Stack.Screen name="notifications" options={{ title: 'Task notifications / Calendar', headerShown: false }} />
      <Stack.Screen name="shared-character" options={{ title: "共有キャラクター", headerShown: false }} />
      <Stack.Screen name="character" options={{ title: 'Characters', headerShown: false }} />
      <Stack.Screen name="memory" options={{ title: 'User Memory', headerShown: false }} />
      <Stack.Screen name="mcp" options={{ title: 'MCP & Agents', headerShown: false }} />
      <Stack.Screen name="about" options={{ title: 'アプリ情報', headerShown: false }} />
    </Stack>
  );
}
