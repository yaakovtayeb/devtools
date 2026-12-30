"""``/api/benchmarks*`` and ``/api/benchmark-runs*`` (spec 005 §6).

Everyone signed in can read. Creating, archiving, restoring and running need the bound person's
``portal_admin`` flag (403 otherwise), and a Cognito sign-in through API Gateway: a direct Lambda
invoke names its person by header, which is fine for reads and chat but too weak for admin writes,
so those are refused there. Capture runs in the agent runtime: this module queues a
version in the benchmarks table, then sends ``{"action": "bench_capture"}`` to a dedicated
runtime session per version. Only repos in ``STRANDLY_BENCH_REPOS`` (the profile's
``managed_repositories``) can be captured; unset means none.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from strandly.bench import model
from strandly.bench.store import BenchError, BenchStore, summarize
from strandly.ops.people import is_direct_invoke

logger = logging.getLogger(__name__)

BENCH_REPOS_ENV = "STRANDLY_BENCH_REPOS"  # comma-separated owner/repo
MAX_ITEMS_PER_REQUEST = 10
_RUN_ID = re.compile(r"^brun-[0-9]{8}-[0-9a-f]{8}$")

Response = tuple[int, dict[str, Any]]


def managed_repos() -> list[str]:
    raw = os.environ.get(BENCH_REPOS_ENV) or ""
    return [r.strip() for r in raw.split(",") if model.valid_repo(r.strip())]


def build_store() -> BenchStore | None:
    table = os.environ.get(model.BENCHMARKS_TABLE_ENV)
    if not table:
        return None
    return BenchStore(table, os.environ.get("STRANDLY_SESSION_BUCKET"), region=os.environ.get("AWS_REGION"))


def profiles_doc(repos: list[str]) -> dict[str, Any]:
    """The test path rules the portal applies to each managed repo (same source as capture)."""
    return {repo: {"test_path_rules": list(model.profile_for(repo).test_path_rules)} for repo in repos}


def route_benchmarks(
    event: dict[str, Any],
    method: str,
    segments: list[str],
    *,
    store: BenchStore | None,
    person: Any | None,
    start_capture: Callable[[str, dict[str, Any]], dict[str, Any]] | None,
    body: dict[str, Any],
    repos: list[str] | None = None,
) -> Response:
    if store is None:
        return 503, {"error": "benchmarks are not configured"}
    repos = managed_repos() if repos is None else repos
    # Admin writes need the person bound to a verified Cognito sub, never a header-named one.
    is_admin = bool(
        person is not None and getattr(person, "portal_admin", False) and not is_direct_invoke(event)
    )
    actor = (getattr(person, "github_login", "") or getattr(person, "person_id", "")) if person else ""
    query = event.get("queryStringParameters") or {}

    def admin_only() -> Response | None:
        if not is_admin:
            return 403, {"error": "portal admins only"}
        return None

    try:
        if segments[1] == "benchmarks":
            if len(segments) == 2:
                if method == "GET":
                    archived = query.get("archived") in ("1", "true")
                    return 200, {
                        "items": store.list_tasks(include_archived=archived),
                        "viewer": {"is_admin": is_admin, "login": actor or None},
                        "repos": profiles_doc(repos),
                    }
                if method == "POST":
                    return admin_only() or _create(store, body, actor, repos, start_capture)
                return 405, {"error": "method not allowed"}
            task_id = segments[2]
            if not model.valid_task_id(task_id):
                return 404, {"error": "task not found"}
            if len(segments) == 3:
                if method != "GET":
                    return 405, {"error": "method not allowed"}
                meta = store.get_meta(task_id)
                if meta is None:
                    return 404, {"error": "task not found", "task_id": task_id}
                return 200, {"task": meta, "versions": store.list_versions(task_id), "viewer": {"is_admin": is_admin}}
            if len(segments) == 4 and segments[3] in ("archive", "restore"):
                if method != "POST":
                    return 405, {"error": "method not allowed"}
                denied = admin_only()
                if denied:
                    return denied
                action = store.archive if segments[3] == "archive" else store.restore
                return 200, {"task": action(task_id, by=actor)}
            return 404, {"error": "not found"}

        # /api/benchmark-runs
        if len(segments) == 2:
            if method == "GET":
                return 200, {"items": store.list_runs(), "viewer": {"is_admin": is_admin}}
            if method == "POST":
                return admin_only() or (501, {"error": "benchmark runs arrive in phase 3"})
            return 405, {"error": "method not allowed"}
        if len(segments) == 3 and method == "GET":
            if not _RUN_ID.match(segments[2]):
                return 404, {"error": "run not found"}
            run = store.get_run(segments[2])
            return (200, {"run": run}) if run else (404, {"error": "run not found"})
        return 404, {"error": "not found"}
    except BenchError as e:
        return e.status, {"error": str(e)}


def _create(
    store: BenchStore,
    body: dict[str, Any],
    actor: str,
    repos: list[str],
    start_capture: Callable[[str, dict[str, Any]], dict[str, Any]] | None,
) -> Response:
    if start_capture is None:
        return 503, {"error": "the agent runtime is not configured"}
    items = body.get("items")
    if not isinstance(items, list) or not items:
        return 400, {"error": "items must be a non-empty list"}
    if len(items) > MAX_ITEMS_PER_REQUEST:
        return 400, {"error": f"at most {MAX_ITEMS_PER_REQUEST} PRs per request"}
    allowed = {r.lower(): r for r in repos}
    parsed = []
    for raw in items:
        if not isinstance(raw, dict):
            return 400, {"error": "each item must be an object"}
        repo, pr, notes = raw.get("repo"), raw.get("pr_number"), raw.get("interface_notes") or ""
        if not isinstance(repo, str) or repo.lower() not in allowed:
            return 400, {"error": f"repo is not a managed repository: {repo!r}"}
        if not isinstance(pr, int) or isinstance(pr, bool) or pr < 1:
            return 400, {"error": f"invalid pr_number: {pr!r}"}
        if not isinstance(notes, str) or len(notes) > model.INTERFACE_NOTES_MAX_CHARS:
            return 400, {"error": "interface_notes must be a string of at most 4000 characters"}
        parsed.append((allowed[repo.lower()], pr, notes))
    if len({(r.lower(), p) for r, p, _ in parsed}) != len(parsed):
        return 400, {"error": "the same PR is listed twice"}

    records = [store.create_version(repo=r, pr_number=p, interface_notes=n, created_by=actor) for r, p, n in parsed]

    def launch(record: dict[str, Any]) -> dict[str, Any]:
        task_id, version = record["task_id"], int(record["version"])
        out = {"task_id": task_id, "version": version, "status": model.STATUS_QUEUED}
        payload = {
            "action": model.CAPTURE_ACTION,
            "sessionId": model.capture_session_key(task_id, version),
            "bench": {"task_id": task_id, "version": version},
        }
        try:
            resp = start_capture(payload["sessionId"], payload)
        except Exception as e:  # noqa: BLE001 — a failed start must not leave the version queued
            logger.exception("bench: could not start capture of %s v%s", task_id, version)
            resp = {"status": "error", "error": type(e).__name__}
        status = (resp or {}).get("status")
        if status in ("accepted", "starting"):
            return out
        reason = f"could not start capture: {(resp or {}).get('error') or status or 'no response'}"[:500]
        try:
            store.update_version(task_id, version, expect=frozenset({model.STATUS_QUEUED}), status=model.STATUS_INVALID, invalid_reason=reason)
        except Exception:  # noqa: BLE001 — the capture may have started after all
            logger.warning("bench: %s v%s left as is after a failed start", task_id, version)
        return {**out, "status": model.STATUS_INVALID, "invalid_reason": reason}

    with ThreadPoolExecutor(max_workers=min(len(records), MAX_ITEMS_PER_REQUEST)) as pool:
        results = list(pool.map(launch, records))
    return 202, {"items": results}


__all__ = ["route_benchmarks", "build_store", "managed_repos", "summarize"]
