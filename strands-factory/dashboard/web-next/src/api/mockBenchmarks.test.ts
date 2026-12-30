import { describe, expect, it } from "vitest";
import { MockBenchmarks, MOCK_BENCH_REPO } from "./mockBenchmarks";

describe("MockBenchmarks", () => {
  it("creates versions that move to ready one read at a time, and re-capture makes v2", () => {
    const m = new MockBenchmarks();
    const [created] = m.create([{ repo: MOCK_BENCH_REPO, pr_number: 42 }]);
    expect(created).toEqual({ task_id: "bench-example-org-example-repo-pr42", version: 1, status: "queued" });
    const statuses = [1, 2, 3].map(() => m.list().items.find((t) => t.task_id === created.task_id)!.latest!.status);
    expect(statuses).toEqual(["capturing", "validating", "ready"]);
    expect(m.create([{ repo: MOCK_BENCH_REPO, pr_number: 42 }])[0].version).toBe(2);
    expect(m.get(created.task_id).versions.map((v) => v.version)).toEqual([2, 1]);
  });

  it("archives (hidden unless asked) and restores", () => {
    const m = new MockBenchmarks();
    const id = m.list().items[0].task_id;
    m.archive(id);
    expect(m.list().items.some((t) => t.task_id === id)).toBe(false);
    expect(m.list({ archived: true }).items.some((t) => t.task_id === id)).toBe(true);
    m.restore(id);
    expect(m.list().items.some((t) => t.task_id === id)).toBe(true);
  });

  it("refuses non-admins with 403", () => {
    const m = new MockBenchmarks();
    m.isAdmin = false;
    expect(() => m.create([{ repo: MOCK_BENCH_REPO, pr_number: 1 }])).toThrow(expect.objectContaining({ status: 403 }));
  });
});
