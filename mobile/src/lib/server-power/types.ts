/** 自宅PCの AoiTalk サーバーの起動・停止で共有する型。 */

export type ServerPowerRoute = "lan" | "external";
export type ServerPowerRoutePreference = "auto" | ServerPowerRoute;
export type ServerPowerState = "running" | "starting" | "stopping" | "stopped" | "error";

export interface ServerPowerStatus {
  route: ServerPowerRoute;
  state: ServerPowerState;
  /** PC・Gateway が返す固定の理由コード。 */
  errorCode: string | null;
  bootId: string | null;
}

export interface ServerPowerRouteClient {
  readonly route: ServerPowerRoute;
  /** 状態の読取だけを行う。停止中のサーバーを起動しない。 */
  status(signal?: AbortSignal): Promise<ServerPowerStatus>;
  /** 停止中なら起動を依頼する。受付後の状態を返す。拒否は ServerPowerError。 */
  start(signal?: AbortSignal): Promise<ServerPowerStatus>;
  /** 通常終了を依頼する。受付は `stopping`。処理中などの拒否は ServerPowerError。 */
  stop(signal?: AbortSignal): Promise<ServerPowerStatus>;
}

export interface ServerPowerErrorOptions {
  busyReasons?: readonly string[];
  /** 操作の依頼が PC に届いたかどうか分からない（通信断・時間切れ）。 */
  ambiguous?: boolean;
  cause?: unknown;
}

export class ServerPowerError extends Error {
  readonly code: string;
  readonly busyReasons: string[];
  readonly ambiguous: boolean;
  readonly cause: unknown;

  constructor(code: string, options: ServerPowerErrorOptions = {}) {
    super(code);
    this.name = "ServerPowerError";
    this.code = code;
    this.busyReasons = [...(options.busyReasons ?? [])];
    this.ambiguous = options.ambiguous === true;
    this.cause = options.cause;
  }
}

export function isServerPowerError(error: unknown): error is ServerPowerError {
  return error instanceof Error && error.name === "ServerPowerError";
}
