// @vitest-environment jsdom
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { InspectorFallback, fallbackRolesSummary, useIndividualRoutes } from "./inspector-fallback";
const { list, revisions } = vi.hoisted(() => ({ list: vi.fn(), revisions: vi.fn() }));
vi.mock("@/lib/agents-api", () => ({ agentApi: { list, revisions } }));
it("開いた後だけ取得し、開閉と再マウントでは共有、再確認では再取得する", async () => {
  list.mockResolvedValue({ agents: [{ id: "a", state: "active" }, { id: "b", state: "active" }] });
  revisions.mockResolvedValue({ revisions: [{ version: 1, model_overrides: {} }] });
  const hook = renderHook(({ active }) => useIndividualRoutes(active), { initialProps: { active: false } });
  expect(list).not.toHaveBeenCalled();
  hook.rerender({ active: true });
  await waitFor(() => expect(hook.result.current.rows).toEqual([]));
  expect(list).toHaveBeenCalledTimes(1); expect(revisions).toHaveBeenCalledTimes(2);
  expect(revisions).toHaveBeenCalledWith("a", 1); expect(revisions).toHaveBeenCalledWith("b", 1);
  hook.rerender({ active: false }); hook.rerender({ active: true }); hook.unmount();
  const next = renderHook(() => useIndividualRoutes(true));
  await waitFor(() => expect(next.result.current.rows).toEqual([]));
  expect(list).toHaveBeenCalledTimes(1); expect(revisions).toHaveBeenCalledTimes(2);
  act(() => next.result.current.refresh());
  await waitFor(() => expect(revisions).toHaveBeenCalledTimes(4));
  expect(list).toHaveBeenCalledTimes(2);
});


it("用途別の予備に会話タイトルを表示し、設定時だけ要約に加える", () => {
  render(<InspectorFallback kind="roles" catalog={null} roles={{}} individual={{ rows: [], error: "" }} onRolesChange={() => {}} />);
  expect(screen.getByRole("region", { name: "会話タイトルの予備" })).toBeTruthy();
  expect(screen.getByText("その会話で答えたモデルで作ります。")).toBeTruthy();
  expect(fallbackRolesSummary({})).toBe("コード・レビュー・調査・要約：会話と同じ");
  expect(fallbackRolesSummary({ title: { routes: [{ kind: "llm", provider: "ollama", model: "m" }] } })).toContain("会話タイトル 1 件");
});
