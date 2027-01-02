/** PCサーバーの起動・停止の日本語表示。 */

import type { ServerPowerRoute, ServerPowerState } from "./types";

export const SERVER_POWER_STATE_LABELS: Record<ServerPowerState, string> = {
  running: "稼働中",
  starting: "起動中",
  stopping: "停止処理中",
  stopped: "停止中",
  error: "エラー",
};

export const SERVER_POWER_ROUTE_LABELS: Record<ServerPowerRoute, string> = {
  lan: "自宅LAN",
  external: "外部回線（公開ポータル）",
};

const LOGS = "PC のログを確認してください。";

const MESSAGES: Record<string, string> = {
  lan_not_paired: "自宅LANの登録がありません。AoiTalk の稼働中にこの画面を開くと登録します。",
  lan_unreachable: "自宅LANの電源エージェントに接続できません。同じ Wi-Fi につないでいるか、PC の電源エージェントが起動しているか確認してください。",
  agent_unverified: "応答の署名を確認できませんでした。別の機器が応答している可能性があります。自宅LANの登録を更新してください。",
  agent_protocol_error: "電源エージェントの応答を解釈できません。PC の AoiTalk を更新してください。",
  signature_invalid: "登録した鍵が PC と一致しません。AoiTalk の稼働中に自宅LANの登録を更新してください。",
  signature_required: "電源エージェントが署名を受け付けませんでした。自宅LANの登録を更新してください。",
  not_paired: "PC の電源エージェントに鍵がありません。PC で登録スクリプトを実行してください。",
  clock_skew: "端末と PC の時刻がずれています。両方の日時の自動設定を確認してください。",
  replayed: "要求が重複として拒否されました。もう一度操作してください。",
  forbidden: "電源エージェントが宅内以外からの要求を拒否しました。",
  internal_error: `電源エージェントで操作に失敗しました。${LOGS}`,
  gateway_unreachable: "公開ポータル（Gateway）に接続できません。通信状態と PC の Gateway を確認してください。",
  gateway_error: "公開ポータル（Gateway）の応答を確認できません。しばらくして再試行してください。",
  gateway_reauth_required: "公開ポータルの認証が必要です。「ポータル認証」を実行してください。",
  gateway_auth_retry: "ポータル認証を更新しました。もう一度操作してください。",
  identity_unverified: "公開ポータルの接続先が登録中のサーバーと一致するか確認できません。接続設定の「接続先を確認」を実行してください。",
  login_required: "停止には AoiTalk へのログインが必要です。",
  admin_required: "この操作には管理者アカウントが必要です。",
  server_outdated: "PC の AoiTalk がこの機能に対応していません。AoiTalk を更新してください。",
  server_unhealthy: "AoiTalk の応答を確認できないため停止しませんでした。",
  server_restarted: "停止の途中で AoiTalk が再び起動されました。状態を確認してください。",
  operation_busy: "処理中の作業があるため停止しませんでした。完了してから再試行してください。",
  busy_state_unknown: "処理中の作業が無いことを確認できないため停止しませんでした。",
  boot_mismatch: "AoiTalk が再起動されたため停止しませんでした。状態を確認して再試行してください。",
  operation_conflict: "別の停止操作を受け付けています。状態を確認してください。",
  shutdown_unavailable: "この起動方法の AoiTalk はアプリからの停止に対応していません。PC で終了してください。",
  stop_rejected: "停止の依頼が受け付けられませんでした。状態を確認してください。",
  stop_not_authorized: "PC 側で停止の依頼が認められませんでした。AoiTalk と電源エージェントを更新してください。",
  stop_unconfirmed: "停止の依頼を確認できませんでした。状態を更新して確認してください。",
  stop_unverified: "停止は受け付けられましたが、完了を確認できていません。自動接続は止めたままです。しばらくして状態を更新してください。",
  stop_timeout: "停止が時間内に完了しませんでした。PC で状態を確認してください。",
  start_in_progress: "起動処理中は停止できません。起動の完了を待ってください。",
  stop_in_progress: "停止処理中です。完了を待ってください。",
  port_in_use: "AoiTalk のポートを応答しないプロセスが使っています。二重起動を避けるため起動しません。PC で確認してください。",
  port_conflict: "Gateway がポートの競合を記録しています。停止中なら「起動」で再確認されます。",
  unresponsive: `AoiTalk のプロセスが応答しません。${LOGS}`,
  start_failed: `AoiTalk を起動できませんでした。${LOGS}`,
  start_rejected: `起動の依頼が受け付けられませんでした。${LOGS}`,
  start_command_failed: `起動コマンドを実行できませんでした。${LOGS}`,
  previous_instance_exiting: "前の AoiTalk の終了を待っています。少し待ってから再試行してください。",
  startup_failed: `AoiTalk を起動できませんでした。${LOGS}`,
  startup_timeout: "起動に時間がかかっています。しばらく待ってから状態を更新してください。",
  service_not_ready: "起動に時間がかかっています。しばらく待ってから状態を更新してください。",
  start_timeout: "起動が時間内に完了しませんでした。状態を更新して確認してください。",
  caddy_start_failed: "PC の Gateway を起動できませんでした。PC の Gateway を確認してください。",
  caddy_start_timeout: "PC の Gateway の起動に時間がかかっています。少し待ってから再試行してください。",
  caddy_start_cooldown: "起動要求が続いたため待機中です。少し待ってから再試行してください。",
  wake_overloaded: "Gateway が混み合っています。少し待ってから再試行してください。",
  wake_replay_unavailable: "Gateway が起動要求を一時的に受け付けられません。少し待ってから再試行してください。",
  activation_required: "Gateway の起動権限が使えません。PC の Gateway 設定を確認してください。",
  activation_unavailable: "Gateway の起動権限が使えません。PC の Gateway 設定を確認してください。",
  runtime_unavailable: "Gateway が AoiTalk の起動制御を利用できません。PC の Gateway を確認してください。",
  pc_agent_disabled: "PC の電源エージェントが未設定です。PC で scripts\\Register-AoiTalkPowerAgent.ps1 を一度実行してください。",
  lan_address_unknown: "PC の宅内 IP アドレスを特定できません。PC の電源エージェント設定を確認してください。",
  config_invalid: "接続先または PC の電源制御の設定が正しくありません。",
  pairing_invalid: "PC から受け取った自宅LANの登録内容が正しくありません。",
};

const BUSY_LABELS: Record<string, string> = {
  conversation_dispatch: "会話の送信",
  conversation_generation: "会話の応答生成",
  conversation_late_finalize: "会話の保存",
  admin_restart_chat_active: "実行中の会話",
  db_chat_dispatch: "会話の実行待ち",
  agent_work_non_preemptible: "中断できないエージェント処理（外部送信・書き込みなど）",
  gpu_admission_active: "GPU モデルの利用",
};

export function describeBusyReasons(reasons: readonly string[]): string {
  return [...new Set(reasons.map((reason) => BUSY_LABELS[reason] ?? "実行中の処理"))].join("、");
}

export function describeServerPowerCode(code: string, busyReasons: readonly string[] = []): string {
  const message = MESSAGES[code] ?? `操作に失敗しました（${code}）。状態を更新して確認してください。`;
  return busyReasons.length ? `${message}\n処理中: ${describeBusyReasons(busyReasons)}` : message;
}

export function describeServerPowerError(error: unknown): string {
  const value = error as { name?: unknown; code?: unknown; busyReasons?: unknown } | null;
  if (value?.name === "ServerPowerError" && typeof value.code === "string") {
    return describeServerPowerCode(
      value.code,
      Array.isArray(value.busyReasons) ? (value.busyReasons as string[]) : [],
    );
  }
  if (value?.code === "gateway_reauth_required") return MESSAGES.gateway_reauth_required;
  if (error instanceof Error && error.message) return error.message;
  return "操作に失敗しました。状態を更新して確認してください。";
}
