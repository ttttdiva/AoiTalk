import Constants from 'expo-constants';
import { Alert, Linking, Platform } from 'react-native';
import { UPDATE_CHECK_URL } from '../constants/config';

type UpdateInfo = {
  version: string;
  url: string;
  notes: string;
  date: string;
  /** APK size in bytes, when supplied by the public release metadata. */
  bytes?: unknown;
};

type LatestJson = {
  mobile: UpdateInfo;
};

export type UpdateCheckResult = {
  available: boolean;
  currentVersion: string;
  version?: string;
  url?: string;
  notes?: string;
  /** Trusted APK size in bytes, omitted for legacy or malformed metadata. */
  bytes?: number;
  /**
   * 更新チェックが失敗した場合の理由。
   * 値が入っている場合は「最新です」ではなく、通信/取得失敗として扱う。
   */
  error?: string;
};

function isNewerVersion(current: string, latest: string): boolean {
  const currentParts = current.split('.').map(Number);
  const latestParts = latest.split('.').map(Number);
  for (let i = 0; i < 3; i += 1) {
    const currentValue = currentParts[i] ?? 0;
    const latestValue = latestParts[i] ?? 0;
    if (latestValue > currentValue) return true;
    if (latestValue < currentValue) return false;
  }
  return false;
}

function readApkBytes(value: unknown): number | undefined {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value <= 0) {
    return undefined;
  }
  return value;
}

async function installApk(url: string): Promise<void> {
  const module = require('../../modules/apk-installer').default as {
    installApk(downloadUrl: string): Promise<void>;
  };
  await module.installApk(url);
}

export function getCurrentVersion(): string {
  return Constants.expoConfig?.version ?? '0.0.0';
}

export async function checkForUpdate(): Promise<UpdateCheckResult> {
  const currentVersion = getCurrentVersion();
  try {
    const response = await fetch(UPDATE_CHECK_URL, { cache: 'no-store' });
    if (!response.ok) {
      throw new Error(`サーバー応答エラー (HTTP ${response.status})`);
    }
    const data = (await response.json()) as LatestJson;
    const info = data.mobile;
    if (info && isNewerVersion(currentVersion, info.version)) {
      const result: UpdateCheckResult = {
        available: true,
        currentVersion,
        version: info.version,
        url: info.url,
        notes: info.notes,
      };
      const bytes = readApkBytes(info.bytes);
      if (bytes !== undefined) {
        result.bytes = bytes;
      }
      return result;
    }
    return { available: false, currentVersion };
  } catch (error) {
    const message =
      error instanceof Error
        ? error.message
        : '更新情報の取得に失敗しました';
    console.warn('[update-service] checkForUpdate failed:', message);
    return { available: false, currentVersion, error: message };
  }
}

export function showUpdateAlert(result: UpdateCheckResult): void {
  if (!result.available || !result.version || !result.url) return;
  const bytes = readApkBytes(result.bytes);
  const sizeMessage =
    Platform.OS === 'android' && bytes !== undefined
      ? `\n約 ${Math.ceil(bytes / 1_000_000)} MB`
      : '';
  const versionMessage = `v${result.currentVersion} → v${result.version}${sizeMessage}`;
  const message = result.notes
    ? `${versionMessage}\n\n${result.notes}`
    : versionMessage;

  Alert.alert('アプリの更新があります', message, [
    { text: '後で', style: 'cancel' },
    {
      text: '更新する',
      onPress: async () => {
        try {
          if (Platform.OS === 'android') {
            await installApk(result.url!);
          } else {
            await Linking.openURL(result.url!);
          }
        } catch (error) {
          const reason =
            error instanceof Error ? error.message : String(error);
          console.warn('[update-service] APK download/install failed:', reason);
          const messageText = `更新の開始に失敗しました。\n\n理由: ${reason}\n\nブラウザから直接ダウンロードできます。`;
          Alert.alert('ダウンロードに失敗', messageText, [
            { text: 'キャンセル', style: 'cancel' },
            {
              text: 'ブラウザで開く',
              onPress: () => {
                void Linking.openURL(result.url!);
              },
            },
          ]);
        }
      },
    },
  ]);
}
