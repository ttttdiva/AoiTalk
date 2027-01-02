import { redirect } from "next/navigation";

/** `/settings/agent-map` is the short address of Agent Map (the page lives at /settings/agent-composition). */
export default async function AgentMapRedirect({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(await searchParams)) for (const item of [value].flat()) if (item !== undefined) params.append(key, item);
  const query = params.toString();
  redirect(`/settings/agent-composition${query ? `?${query}` : ""}`);
}
