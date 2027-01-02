const POSTGRES_SCHEMA_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

/**
 * postgres.js の `connection` オプション（接続開始時に PostgreSQL へ渡す startup parameters）。
 *
 * `jit=off` は Python 側（src/memory/database.py の asyncpg server_settings）と同じ方針。
 * PostgreSQL の JIT は短いクエリでもコンパイル分の遅延を生むため、アプリの全接続で無効にする。
 * 接続ごとの startup parameter なので、プール内の全接続とトランザクションに効く。
 * 検索パス隔離（POSTGRES_SCHEMA）は別の startup parameter（`options`）で渡し、互いに上書きしない。
 */
export function getPostgresConnectionParameters(
  env: Record<string, string | undefined> = process.env,
): Record<string, string> {
  const parameters: Record<string, string> = { jit: "off" };

  const configuredSchema = env.POSTGRES_SCHEMA?.trim() || "";
  if (!configuredSchema || configuredSchema.toLowerCase() === "public") {
    return parameters;
  }
  if (!POSTGRES_SCHEMA_RE.test(configuredSchema)) {
    throw new Error(
      "POSTGRES_SCHEMA must be a simple PostgreSQL identifier",
    );
  }
  parameters.options = `-c search_path=${configuredSchema}`;
  return parameters;
}
