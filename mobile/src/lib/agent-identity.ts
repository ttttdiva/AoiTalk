import { getConfiguredApiServerFingerprint } from "./api-client";
import { readAuthActor } from "./auth";

export async function agentIdentity(): Promise<string> {
  const server = await getConfiguredApiServerFingerprint();
  const { readable, actor } = await readAuthActor();
  if (!readable || !actor || actor.serverFingerprint !== server) throw new Error("identity unavailable");
  return JSON.stringify([server, actor.user_id, actor.role]);
}

