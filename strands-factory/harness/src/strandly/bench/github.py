"""Read a merged PR and the entire thread of the issue it closes (capture step 1).

Standard library only (through :func:`strandly.ops.github.open_github`). Read-only: capture never
writes to GitHub. URLs are always built here from a validated ``owner/repo``, never taken from input.
"""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from strandly.bench.eligibility import PullFacts
from strandly.bench.model import valid_repo
from strandly.ops.github import GITHUB_API, open_github

_UA = "strandly-bench/1.0"
_TIMEOUT = 30.0
_MAX_PAGES = 30  # 3000 comments / files: far past any real PR

PULL_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number url title merged mergedAt
      mergeCommit { oid }
      headRefOid baseRefName
      closingIssuesReferences(first: 10) { nodes { number repository { nameWithOwner } } }
      files(first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes { path } }
    }
  }
}
"""


@dataclass(frozen=True)
class PullInfo:
    facts: PullFacts
    url: str
    title: str
    merged_at: str | None
    merge_commit_sha: str | None
    head_sha: str
    base_ref: str

    @property
    def issue_number(self) -> int | None:
        return self.facts.closing_issues[0][1] if len(self.facts.closing_issues) == 1 else None


Transport = Callable[[urllib.request.Request], Any]  # returns parsed JSON


class GitHubReader:
    def __init__(self, token: str | None, *, transport: Transport | None = None):
        self._token = token
        self._transport = transport or self._open

    def _open(self, req: urllib.request.Request) -> Any:
        with open_github(req, self._token, timeout=_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _rest(self, path: str) -> Any:
        req = urllib.request.Request(
            f"{GITHUB_API}{path}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": _UA},
        )
        return self._transport(req)

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{GITHUB_API}/graphql",
            data=json.dumps({"query": query, "variables": variables}).encode(),
            headers={"Content-Type": "application/json", "User-Agent": _UA},
            method="POST",
        )
        body = self._transport(req)
        if body.get("errors"):
            raise RuntimeError(f"GitHub GraphQL error: {body['errors'][0].get('message', '?')}")
        return body.get("data") or {}

    def pull(self, repo: str, number: int) -> PullInfo:
        if not valid_repo(repo):
            raise ValueError(f"not an owner/repo: {repo!r}")
        owner, name = repo.split("/", 1)
        files: list[str] = []
        after = None
        pr: dict[str, Any] = {}
        for _ in range(_MAX_PAGES):
            data = self._graphql(PULL_QUERY, {"owner": owner, "name": name, "number": number, "after": after})
            pr = ((data.get("repository") or {}).get("pullRequest")) or {}
            if not pr:
                raise LookupError(f"{repo}#{number} is not a pull request")
            page = pr.get("files") or {}
            files += [n["path"] for n in page.get("nodes") or [] if n and n.get("path")]
            info = page.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            after = info.get("endCursor")
        issues = tuple(
            ((n.get("repository") or {}).get("nameWithOwner") or "", int(n["number"]))
            for n in ((pr.get("closingIssuesReferences") or {}).get("nodes") or [])
            if n and n.get("number")
        )
        return PullInfo(
            facts=PullFacts(repo=repo, number=number, merged=bool(pr.get("merged")), closing_issues=issues, files=tuple(files)),
            url=pr.get("url") or f"https://github.com/{repo}/pull/{number}",
            title=pr.get("title") or "",
            merged_at=pr.get("mergedAt"),
            merge_commit_sha=(pr.get("mergeCommit") or {}).get("oid"),
            head_sha=pr.get("headRefOid") or "",
            base_ref=pr.get("baseRefName") or "",
        )

    def issue_thread(self, repo: str, number: int) -> dict[str, Any]:
        """``{"issue": {...}, "comments": [...]}`` — raw-ish GitHub data, trimmed to what matters."""
        if not valid_repo(repo):
            raise ValueError(f"not an owner/repo: {repo!r}")
        issue = self._rest(f"/repos/{repo}/issues/{int(number)}")
        comments: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            batch = self._rest(f"/repos/{repo}/issues/{int(number)}/comments?per_page=100&page={page}")
            comments += batch or []
            if len(batch or []) < 100:
                break
        keep = ("number", "title", "body", "state", "html_url", "created_at", "updated_at", "user")
        return {
            "issue": {k: _trim_user(issue.get(k)) if k == "user" else issue.get(k) for k in keep},
            "comments": [
                {
                    "id": c.get("id"),
                    "body": c.get("body"),
                    "created_at": c.get("created_at"),
                    "html_url": c.get("html_url"),
                    "user": _trim_user(c.get("user")),
                }
                for c in comments
            ],
        }


def _trim_user(user: Any) -> dict[str, Any]:
    user = user or {}
    return {"login": user.get("login"), "type": user.get("type")}
