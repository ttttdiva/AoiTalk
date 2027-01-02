import React, { useCallback, useEffect, useRef, useState } from "react";
import { Alert, KeyboardAvoidingView, Modal, Platform, StyleSheet, TextInput, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { ActivityIndicator, Button, Text } from "react-native-paper";
import { openGlobalMemo } from "../lib/global-memo-api";

type Memo = Awaited<ReturnType<typeof openGlobalMemo>>;

export function GlobalMemoPad({ userId, serverFingerprint, onClose }: {
  userId: string;
  serverFingerprint?: string | null;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState("");
  const [saved, setSaved] = useState("");
  const [loading, setLoading] = useState(true);
  const [ready, setReady] = useState(false);
  const [saving, setSaving] = useState(false);
  const [closing, setClosing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const alive = useRef(true);
  const memo = useRef<Memo | null>(null);
  const latest = useRef("");
  const committed = useRef("");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pending = useRef<Promise<boolean> | null>(null);
  const closingRef = useRef(false);

  const clearTimer = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  }, []);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      clearTimer();
    };
  }, [clearTimer]);

  useEffect(() => {
    let current = true;
    setLoading(true);
    setError(null);
    void openGlobalMemo(userId, serverFingerprint).then((loaded) => {
      if (!current) return;
      memo.current = loaded;
      latest.current = committed.current = loaded.content;
      setDraft(loaded.content);
      setSaved(loaded.content);
      setReady(true);
    }).catch(() => {
      if (current) setError("メモを読み込めませんでした。接続を確認してください。");
    }).finally(() => {
      if (current) setLoading(false);
    });
    return () => { current = false; };
  }, [loadAttempt, serverFingerprint, userId]);

  const flush = useCallback((): Promise<boolean> => {
    if (pending.current) return pending.current;
    if (!memo.current || latest.current === committed.current) return Promise.resolve(true);
    const session = memo.current;
    setSaving(true);
    setError(null);
    const task = (async () => {
      try {
        // A later draft must never race an older PUT on the server.
        while (alive.current && latest.current !== committed.current) {
          const value = latest.current;
          await session.save(value);
          committed.current = value;
          if (alive.current) setSaved(value);
        }
        return true;
      } catch {
        if (alive.current) setError("保存できませんでした。接続を確認して再試行してください。");
        return false;
      } finally {
        pending.current = null;
        if (alive.current) setSaving(false);
      }
    })();
    pending.current = task;
    return task;
  }, []);

  const change = (value: string) => {
    if (!ready || closingRef.current) return;
    latest.current = value;
    setDraft(value);
    clearTimer();
    timer.current = setTimeout(() => { void flush(); }, 1000);
  };

  const close = async () => {
    if (closingRef.current) return;
    clearTimer();
    if (!ready) {
      onClose();
      return;
    }
    closingRef.current = true;
    setClosing(true);
    if (await flush()) {
      if (alive.current) onClose();
    } else if (alive.current) {
      closingRef.current = false;
      setClosing(false);
    }
  };

  return (
    <Modal visible animationType="slide" onRequestClose={() => { void close(); }}>
      <SafeAreaView style={styles.root}>
        <KeyboardAvoidingView style={styles.body} behavior={Platform.OS === "ios" ? "padding" : undefined}>
          <View style={styles.header}>
            <Text variant="titleLarge" style={styles.title}>一時メモ</Text>
            <Button mode="text" onPress={() => { void close(); }} disabled={closing}>閉じる</Button>
          </View>
          <Text style={styles.description}>WebUIのメモ帳と共通です。編集内容は自動保存されます。</Text>
          {loading ? (
            <ActivityIndicator accessibilityLabel="メモを読み込み中" style={styles.loading} />
          ) : ready ? (
            <>
              <TextInput
                accessibilityLabel="一時メモの本文"
                placeholder="メモを入力..."
                placeholderTextColor="#a6adc8"
                multiline
                textAlignVertical="top"
                value={draft}
                onChangeText={change}
                editable={!closing}
                style={styles.editor}
              />
              <View style={styles.status}>
                <Text style={styles.description}>{saving ? "保存中..." : draft !== saved ? "未保存" : "保存済み"}</Text>
                {draft !== saved && !saving ? <Button onPress={() => { clearTimer(); void flush(); }}>保存</Button> : null}
              </View>
            </>
          ) : null}
          {error ? (
            <View style={styles.error}>
              <Text accessibilityRole="alert" style={styles.errorText}>{error}</Text>
              {!ready ? <Button onPress={() => setLoadAttempt((n) => n + 1)}>再読み込み</Button> : null}
              {ready && draft !== saved && !saving && !closing ? (
                <Button onPress={() => Alert.alert("未保存の変更", "保存できていない変更を破棄しますか？", [
                  { text: "キャンセル", style: "cancel" },
                  { text: "破棄して閉じる", style: "destructive", onPress: onClose },
                ])}>保存せずに閉じる</Button>
              ) : null}
            </View>
          ) : null}
        </KeyboardAvoidingView>
      </SafeAreaView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#11111b" },
  body: { flex: 1, padding: 16, gap: 12 },
  header: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  title: { color: "#cdd6f4" },
  description: { color: "#a6adc8", fontSize: 13 },
  loading: { marginTop: 32 },
  editor: { flex: 1, minHeight: 96, padding: 12, borderWidth: 1, borderRadius: 8, borderColor: "#45475a", backgroundColor: "#1e1e2e", color: "#cdd6f4", fontSize: 16 },
  status: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", minHeight: 40 },
  error: { gap: 4 },
  errorText: { color: "#f38ba8" },
});
