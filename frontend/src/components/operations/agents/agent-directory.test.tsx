// @vitest-environment jsdom

import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { AgentDirectory } from "./agent-directory";
import type { AgentRecord } from "@/lib/agents-api";

const agents: AgentRecord[] = [
  { id: "agent-a", slug: "research", display_name: "調査担当", state: "active" },
  { id: "agent-b", slug: "supplies", display_name: "備品担当", state: "draft" },
];
const projections = [{ id: "agent-a", job_title: "資料整理" }];
const props = { agents, projections, selected: "agent-a", loading: false, failed: false, onSelect: vi.fn() };

describe("エージェント一覧での検索と選択", () => {
  it("同じ名前の Agent は共通の関数で見分けの手がかり（ここでは slug）を添える", () => {
    const same: AgentRecord[] = [
      { id: "a1", slug: "aoi-main", display_name: "Aoi", state: "active", is_default_chat_agent: true },
      { id: "a2", slug: "aoi-dev", display_name: "Aoi", state: "active" },
      { id: "b1", slug: "solo", display_name: "単独", state: "active" },
    ];
    render(<AgentDirectory {...props} agents={same} projections={[]} />);
    expect(screen.getByText("aoi-main")).toBeVisible();
    expect(screen.getByText("aoi-dev")).toBeVisible();
    expect(screen.queryByText("solo")).toBeNull();
  });

  it("only shows a role when it adds information beyond the normalized name", () => {
    const duplicateAgents: AgentRecord[] = [
      { ...agents[0], display_name: "SNS共有調査担当" },
      { ...agents[1], display_name: "ＯＦＦＢＹ１ ブランド担当" },
      { ...agents[0], id: "agent-c" },
      { ...agents[1], id: "agent-d" },
    ];
    render(<AgentDirectory {...props} agents={duplicateAgents} projections={[
      { id: "agent-a", job_title: "SNS共有調査担当" },
      { id: "agent-b", job_title: " offby1 ブランド担当 " },
      { id: "agent-c", job_title: "資料整理" },
    ]} />);
    const rows = within(screen.getByRole("region", { name: "Agentの検索結果" })).getAllByRole("button");
    expect(within(rows[0]).getAllByText("SNS共有調査担当")).toHaveLength(2);
    expect(rows[0].querySelector(".text-muted-foreground")).toBeNull();
    expect(within(rows[1]).queryByText("offby1 ブランド担当")).toBeNull();
    expect(within(rows[2]).getByText("資料整理")).toBeVisible();
    expect(screen.queryByText("役割未設定")).toBeNull();
  });

  it("searches normalized names, roles, slugs and IDs without changing selection", async () => {
    const user = userEvent.setup();
    render(<AgentDirectory {...props} />);
    const search = screen.getByRole("searchbox", { name: "Agentを検索" });
    const results = screen.getByRole("region", { name: "Agentの検索結果" });
    for (const term of ["調査", "資料整理", "ＲＥＳＥＡＲＣＨ", "agent-a"]) {
      await user.clear(search); await user.type(search, term);
      expect(within(results).getAllByRole("button")).toHaveLength(1);
      expect(within(results).getByRole("button", { pressed: true })).toHaveTextContent("調査担当");
    }
    await user.clear(search); await user.type(search, "見つからない");
    expect(screen.getByText("一致するAgentはありません。")).toBeVisible();
    expect(props.onSelect).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "検索をクリア" }));
    expect(within(results).getAllByRole("button")).toHaveLength(2);
    expect(within(results).getByRole("button", { pressed: true })).toHaveTextContent("調査担当");
  });

  it("restores the browse position after clearing a search", () => {
    render(<AgentDirectory {...props} />);
    const results = screen.getByRole("region", { name: "Agentの検索結果" });
    results.scrollTop = 640;
    fireEvent.scroll(results);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "備品" } });
    results.scrollTop = 0;
    fireEvent.scroll(results);
    fireEvent.click(screen.getByRole("button", { name: "検索をクリア" }));
    expect(results.scrollTop).toBe(640);
  });

  it("keeps search, selection and browsing position while the gallery is hidden", () => {
    const { rerender } = render(<AgentDirectory {...props} />);
    const results = screen.getByRole("region", { name: "Agentの検索結果" });
    const search = screen.getByRole("searchbox");
    let visible = true;
    Object.defineProperty(results, "clientHeight", { get: () => visible ? 400 : 0 });
    results.scrollTop = 640; fireEvent.scroll(results);
    fireEvent.change(search, { target: { value: "調査" } });
    visible = false;
    rerender(<AgentDirectory {...props} visible={false} />);
    results.scrollTop = 0; fireEvent.scroll(results);
    visible = true;
    rerender(<AgentDirectory {...props} visible />);
    expect(screen.getByRole("searchbox")).toBe(search);
    expect(search).toHaveValue("調査");
    expect(results.scrollTop).toBe(640);
    expect(within(results).getByRole("button", { pressed: true })).toHaveTextContent("調査担当");
  });

  it("hides only retired agents by default and preserves search and selection across the toggle and return", async () => {
    const user = userEvent.setup();
    const onShowDetail = vi.fn();
    const extra: AgentRecord[] = [
      { id: "agent-c", slug: "qa-gateway", display_name: "QA Gateway", state: "retired" },
      { id: "agent-d", slug: "root", display_name: "Root", state: "paused" },
    ];
    const all = [...agents, ...extra];
    const { rerender } = render(<AgentDirectory {...props} agents={all} selected="agent-c" onShowDetail={onShowDetail} />);
    expect(screen.queryByText("QA Gateway")).toBeNull();
    expect(screen.getAllByText("Root")[0]).toBeVisible();
    expect(screen.getAllByText("備品担当")[0]).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent("表示 3 / 全 4件（退役済み 1件）");
    await user.click(screen.getByRole("button", { name: "選択中の詳細へ" }));
    expect(onShowDetail).toHaveBeenCalledOnce();
    const search = screen.getByRole("searchbox");
    await user.type(search, "ＱＡ");
    expect(screen.queryByText("QA Gateway")).toBeNull();
    const toggle = screen.getByRole("checkbox", { name: "退役済みも表示" });
    await user.click(toggle);
    expect(screen.getByRole("button", { pressed: true })).toHaveTextContent("QA Gateway");
    rerender(<AgentDirectory {...props} agents={all} selected="agent-c" onShowDetail={onShowDetail} visible={false} />);
    rerender(<AgentDirectory {...props} agents={all} selected="agent-c" onShowDetail={onShowDetail} visible />);
    expect(search).toHaveValue("ＱＡ");
    expect(screen.getByRole("button", { pressed: true })).toHaveFocus();
    await user.click(toggle);
    expect(screen.queryByText("QA Gateway")).toBeNull();
    expect(search).toHaveValue("ＱＡ");
  });

  it("distinguishes loading, an empty directory, failure and an empty search", () => {
    const { rerender } = render(<AgentDirectory {...props} agents={[]} loading />);
    expect(screen.getByText("Agentを読み込み中…")).toBeVisible();
    expect(screen.queryByText("Agentはまだ登録されていません。")).toBeNull();
    rerender(<AgentDirectory {...props} agents={[]} failed />);
    expect(screen.queryByText("Agentはまだ登録されていません。")).toBeNull();
    rerender(<AgentDirectory {...props} agents={[]} />);
    expect(screen.getByText("Agentはまだ登録されていません。")).toBeVisible();
  });
});
