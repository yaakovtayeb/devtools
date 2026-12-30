/**
 * Benchmarks — candidate PRs (browser GitHub client, the user's own token) and the rows the page
 * shows. The PRs page's search is open-only (backlog F1), so candidates use their own merged query.
 */
import type { GitHubClient, ReadOptions } from "../../github/types";
import type { BenchTaskSummary } from "../../api/types";
import { ineligibility, splitPaths } from "./eligibility";

/** `is:pr is:merged repo:a/b repo:c/d sort:updated-desc`; never broad when no repo is configured. */
export function buildCandidatesQuery(repos: readonly string[]): string {
  const scope = (repos.length ? repos : ["__unconfigured__/__unconfigured__"]).map((r) => `repo:${r}`);
  return ["is:pr", "is:merged", ...scope, "sort:updated-desc"].join(" ");
}

export const CANDIDATES_QUERY = /* GraphQL */ `
  query BenchCandidates($q: String!, $cursor: String) {
    search(type: ISSUE, query: $q, first: 25, after: $cursor) {
      issueCount
      pageInfo { hasNextPage endCursor }
      nodes {
        ... on PullRequest {
          number title url merged mergedAt changedFiles
          author { login }
          repository { nameWithOwner }
          closingIssuesReferences(first: 5) { nodes { number repository { nameWithOwner } } }
          files(first: 100) { nodes { path } }
        }
      }
    }
  }
`;

interface CandidateNode {
  number?: number;
  title?: string;
  url?: string;
  merged?: boolean;
  mergedAt?: string | null;
  changedFiles?: number;
  author?: { login: string } | null;
  repository?: { nameWithOwner: string };
  closingIssuesReferences?: { nodes: ({ number: number; repository: { nameWithOwner: string } } | null)[] };
  files?: { nodes: ({ path: string } | null)[] } | null;
}

interface CandidatesData {
  search: {
    issueCount: number;
    pageInfo: { hasNextPage: boolean; endCursor: string | null };
    nodes: (CandidateNode | null)[];
  };
}

export interface CandidateRow {
  key: string; // owner/repo#n
  repo: string;
  number: number;
  title: string;
  url: string;
  author: string | null;
  mergedAt: string | null;
  issue: { repo: string; number: number } | null;
  testFiles: number;
  sourceFiles: number;
  /** True when GitHub listed fewer files than the PR changed (>100): counts are a lower bound. */
  filesTruncated: boolean;
  reason: string | null; // null = eligible
}

export interface CandidatesPage {
  rows: CandidateRow[];
  total: number;
  hasNextPage: boolean;
  endCursor: string | null;
}

export function toCandidate(node: CandidateNode, rulesFor: (repo: string) => readonly string[]): CandidateRow | null {
  if (!node.number || !node.repository) return null;
  const repo = node.repository.nameWithOwner;
  const rules = rulesFor(repo);
  const files = (node.files?.nodes ?? []).flatMap((f) => (f?.path ? [f.path] : []));
  const closingIssues = (node.closingIssuesReferences?.nodes ?? []).flatMap((n) =>
    n ? [{ repo: n.repository.nameWithOwner, number: n.number }] : [],
  );
  const { tests, sources } = splitPaths(files, rules);
  return {
    key: `${repo}#${node.number}`,
    repo,
    number: node.number,
    title: node.title ?? "",
    url: node.url ?? `https://github.com/${repo}/pull/${node.number}`,
    author: node.author?.login ?? null,
    mergedAt: node.mergedAt ?? null,
    issue: closingIssues.length === 1 ? closingIssues[0] : null,
    testFiles: tests.length,
    sourceFiles: sources.length,
    filesTruncated: (node.changedFiles ?? files.length) > files.length,
    reason: ineligibility({ repo, number: node.number, merged: !!node.merged, closingIssues, files }, rules),
  };
}

export function mapCandidates(data: CandidatesData, rulesFor: (repo: string) => readonly string[]): CandidatesPage {
  const rows = (data.search?.nodes ?? []).flatMap((n) => {
    const row = n ? toCandidate(n, rulesFor) : null;
    return row ? [row] : [];
  });
  return {
    rows: sortByMerged(rows),
    total: data.search?.issueCount ?? rows.length,
    hasNextPage: !!data.search?.pageInfo?.hasNextPage,
    endCursor: data.search?.pageInfo?.endCursor ?? null,
  };
}

export function sortByMerged(rows: CandidateRow[]): CandidateRow[] {
  return [...rows].sort((a, b) => (b.mergedAt ?? "").localeCompare(a.mergedAt ?? "") || b.number - a.number);
}

export async function fetchCandidates(
  client: GitHubClient,
  q: string,
  cursor: string | null,
  rulesFor: (repo: string) => readonly string[],
  opts?: ReadOptions,
): Promise<CandidatesPage> {
  const data = await client.graphql<CandidatesData>(CANDIDATES_QUERY, { q, cursor }, opts);
  return mapCandidates(data, rulesFor);
}

/** The id the server gives a PR's task (strandly/bench/model.py `task_id_for`). */
export function taskIdFor(repo: string, number: number): string {
  const [owner, name] = repo.split("/", 2);
  const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  return `bench-${slug(owner)}-${slug(name)}-pr${number}`;
}

/** The captured task (if any) for each candidate, by task id. */
export function capturedIndex(tasks: readonly BenchTaskSummary[]): Map<string, BenchTaskSummary> {
  return new Map(tasks.map((t) => [t.task_id, t]));
}

export const ACTIVE_STATUSES = new Set(["queued", "capturing", "validating"]);

export function statusColor(status: string | undefined): string {
  switch (status) {
    case "ready":
      return "green";
    case "invalid":
      return "red";
    case "queued":
    case "capturing":
    case "validating":
      return "blue";
    default:
      return "gray";
  }
}
