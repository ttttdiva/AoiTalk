import { describe, expect, it } from "vitest";

import { isClosedTaskStatus, normalizeTaskStatus } from "./task-status";

describe("normalizeTaskStatus", () => {
  it("stores every spelling of a finished Task as closed", () => {
    for (const spelling of ["done", "completed", "Complete", " finished ", "closed"]) {
      expect(normalizeTaskStatus(spelling)).toBe("closed");
      expect(isClosedTaskStatus(spelling)).toBe(true);
    }
  });

  it("keeps the other statuses as they are", () => {
    for (const status of ["open", "in_progress", "on_hold", "review", "todo"]) {
      expect(normalizeTaskStatus(status)).toBe(status);
    }
    expect(normalizeTaskStatus(null)).toBe("");
  });
});
