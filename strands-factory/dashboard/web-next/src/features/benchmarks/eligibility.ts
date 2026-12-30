/**
 * Which merged PRs may become benchmark tasks — the browser copy of `strandly/bench/paths.py` +
 * `strandly/bench/eligibility.py`. The server re-checks at capture time, so this only decides which
 * rows are selectable and the reason chip on the rest. Keep the reasons word-for-word identical.
 */

export const REASON_NOT_MERGED = "not merged";
export const REASON_NO_ISSUE = "no linked issue";
export const REASON_OTHER_REPO_ISSUE = "issue in another repo";
export const REASON_NO_TESTS = "no test changes";
export const REASON_TESTS_ONLY = "tests only";
export const reasonManyIssues = (n: number) => `fixes ${n} issues`;

function expandBraces(pattern: string): string[] {
  const start = pattern.indexOf("{");
  if (start < 0) return [pattern];
  const end = pattern.indexOf("}", start);
  if (end < 0) return [pattern];
  const head = pattern.slice(0, start);
  const tail = pattern.slice(end + 1);
  return pattern
    .slice(start + 1, end)
    .split(",")
    .flatMap((alt) => expandBraces(head + alt + tail));
}

const escape = (c: string) => c.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");

function globToRegex(pattern: string): string {
  let out = "";
  for (let i = 0; i < pattern.length; ) {
    if (pattern.startsWith("**/", i)) {
      out += "(?:.*/)?";
      i += 3;
    } else if (pattern.startsWith("**", i)) {
      out += ".*";
      i += 2;
    } else if (pattern[i] === "*") {
      out += "[^/]*";
      i += 1;
    } else if (pattern[i] === "?") {
      out += "[^/]";
      i += 1;
    } else {
      out += escape(pattern[i]);
      i += 1;
    }
  }
  return out;
}

const compiled = new Map<string, RegExp>();

function rulesRegex(rules: readonly string[]): RegExp {
  const key = rules.join("\n");
  let re = compiled.get(key);
  if (!re) {
    const alts = rules.flatMap((r) => expandBraces(r.trim())).filter(Boolean).map(globToRegex);
    re = alts.length ? new RegExp(`^(?:${alts.join("|")})$`) : /(?!)/;
    compiled.set(key, re);
  }
  return re;
}

export function isTestPath(path: string, rules: readonly string[]): boolean {
  return rulesRegex(rules).test(path.replace(/^\/+/, ""));
}

export function splitPaths(paths: readonly string[], rules: readonly string[]): { tests: string[]; sources: string[] } {
  const tests = new Set<string>();
  const sources = new Set<string>();
  for (const p of paths) if (p) (isTestPath(p, rules) ? tests : sources).add(p);
  return { tests: [...tests].sort(), sources: [...sources].sort() };
}

export interface PullFacts {
  repo: string;
  number: number;
  merged: boolean;
  closingIssues: { repo: string; number: number }[];
  files: string[];
}

/** The first reason `pr` cannot be a task, or null when it is eligible. */
export function ineligibility(pr: PullFacts, rules: readonly string[]): string | null {
  if (!pr.merged) return REASON_NOT_MERGED;
  if (pr.closingIssues.length === 0) return REASON_NO_ISSUE;
  if (pr.closingIssues.length > 1) return reasonManyIssues(pr.closingIssues.length);
  if (pr.closingIssues[0].repo.toLowerCase() !== pr.repo.toLowerCase()) return REASON_OTHER_REPO_ISSUE;
  const { tests, sources } = splitPaths(pr.files, rules);
  if (tests.length === 0) return REASON_NO_TESTS;
  if (sources.length === 0) return REASON_TESTS_ONLY;
  return null;
}
