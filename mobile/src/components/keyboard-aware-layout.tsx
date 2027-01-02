import React, { useEffect, useRef, useState } from "react";
import { requireNativeView } from "expo";
import { Platform, StyleSheet, type ViewProps } from "react-native";
import {
  AndroidSoftInputModes,
  KeyboardAvoidingView,
  KeyboardController,
} from "react-native-keyboard-controller";
import { Portal } from "react-native-paper";
import { useAnimatedStyle } from "react-native-reanimated";
import { getDocsKeyboardModule } from "../../modules/docs-keyboard";

type ImeInsetsEvent = { nativeEvent: { visible: boolean; sequence: number } };
type ImeInsetsObserverProps = ViewProps & { onImeVisibilityChange(event: ImeInsetsEvent): void };

let ImeInsetsObserver: React.ComponentType<ImeInsetsObserverProps> | null | undefined;
function getImeInsetsObserver() {
  if (ImeInsetsObserver === undefined) {
    ImeInsetsObserver = null;
    if (Platform.OS === "android") {
      try {
        if (getDocsKeyboardModule().supportsImeInsetsObserver) {
          ImeInsetsObserver = requireNativeView<ImeInsetsObserverProps>("DocsKeyboard", "ImeInsetsObserver");
        }
      } catch { /* Older development clients keep the existing avoidance until rebuilt. */ }
    }
  }
  return ImeInsetsObserver;
}

// In keyboard-controller 1.18.5, onLayout captures behavior but only depends on
// the onLayout prop. Changing this prop also refreshes that cached callback.
const refreshHiddenFrame = () => undefined;

/**
 * アプリ全体の画面と Paper の Portal を同じ keyboard-aware surface に置く。
 *
 * `PaperProvider` の Portal.Host は通常、画面とは別の absolute-fill manager を
 * 持つため、画面側だけを KeyboardAvoidingView で包んでも Dialog/Portal 内の
 * TextInput はキーボードの下に残ることがある。ここで inner Portal.Host を
 * 用意し、通常画面とモーダルの双方を同じ visible frame に揃える。
 *
 * KeyboardAvoidingView は内部で Android の soft input mode を adjustResize にする。
 * OS 側の resize とこの view の height 回避を重ねないよう、Android では
 * adjustNothing に切り替えて、この view だけで画面と Portal の高さを調整する。
 * Android の独立した insets 観測が非表示を確認した場合は、終了通知を取り逃した
 * height/flex を解除する。同じ view のまま behavior を一時変更し、非表示中の
 * フルサイズをキャッシュするため、回転後も縮小前の高さを再利用しない。
 */
export function KeyboardAwareLayout({ children }: { children: React.ReactNode }) {
  const [nativeImeHidden, setNativeImeHidden] = useState(false);
  const lastInsetsSequence = useRef(0);
  const Observer = Platform.OS === "android" ? getImeInsetsObserver() : null;
  const restoredFrame = useAnimatedStyle(() => {
    // Returning {} from KAV does not unset its previous native animated props.
    // Clear height explicitly while hidden. On show, write nothing so the KAV's
    // own animated height/flex updates resume without a competing override.
    // `auto` crosses JSI explicitly; undefined object props are omitted there.
    return nativeImeHidden ? { height: "auto" as const, flex: 1 } : {};
  }, [nativeImeHidden]);

  useEffect(() => {
    if (Platform.OS !== "android") {
      return;
    }

    // KeyboardAvoidingView sets adjustResize in its own effect; this parent effect
    // runs after it and leaves keyboard avoidance to the animated view below.
    KeyboardController.setInputMode(AndroidSoftInputModes.SOFT_INPUT_ADJUST_NOTHING);
    return () => KeyboardController.setDefaultMode();
  }, []);

  return (
    <KeyboardAvoidingView
      testID="keyboard-aware-layout"
      style={[styles.container, restoredFrame]}
      behavior={nativeImeHidden ? "padding" : "height"}
      keyboardVerticalOffset={0}
      enabled={!nativeImeHidden}
      onLayout={nativeImeHidden ? refreshHiddenFrame : undefined}
    >
      <Portal.Host>{children}</Portal.Host>
      {Observer ? <Observer
        testID="ime-insets-observer"
        style={styles.observer}
        pointerEvents="none"
        accessible={false}
        onImeVisibilityChange={({ nativeEvent }) => {
          if (nativeEvent.sequence <= lastInsetsSequence.current) return;
          lastInsetsSequence.current = nativeEvent.sequence;
          setNativeImeHidden(!nativeEvent.visible);
        }}
      /> : null}
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1 },
  observer: { position: "absolute", width: 0, height: 0 },
});
