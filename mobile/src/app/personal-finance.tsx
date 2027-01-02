import React from "react";
import { Redirect } from "expo-router";
import { ActivityIndicator, View } from "react-native";
import { useAuth } from "../contexts/AuthContext";
import { PersonalFinanceScreen } from "../features/personal-finance/personal-finance-screen";

/** 個人財務（家計・明細取込・重複確認・訂正・出典追跡）の画面。 */
export default function PersonalFinanceRoute() {
  const { isLoading, isAuthenticated } = useAuth();
  if (isLoading) {
    return (
      <View style={{ flex: 1, justifyContent: "center", backgroundColor: "#11111b" }}>
        <ActivityIndicator accessibilityLabel="認証を確認中" />
      </View>
    );
  }
  if (!isAuthenticated) return <Redirect href="/(auth)/login" />;
  return <PersonalFinanceScreen />;
}
