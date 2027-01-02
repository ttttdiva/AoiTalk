import { describe, expect, it } from "vitest";
import { agentDisambiguation, readableAgentName } from "./agent-display";

describe("agentDisambiguation", () => {
  it("keeps unique names and tells same-name Agents apart by the first kind of information that differs", () => {
    const labels = agentDisambiguation([
      { id: "a1", display_name: "Aoi", job_title: "司令塔" },
      { id: "a2", display_name: "Aoi", job_title: "調査" },
      { id: "b1", display_name: "AoiDots" },
    ]);
    expect(labels.get("a1")).toBe("Aoi（司令塔）");
    expect(labels.get("a2")).toBe("Aoi（調査）");
    expect(labels.get("b1")).toBe("AoiDots");
  });

  it("falls through space, default flag and created date; the id fragment comes last", () => {
    const bySpace = agentDisambiguation([
      { id: "x-0001", display_name: "Aoi", space_name: "Sigoto" },
      { id: "x-0002", display_name: "Aoi", space_name: "Home" },
    ]);
    expect(bySpace.get("x-0001")).toBe("Aoi（Sigoto）");
    const byDate = agentDisambiguation([
      { id: "x-0001", display_name: "Aoi", created_at: "2026-11-01T12:00:00" },
      { id: "x-0002", display_name: "Aoi", created_at: "2026-11-02T12:00:00" },
    ]);
    expect(byDate.get("x-0001")).toBe("Aoi（2026/11/01）");
    const byId = agentDisambiguation([
      { id: "x-0001", display_name: "Aoi", created_at: "2026-11-02T01:00:00" },
      { id: "x-0002", display_name: "Aoi", created_at: "2026-11-02T02:00:00" },
    ]);
    expect(byId.get("x-0001")).toBe("Aoi（0001）");
    expect(byId.get("x-0002")).toBe("Aoi（0002）");
  });

  it("reads a trailing effort as （推論の強さ …）", () => {
    expect(readableAgentName("CLI gemini-3.8-flash-medium")).toBe("CLI gemini-3.8-flash（推論の強さ medium）");
    expect(readableAgentName("Aoi")).toBe("Aoi");
  });
});
