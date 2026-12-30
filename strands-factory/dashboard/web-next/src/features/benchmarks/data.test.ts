import { describe, expect, it } from "vitest";
import { buildCandidatesQuery, mapCandidates, statusColor, taskIdFor, toCandidate } from "./data";

const RULES = ["tests/**", "web/**/*.test.{mjs,ts,tsx,js}", "web/test/**"];
const rulesFor = (repo: string) => (repo.toLowerCase() === "yaakovtayeb/vimax" ? RULES : []);

const node = (over: Record<string, unknown> = {}) => ({
  number: 11,
  title: "SageMaker image generator",
  url: "https://github.com/yaakovtayeb/ViMax/pull/11",
  merged: true,
  mergedAt: "2026-12-20T09:00:00Z",
  changedFiles: 3,
  author: { login: "yaakovtayeb-factorybot" },
  repository: { nameWithOwner: "yaakovtayeb/ViMax" },
  closingIssuesReferences: { nodes: [{ number: 10, repository: { nameWithOwner: "yaakovtayeb/ViMax" } }] },
  files: { nodes: [{ path: "tests/test_sagemaker_image_generator.py" }, { path: "web/src/Picker.test.tsx" }, { path: "vimax/sagemaker.py" }] },
  ...over,
});

describe("buildCandidatesQuery", () => {
  it("searches merged PRs of exactly the managed repos", () => {
    expect(buildCandidatesQuery(["yaakovtayeb/ViMax", "o/r"])).toBe("is:pr is:merged repo:yaakovtayeb/ViMax repo:o/r sort:updated-desc");
  });
  it("never runs a broad search with no repo configured", () => {
    expect(buildCandidatesQuery([])).toContain("repo:__unconfigured__/__unconfigured__");
  });
});

describe("toCandidate", () => {
  it("maps an eligible PR with file counts and its issue", () => {
    const row = toCandidate(node(), rulesFor)!;
    expect(row).toMatchObject({
      key: "yaakovtayeb/ViMax#11",
      issue: { repo: "yaakovtayeb/ViMax", number: 10 },
      testFiles: 2,
      sourceFiles: 1,
      filesTruncated: false,
      reason: null,
    });
  });

  it("gives the reason for ineligible PRs (PR #9: docs only)", () => {
    const row = toCandidate(node({ number: 9, files: { nodes: [{ path: "docs/a.md" }] }, changedFiles: 1 }), rulesFor)!;
    expect(row.reason).toBe("no test changes");
    expect(toCandidate(node({ closingIssuesReferences: { nodes: [] } }), rulesFor)!.reason).toBe("no linked issue");
  });

  it("flags a PR with more files than GitHub listed", () => {
    expect(toCandidate(node({ changedFiles: 250 }), rulesFor)!.filesTruncated).toBe(true);
  });

  it("drops nodes that are not PRs", () => {
    expect(toCandidate({}, rulesFor)).toBeNull();
  });
});

describe("mapCandidates", () => {
  it("sorts newest merged first and keeps paging info", () => {
    const page = mapCandidates(
      {
        search: {
          issueCount: 3,
          pageInfo: { hasNextPage: true, endCursor: "c1" },
          nodes: [node({ number: 5, mergedAt: "2026-12-01T00:00:00Z" }), null, node({ number: 11 })],
        },
      },
      rulesFor,
    );
    expect(page.rows.map((r) => r.number)).toEqual([11, 5]);
    expect(page).toMatchObject({ total: 3, hasNextPage: true, endCursor: "c1" });
  });
});

describe("taskIdFor", () => {
  it("matches the server's task id (strandly/bench/model.py)", () => {
    expect(taskIdFor("yaakovtayeb/ViMax", 11)).toBe("bench-yaakovtayeb-vimax-pr11");
    expect(taskIdFor("Some-Org/my.repo_x", 3)).toBe("bench-some-org-my-repo-x-pr3");
  });
});

describe("statusColor", () => {
  it("colours final and in-flight statuses", () => {
    expect([statusColor("ready"), statusColor("invalid"), statusColor("capturing"), statusColor(undefined)]).toEqual([
      "green",
      "red",
      "blue",
      "gray",
    ]);
  });
});
