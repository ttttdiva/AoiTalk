// @vitest-environment jsdom
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { AgentMapList } from "./agent-map-list";
import type { MapLane } from "./agent-map-layout";
import type { RosterItem } from "./agent-map-roster";

const ready = { key: "ready" as const, tone: "ready" as const, word: "使える" };
it("一覧を設計順に並べ、要対応・工程・担当を同じ選択操作に渡す", () => {
  const select = vi.fn(); const showMap = vi.fn();
  const lane: MapLane = { role: "plan", label: "計画", uses: "設計・統括", cells: [{ tier: "standard", uses: "設計・統括", warning: false, emptyText: "", routes: [{ executor: "codex", label: "Codex", model: "GPT-6.1 Terra（中）", state: ready, blocked: false }, { executor: "openai", label: "OpenAI API", model: "GPT-5.6 Sol（高）", state: ready, blocked: false, reserve: true }] }] };
  const item: RosterItem = { id: "muse", label: "Muse", kind: "Web サービス", group: "app", state: { key: "signin", word: "要サインイン", tone: "attn", why: "サインインが切れています。" }, badges: [], attention: true, idle: false, quota: { percent: null, label: "残量は未取得", estimated: false } };
  const { container } = render(<AgentMapList lanes={[lane]} items={[item]} entries={{ chat: { model: "Nemotron", sub: "", state: ready }, task: { enabled: true, detail: "同時 3 · やり直し 2 回", approval: "" } }} specialty={{ members: [], paidFallback: false, usable: false, agents: "" }} fallbackRoles="会話と同じ" individualCount={46} compare={false} tierLabel="標準" narrow onSelect={select} onShowMap={showMap} />);
  expect(Array.from(container.querySelectorAll(".lv-sec > h4"), el => el.textContent)).toEqual(["要対応 1", "入口", "工程（標準）", "成人向け（NSFW）チーム", "担当（契約）", "候補が尽きたとき"]);
  expect(screen.getByText("サインインが切れています。")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "計画・標準の 1 番目、Codex、GPT-6.1 Terra（中）、使える" }));
  expect(select).toHaveBeenLastCalledWith({ type: "route", role: "plan", tier: "standard", index: 0 });
  expect(screen.getByRole("button", { name: "計画・標準の 2 番目、OpenAI API、GPT-5.6 Sol（高）、使える、予備の段" })).toHaveClass("grp");
  expect(container.querySelector(".lv-head")).toHaveTextContent("設計・統括");
  expect(screen.getByText(/DeepInfra（従量課金）を最後の予備に使わない/)).toBeInTheDocument();
  fireEvent.click(container.querySelector(".lv-head")!);
  expect(select).toHaveBeenLastCalledWith({ type: "lane", role: "plan" });
  fireEvent.click(screen.getByText("担当ごとの経路（46）"));
  expect(select).toHaveBeenLastCalledWith({ type: "fallback", id: "agents" });
  fireEvent.click(screen.getByRole("button", { name: "図を縮小して見る" }));
  expect(showMap).toHaveBeenCalled();
});
