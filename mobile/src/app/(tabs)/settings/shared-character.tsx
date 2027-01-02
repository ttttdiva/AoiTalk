import React, { useRef } from "react";
import { ScrollView } from "react-native";
import { useRouter } from "expo-router";
import { ScreenHeader } from "../../../components/screen-header";
import { ScreenShell } from "../../../components/screen-primitives";
import { SharedCharacterPanel } from "../../../components/shared-character-panel";
import { goBackOrReplace } from "../../../lib/navigation";
export default function SharedCharacterScreen() {
  const router = useRouter();
  const scrollRef = useRef<ScrollView>(null);
  return <ScreenShell scroll scrollRef={scrollRef} header={<ScreenHeader title="共有キャラクター" onBack={() => goBackOrReplace(router, "/(tabs)/settings")} />}><SharedCharacterPanel onEditorLayout={(y) => scrollRef.current?.scrollTo({ y, animated: true })} /></ScreenShell>;
}
