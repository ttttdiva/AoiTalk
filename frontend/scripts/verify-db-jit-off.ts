/**
 * Verify that every connection of the Next.js application's PostgreSQL pool
 * runs with JIT disabled.
 *
 * It imports the same pool the server uses (src/db/index.ts), opens several
 * connections at once (plus a transaction) and reads the effective `jit`
 * setting of each with SHOW / SELECT only.  Nothing is written.  The
 * `pg_settings.source` of `jit` must be `client`: that is the startup
 * parameter sent by src/db/connection-options.ts, not a server default.
 *
 * The connection comes from DATABASE_URL or POSTGRES_* (process environment,
 * then `.env` / `.env.local` in the working directory and its parent).
 *
 * Usage:
 *   npm --prefix frontend run db:verify-jit
 */

import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

function loadEnvFiles() {
  for (const directory of [process.cwd(), resolve(process.cwd(), "..")]) {
    for (const fileName of [".env", ".env.local"]) {
      const filePath = resolve(directory, fileName);
      if (!existsSync(filePath)) continue;
      for (const line of readFileSync(filePath, "utf8").split(/\r?\n/)) {
        const trimmed = line.trim();
        if (!trimmed || trimmed.startsWith("#") || !trimmed.includes("=")) continue;
        const index = trimmed.indexOf("=");
        const key = trimmed.slice(0, index).trim();
        let value = trimmed.slice(index + 1).trim();
        if (
          (value.startsWith('"') && value.endsWith('"'))
          || (value.startsWith("'") && value.endsWith("'"))
        ) {
          value = value.slice(1, -1);
        }
        if (key && process.env[key] === undefined) process.env[key] = value;
      }
    }
  }
}

type Observation = {
  where: string;
  pid: number;
  jit: string;
  source: string;
};

async function main() {
  loadEnvFiles();
  // Imported after env loading: the pool reads the environment at import time.
  const { db } = await import("../src/db/index");
  const { sql } = await import("drizzle-orm");
  const client = (db as unknown as { $client: { end: (o?: { timeout?: number }) => Promise<void> } })
    .$client;

  const observe = async (
    runner: Pick<typeof db, "execute">,
    where: string,
  ): Promise<Observation> => {
    // pg_sleep keeps each connection busy so concurrent calls use distinct ones.
    const rows = (await runner.execute(sql`
      select pg_backend_pid() as pid,
             current_setting('jit') as jit,
             (select source from pg_settings where name = 'jit') as source,
             pg_sleep(0.3)::text as _
    `)) as unknown as Array<{ pid: number; jit: string; source: string }>;
    const row = rows[0];
    return { where, pid: Number(row.pid), jit: row.jit, source: row.source };
  };

  const observations: Observation[] = [];
  try {
    const shown = (await db.execute(sql`show jit`)) as unknown as Array<{ jit: string }>;
    console.log(`SHOW jit -> ${shown[0].jit}`);

    observations.push(
      ...(await Promise.all(
        Array.from({ length: 8 }, (_, i) => observe(db, `pool#${i + 1}`)),
      )),
    );
    observations.push(await db.transaction((tx) => observe(tx, "transaction")));
  } finally {
    await client.end({ timeout: 5 });
  }

  const distinctConnections = new Set(observations.map((o) => o.pid)).size;
  for (const o of observations) {
    console.log(`${o.where}: pid=${o.pid} jit=${o.jit} source=${o.source}`);
  }
  console.log(`connections observed: ${distinctConnections}`);

  const bad = observations.filter((o) => o.jit !== "off" || o.source !== "client");
  if (bad.length > 0 || distinctConnections < 2) {
    console.error(
      `FAIL: jit is not off on every connection (bad=${bad.length}, distinct=${distinctConnections})`,
    );
    process.exit(1);
  }
  console.log("PASS: jit=off (source=client) on every observed connection");
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : error);
  process.exit(1);
});
