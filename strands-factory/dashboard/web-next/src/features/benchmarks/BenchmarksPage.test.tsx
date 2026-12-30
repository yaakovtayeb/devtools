import { renderToString } from "react-dom/server";
import { MantineProvider } from "@mantine/core";
import { describe, expect, it } from "vitest";
import type { BenchTaskSummary } from "../../api/types";
import { BenchmarksTable, CandidatesTable, RunsTable } from "./BenchmarksPage";
import { buildCreateItems, MakeBenchmarksForm, notesError } from "./MakeBenchmarksDialog";
import type { CandidateRow } from "./data";

const row = (over: Partial<CandidateRow> = {}): CandidateRow => ({
  key: "yaakovtayeb/ViMax#11",
  repo: "yaakovtayeb/ViMax",
  number: 11,
  title: "SageMaker image generator",
  url: "https://github.com/yaakovtayeb/ViMax/pull/11",
  author: "bot",
  mergedAt: "2026-12-20T09:00:00Z",
  issue: { repo: "yaakovtayeb/ViMax", number: 10 },
  testFiles: 2,
  sourceFiles: 1,
  filesTruncated: false,
  reason: null,
  ...over,
});

const docs = row({ key: "yaakovtayeb/ViMax#9", number: 9, title: "Docs", reason: "no test changes", issue: null });

const render = (node: React.ReactNode) => renderToString(<MantineProvider>{node}</MantineProvider>);
const noop = () => {};

describe("CandidatesTable", () => {
  it("lets admins select eligible rows only and shows the reason chip on the rest", () => {
    const html = render(
      <CandidatesTable rows={[row(), docs]} selected={new Set()} onToggle={noop} captured={new Map()} isAdmin onRecapture={noop} />,
    );
    expect(html).toContain('aria-label="Select yaakovtayeb/ViMax#11"');
    expect(html).toContain("no test changes");
    expect(html).toContain("eligible");
    // The docs-only row's checkbox is disabled; the eligible one is not.
    const boxes = [...html.matchAll(/<input[^>]*aria-label="Select ([^"]+)"[^>]*>/g)].map((m) => [m[1], m[0].includes("disabled")]);
    expect(boxes).toEqual([
      ["yaakovtayeb/ViMax#11", false],
      ["yaakovtayeb/ViMax#9", true],
    ]);
  });

  it("hides selection from non-admins", () => {
    const html = render(<CandidatesTable rows={[row()]} selected={new Set()} onToggle={noop} captured={new Map()} isAdmin={false} onRecapture={noop} />);
    expect(html).not.toContain("Select yaakovtayeb");
  });

  it("shows an already captured PR's version and offers Re-capture instead of a checkbox", () => {
    const task: BenchTaskSummary = {
      task_id: "bench-yaakovtayeb-vimax-pr11",
      repo: "yaakovtayeb/ViMax",
      pr_number: 11,
      latest_version: 2,
      created_at: "2026-12-29T00:00:00Z",
      latest: { task_id: "bench-yaakovtayeb-vimax-pr11", version: 2, repo: "yaakovtayeb/ViMax", pr_number: 11, status: "ready", created_at: "2026-12-29T00:00:00Z" },
    };
    const html = render(
      <CandidatesTable rows={[row()]} selected={new Set()} onToggle={noop} captured={new Map([[task.task_id, task]])} isAdmin onRecapture={noop} />,
    );
    expect(html).toContain("v<!-- -->2");
    expect(html).toContain("Re-capture");
    expect(html).toMatch(/<input[^>]*aria-label="Select yaakovtayeb\/ViMax#11"[^>]*disabled/);
  });
});

describe("MakeBenchmarksForm", () => {
  it("has one notes box per PR and a counted submit button", () => {
    const html = render(
      <MakeBenchmarksForm rows={[row(), row({ key: "yaakovtayeb/ViMax#7", number: 7, title: "Astra" })]} notes={{}} onNotes={noop} onSubmit={noop} onCancel={noop} submitting={false} error={null} />,
    );
    expect(html.match(/<textarea/g)?.length).toBe(2);
    expect(html).toContain("yaakovtayeb/ViMax#7 — Astra");
    expect(html).toContain("Make benchmarks (<!-- -->2<!-- -->)");
  });

  it("blocks submit while notes are too long", () => {
    const notes = { "yaakovtayeb/ViMax#11": "x".repeat(4001) };
    expect(notesError(notes)).toMatch(/longer than 4000/);
    const html = render(<MakeBenchmarksForm rows={[row()]} notes={notes} onNotes={noop} onSubmit={noop} onCancel={noop} submitting={false} error={null} />);
    expect(html).toContain("At most 4000 characters");
    expect(html).toMatch(/<button[^>]*disabled[^>]*>(?:(?!<\/button>).)*Make benchmarks/s);
  });

  it("builds one item per PR, with notes only when given", () => {
    expect(buildCreateItems([row(), docs], { "yaakovtayeb/ViMax#11": "  Use Foo()  ", "yaakovtayeb/ViMax#9": "   " })).toEqual([
      { repo: "yaakovtayeb/ViMax", pr_number: 11, interface_notes: "Use Foo()" },
      { repo: "yaakovtayeb/ViMax", pr_number: 9 },
    ]);
  });
});

describe("BenchmarksTable", () => {
  const task = (over: Partial<BenchTaskSummary> = {}): BenchTaskSummary => ({
    task_id: "bench-a-b-pr1",
    repo: "a/b",
    pr_number: 1,
    latest_version: 1,
    created_at: "2026-12-29T00:00:00Z",
    latest: { task_id: "bench-a-b-pr1", version: 1, repo: "a/b", pr_number: 1, status: "ready", counts: { f2p: 15, p2p: 326, flaky: 1 }, created_at: "2026-12-29T00:00:00Z", created_by: "alice" },
    ...over,
  });

  it("shows counts and admin actions", () => {
    const html = render(<BenchmarksTable items={[task()]} isAdmin onOpen={noop} onRecapture={noop} onArchive={noop} onRestore={noop} />);
    for (const text of ["326", "15", "alice", "Open", "Re-capture", "Archive"]) expect(html).toContain(text);
    expect(html).not.toContain("Restore");
  });

  it("offers Restore for archived tasks and nothing but Open to non-admins", () => {
    const archived = task({ archived_at: "2026-12-30T00:00:00Z" });
    expect(render(<BenchmarksTable items={[archived]} isAdmin onOpen={noop} onRecapture={noop} onArchive={noop} onRestore={noop} />)).toContain("Restore");
    const viewer = render(<BenchmarksTable items={[task()]} isAdmin={false} onOpen={noop} onRecapture={noop} onArchive={noop} onRestore={noop} />);
    expect(viewer).toContain("Open");
    expect(viewer).not.toContain("Archive");
  });
});

describe("RunsTable", () => {
  it("explains that runs come next", () => {
    expect(render(<RunsTable runs={{ items: [], viewer: { is_admin: true } }} />)).toContain("No benchmark runs yet");
  });
});
