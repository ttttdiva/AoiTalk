import { expect, it, vi } from "vitest";
import { personaWorkspaceApi } from "./persona-workspace-api";
const mock = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock("./agents-api", () => ({ agentRequest: mock.request }));
it("rejects an incomplete team response", async () => {
  mock.request.mockResolvedValue({});
  await expect(personaWorkspaceApi.team("project")).rejects.toThrow("担当Agentと仕事の応答");
});
