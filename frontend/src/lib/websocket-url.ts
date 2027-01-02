import { withBasePath } from "@/lib/base-path";

function resolveWebSocketAuthority(): string {
  const isHttps = window.location.protocol === "https:";
  const configuredPort = process.env.NEXT_PUBLIC_AOITALK_WS_PORT?.trim();
  return isHttps
    ? window.location.host
    : configuredPort
      ? `${window.location.hostname}:${configuredPort}`
      : `${window.location.hostname}:3000`;
}

function resolveWebSocketProtocol(): "wss:" | "ws:" {
  return window.location.protocol === "https:" ? "wss:" : "ws:";
}

export function buildPcBridgeServerUrl(): string {
  const isHttps = window.location.protocol === "https:";
  // Direct HTTP connects to FastAPI's root-mounted, bearer-authenticated
  // Bridge route. Only the public HTTPS gateway uses the browser's mount.
  const path = isHttps ? withBasePath("/").replace(/\/$/u, "") : "";
  return `${isHttps ? "https:" : "http:"}//${resolveWebSocketAuthority()}${path}`;
}

export function buildWebSocketUrl(sessionId: string, resume?: { epoch: string; seq: number }): string {
  const protocol = resolveWebSocketProtocol();
  const authority = resolveWebSocketAuthority();
  const path = withBasePath("/ws");
  const query = `session_id=${encodeURIComponent(sessionId)}` +
    (resume ? `&resume_epoch=${encodeURIComponent(resume.epoch)}&resume_seq=${resume.seq}` : "");
  return `${protocol}//${authority}${path}?${query}`;
}

export function buildPlayWebSocketUrl(sessionId: string): string {
  const protocol = resolveWebSocketProtocol();
  const authority = resolveWebSocketAuthority();
  const path = withBasePath(`/ws/play/${encodeURIComponent(sessionId)}`);
  return `${protocol}//${authority}${path}`;
}
