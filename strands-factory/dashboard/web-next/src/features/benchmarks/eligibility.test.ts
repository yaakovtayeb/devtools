import { describe, expect, it } from "vitest";
import { ineligibility, isTestPath, splitPaths, type PullFacts } from "./eligibility";

// The ViMax rules, as GET /api/benchmarks returns them (strandly/bench/model.py).
const RULES = ["tests/**", "web/**/*.test.{mjs,ts,tsx,js}", "web/test/**"];

describe("isTestPath", () => {
  // Same cases as tests/harness/bench/test_bench_rules.py, so the two copies cannot drift apart.
  it.each([
    ["tests/test_sagemaker_image_generator.py", true],
    ["tests/fixtures/data/x.json", true],
    ["web/src/features/x/SageMakerPicker.test.tsx", true],
    ["web/lib/a.test.mjs", true],
    ["web/test/setup.ts", true],
    ["web/src/a.test.css", false],
    ["latest.py", false],
    ["src/tests_helper.py", false],
    ["vimax/agents/sagemaker.py", false],
    ["web/src/x.ts", false],
  ])("%s → %s", (path, expected) => {
    expect(isTestPath(path, RULES)).toBe(expected);
  });

  it("lets **/ match zero directories and an empty rule set match nothing", () => {
    expect(isTestPath("test_x.py", ["**/test_*.py"])).toBe(true);
    expect(isTestPath("a/b/test_x.py", ["**/test_*.py"])).toBe(true);
    expect(isTestPath("anything", [])).toBe(false);
  });

  it("escapes regex characters in a rule", () => {
    expect(isTestPath("a+b/x.py", ["a+b/**"])).toBe(true);
    expect(isTestPath("aab/x.py", ["a+b/**"])).toBe(false);
  });
});

describe("splitPaths", () => {
  it("dedupes and sorts", () => {
    expect(splitPaths(["b.py", "tests/t.py", "a.py", "a.py", ""], RULES)).toEqual({ tests: ["tests/t.py"], sources: ["a.py", "b.py"] });
  });
});

describe("ineligibility", () => {
  const pr = (over: Partial<PullFacts> = {}): PullFacts => ({
    repo: "yaakovtayeb/ViMax",
    number: 11,
    merged: true,
    closingIssues: [{ repo: "yaakovtayeb/ViMax", number: 10 }],
    files: ["tests/test_a.py", "vimax/a.py"],
    ...over,
  });

  it.each<[Partial<PullFacts>, string | null]>([
    [{}, null],
    [{ merged: false }, "not merged"],
    [{ closingIssues: [] }, "no linked issue"],
    [{ closingIssues: [{ repo: "yaakovtayeb/ViMax", number: 1 }, { repo: "yaakovtayeb/ViMax", number: 2 }] }, "fixes 2 issues"],
    [{ closingIssues: [{ repo: "other/repo", number: 1 }] }, "issue in another repo"],
    [{ files: ["README.md", "docs/x.md"] }, "no test changes"],
    [{ files: ["tests/test_a.py"] }, "tests only"],
    [{ closingIssues: [{ repo: "YaakovTayeb/vimax", number: 10 }] }, null],
  ])("%j → %s", (over, reason) => {
    expect(ineligibility(pr(over), RULES)).toBe(reason);
  });
});
