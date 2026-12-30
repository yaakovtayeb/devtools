"""Which merged PRs may become benchmark tasks (spec §5.1).

Checked in the portal (to disable a row, with a reason chip) and again at capture time against
freshly read GitHub data. The portal mirrors these rules in
``dashboard/web-next/src/features/benchmarks/eligibility.ts``; keep the reasons identical.
"""

from __future__ import annotations

from dataclasses import dataclass

from strandly.bench.paths import split_paths

REASON_NOT_MERGED = "not merged"
REASON_NO_ISSUE = "no linked issue"
REASON_OTHER_REPO_ISSUE = "issue in another repo"
REASON_NO_TESTS = "no test changes"
REASON_TESTS_ONLY = "tests only"


def reason_many_issues(n: int) -> str:
    return f"fixes {n} issues"


@dataclass(frozen=True)
class PullFacts:
    repo: str
    number: int
    merged: bool
    closing_issues: tuple[tuple[str, int], ...]  # (repo, number)
    files: tuple[str, ...]


def ineligibility(pr: PullFacts, rules: tuple[str, ...] | list[str]) -> str | None:
    """The first reason ``pr`` cannot be a task, or ``None`` when it is eligible."""
    if not pr.merged:
        return REASON_NOT_MERGED
    if not pr.closing_issues:
        return REASON_NO_ISSUE
    if len(pr.closing_issues) > 1:
        return reason_many_issues(len(pr.closing_issues))
    issue_repo, _ = pr.closing_issues[0]
    if issue_repo.lower() != pr.repo.lower():
        return REASON_OTHER_REPO_ISSUE
    tests, sources = split_paths(list(pr.files), rules)
    if not tests:
        return REASON_NO_TESTS
    if not sources:
        return REASON_TESTS_ONLY
    return None
