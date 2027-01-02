import type { PetEmotion } from "@/lib/pets/pet-interactions";
import styles from "./pet-emotions.module.css";

const symbols: Record<PetEmotion, string[]> = {
  love: ["♥", "♥", "♥"], happy: ["♪", "♫", "♪"], busy: ["…"],
  annoyed: ["💢"], success: ["✦", "★", "✧"], error: ["💧", "!"],
  sleep: ["z", "Z", "Z"], curious: ["?", "✧"],
};
export function PetEmotions({ emotion, id, sleeping = false }: { emotion?: PetEmotion; id?: number; sleeping?: boolean }) {
  const kind = emotion ?? (sleeping ? "sleep" : undefined);
  if (!kind) return null;
  return <div key={id ?? "sleep"} aria-hidden="true" data-testid="pet-emotion" data-emotion={kind}
    className={styles.layer} data-sleep={kind === "sleep"}>
    {symbols[kind].map((symbol, index) => <span key={index} className={styles.particle} data-kind={kind} style={{
      left: `${[27, 53, 78][index]}%`, animationDelay: `${index * 90}ms`,
    }}>{symbol}</span>)}
  </div>;
}
