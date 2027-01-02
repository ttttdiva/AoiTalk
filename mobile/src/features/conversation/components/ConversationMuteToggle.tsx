import React from "react";
import { StyleSheet, Switch, Text, View } from "react-native";
import { useConversationNotificationMute } from "../conversation-notification-mute";

export type ConversationMuteToggleProps = {
  /** Server session id; null (e.g. a local-only session) renders nothing. */
  sessionId: string | null;
};

/**
 * Per-conversation notification mute switch (contract §4). Mute only
 * suppresses notifications; history, sync and live delivery continue.
 * Renders nothing while the server has no mute route yet.
 */
export const ConversationMuteToggle = React.memo(
  function ConversationMuteToggle({ sessionId }: ConversationMuteToggleProps) {
    const { muted, loading, error, unsupported, setMuted } =
      useConversationNotificationMute(sessionId);
    if (!sessionId || unsupported) return null;
    return (
      <View testID="conversation-mute-toggle" style={styles.row}>
        <Text style={styles.label}>通知をミュート</Text>
        <Switch
          testID="conversation-mute-switch"
          value={muted ?? false}
          disabled={loading || muted === null}
          onValueChange={(next) => {
            void setMuted(next);
          }}
          accessibilityLabel="この会話の通知をミュートする"
        />
        {error ? (
          <Text testID="conversation-mute-error" style={styles.error}>
            {error}
          </Text>
        ) : null}
      </View>
    );
  },
);

const styles = StyleSheet.create({
  row: {
    width: "100%",
    minHeight: 44,
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingHorizontal: 12,
  },
  label: { flex: 1, color: "#cdd6f4", fontSize: 14 },
  error: { color: "#f38ba8", fontSize: 12 },
});
