"""``/api/benchmarks*`` and ``/api/benchmark-runs*``: reads for everyone, writes for portal admins."""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_dashboard_api import _evt, handler
from test_dashboard_person import ROW, SUB_A, SUB_B, SUB_UNBOUND, FakeDynamo, _signed_in

from fake_bench import Clock, FakeS3, FakeTable
from strandly.bench.store import BenchStore
from strandly.ops import people

ADMIN_ROW = {**ROW, "portal_admin": {"BOOL": True}}
OTHER_ROW = {"person_id": {"S": "hubot"}, "github_login": {"S": "hubot"}, "cognito_sub": {"S": SUB_B}}
REPO = "yaakovtayeb/ViMax"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    monkeypatch.setenv("STRANDLY_BENCH_REPOS", f"{REPO},bad repo")
    people.reset_cache()
    yield
    people.reset_cache()


class Invoker:
    def __init__(self, answer: Any = None):
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.answer = answer if answer is not None else {"status": "accepted"}

    def start_capture(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.sent.append((session_id, payload))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def store():
    return BenchStore("bench", "bucket", table=FakeTable(), s3=FakeS3(), clock=Clock())


def _call(store, path, *, method="GET", sub=SUB_A, body=None, invoker=None, admin=True, query=None):
    event = _signed_in(_evt(path, method=method, query=query), sub)
    if body is not None:
        event["body"] = json.dumps(body)
    directory = people.PeopleDirectory(FakeDynamo([ADMIN_ROW if admin else ROW, OTHER_ROW]), "people")
    return handler.route(event, None, invoker, people=directory, bench=store)


def test_list_is_open_to_everyone_and_says_who_is_admin(store):
    status, body = _call(store, "/api/benchmarks", sub=SUB_B)
    assert status == 200 and body["items"] == [] and body["viewer"] == {"is_admin": False, "login": "hubot"}
    assert body["repos"] == {REPO: {"test_path_rules": ["tests/**", "web/**/*.test.{mjs,ts,tsx,js}", "web/test/**"]}}
    assert _call(store, "/api/benchmarks")[1]["viewer"]["is_admin"] is True


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/api/benchmarks"),
        ("POST", "/api/benchmarks/bench-yaakovtayeb-vimax-pr11/archive"),
        ("POST", "/api/benchmarks/bench-yaakovtayeb-vimax-pr11/restore"),
        ("POST", "/api/benchmark-runs"),
    ],
)
@pytest.mark.parametrize("who", ["non-admin", "other", "unbound"])
def test_admin_endpoints_refuse_everyone_else(store, method, path, who):
    sub = {"non-admin": SUB_A, "other": SUB_B, "unbound": SUB_UNBOUND}[who]
    invoker = Invoker()
    status, body = _call(store, path, method=method, sub=sub, admin=False, invoker=invoker,
                         body={"items": [{"repo": REPO, "pr_number": 11}]})
    assert status == 403 and body == {"error": "portal admins only"}
    assert invoker.sent == [] and store.table.items == {}


def test_a_hand_written_admin_flag_is_not_an_admin(store):
    row = {**ROW, "portal_admin": {"S": "true"}}
    event = _signed_in(_evt("/api/benchmarks", method="POST"), SUB_A)
    event["body"] = json.dumps({"items": [{"repo": REPO, "pr_number": 11}]})
    directory = people.PeopleDirectory(FakeDynamo([row]), "people")
    assert handler.route(event, None, Invoker(), people=directory, bench=store)[0] == 403


def test_a_direct_invoke_naming_an_admin_is_not_an_admin(store):
    # A direct Lambda invoke names its person by header, which IAM alone vouches for: admin
    # writes need the person bound to a verified Cognito sub.
    event = _evt("/api/benchmarks", method="POST")
    event["headers"] = {"X-Strandly-Person": "github:octocat"}
    event["body"] = json.dumps({"items": [{"repo": REPO, "pr_number": 11}]})
    assert handler.is_direct_invoke(event)
    directory = people.PeopleDirectory(FakeDynamo([ADMIN_ROW]), "people")
    invoker = Invoker()
    assert handler.route(event, None, invoker, people=directory, bench=store) == (
        403, {"error": "portal admins only"},
    )
    assert invoker.sent == [] and store.table.items == {}
    read = _evt("/api/benchmarks")
    read["headers"] = {"X-Strandly-Person": "github:octocat"}
    status, body = handler.route(read, None, invoker, people=directory, bench=store)
    assert status == 200 and body["viewer"]["is_admin"] is False


def test_create_queues_versions_and_starts_one_capture_each(store):
    invoker = Invoker()
    status, body = _call(
        store, "/api/benchmarks", method="POST", invoker=invoker,
        body={"items": [{"repo": "YAAKOVTAYEB/vimax", "pr_number": 11, "interface_notes": "Use X()"}, {"repo": REPO, "pr_number": 7}]},
    )
    assert status == 202
    assert body["items"] == [
        {"task_id": "bench-yaakovtayeb-vimax-pr11", "version": 1, "status": "queued"},
        {"task_id": "bench-yaakovtayeb-vimax-pr7", "version": 1, "status": "queued"},
    ]
    sessions = sorted(s for s, _ in invoker.sent)
    assert sessions == ["bench-capture-bench-yaakovtayeb-vimax-pr11-v1", "bench-capture-bench-yaakovtayeb-vimax-pr7-v1"]
    payload = dict(invoker.sent)[sessions[0]]
    assert payload == {"action": "bench_capture", "sessionId": sessions[0], "bench": {"task_id": "bench-yaakovtayeb-vimax-pr11", "version": 1}}
    record = store.get_version("bench-yaakovtayeb-vimax-pr11", 1)
    assert record["repo"] == REPO and record["created_by"] == "octocat" and record["interface_notes"] == "Use X()"
    # Re-capture makes v2.
    _, again = _call(store, "/api/benchmarks", method="POST", invoker=invoker, body={"items": [{"repo": REPO, "pr_number": 11}]})
    assert again["items"][0]["version"] == 2


@pytest.mark.parametrize(
    "body,error",
    [
        ({}, "non-empty list"),
        ({"items": []}, "non-empty list"),
        ({"items": [{"repo": "other/repo", "pr_number": 1}]}, "not a managed repository"),
        ({"items": [{"repo": REPO, "pr_number": "11"}]}, "invalid pr_number"),
        ({"items": [{"repo": REPO, "pr_number": 11, "interface_notes": "x" * 4001}]}, "interface_notes"),
        ({"items": [{"repo": REPO, "pr_number": 11}, {"repo": REPO, "pr_number": 11}]}, "twice"),
        ({"items": [{"repo": REPO, "pr_number": n} for n in range(1, 12)]}, "at most 10"),
    ],
)
def test_create_validates_before_writing_anything(store, body, error):
    invoker = Invoker()
    status, resp = _call(store, "/api/benchmarks", method="POST", invoker=invoker, body=body)
    assert status == 400 and error in resp["error"]
    assert store.table.items == {} and invoker.sent == []


def test_unset_repo_list_allows_nothing(store, monkeypatch):
    monkeypatch.delenv("STRANDLY_BENCH_REPOS")
    status, _ = _call(store, "/api/benchmarks", method="POST", invoker=Invoker(), body={"items": [{"repo": REPO, "pr_number": 11}]})
    assert status == 400


@pytest.mark.parametrize("answer", [{"status": "error", "error": "boom"}, RuntimeError("down")])
def test_a_capture_that_cannot_start_marks_the_version_invalid(store, answer):
    status, body = _call(store, "/api/benchmarks", method="POST", invoker=Invoker(answer), body={"items": [{"repo": REPO, "pr_number": 11}]})
    assert status == 202 and body["items"][0]["status"] == "invalid"
    assert store.get_version("bench-yaakovtayeb-vimax-pr11", 1)["invalid_reason"].startswith("could not start capture")


def test_a_cold_start_is_still_queued(store):
    status, body = _call(store, "/api/benchmarks", method="POST", invoker=Invoker({"status": "starting"}), body={"items": [{"repo": REPO, "pr_number": 11}]})
    assert body["items"][0]["status"] == "queued"


def test_detail_archive_and_restore(store):
    _call(store, "/api/benchmarks", method="POST", invoker=Invoker(), body={"items": [{"repo": REPO, "pr_number": 11}]})
    tid = "bench-yaakovtayeb-vimax-pr11"
    status, detail = _call(store, f"/api/benchmarks/{tid}", sub=SUB_B)
    assert status == 200 and [v["version"] for v in detail["versions"]] == [1]
    assert _call(store, f"/api/benchmarks/{tid}/archive", method="POST")[0] == 409  # still queued
    store.update_version(tid, 1, expect=frozenset({"queued"}), status="ready")
    status, body = _call(store, f"/api/benchmarks/{tid}/archive", method="POST")
    assert status == 200 and body["task"]["archived_by"] == "octocat"
    assert _call(store, "/api/benchmarks")[1]["items"] == []
    assert len(_call(store, "/api/benchmarks", query={"archived": "1"})[1]["items"]) == 1
    assert _call(store, f"/api/benchmarks/{tid}/restore", method="POST")[0] == 200
    assert len(_call(store, "/api/benchmarks")[1]["items"]) == 1


@pytest.mark.parametrize("path", ["/api/benchmarks/bench-x-y-pr1", "/api/benchmarks/..%2Fetc", "/api/benchmark-runs/brun-1"])
def test_unknown_ids_are_404(store, path):
    assert _call(store, path)[0] == 404


def test_runs_list_is_empty_and_posting_a_run_waits_for_phase_3(store):
    assert _call(store, "/api/benchmark-runs") == (200, {"items": [], "viewer": {"is_admin": True}})
    assert _call(store, "/api/benchmark-runs", method="POST", body={})[0] == 501


def test_without_a_table_benchmarks_are_503(store):
    event = _signed_in(_evt("/api/benchmarks"), SUB_A)
    assert handler.route(event, None, None, bench=None)[0] == 503


def test_wrong_methods_are_405(store):
    assert _call(store, "/api/benchmarks", method="DELETE")[0] == 405
    assert _call(store, "/api/benchmarks/bench-yaakovtayeb-vimax-pr11", method="POST")[0] == 405
    assert _call(store, "/api/benchmarks/bench-yaakovtayeb-vimax-pr11/archive")[0] == 405


def test_whoami_reports_the_admin_flag(store):
    event = _signed_in(_evt("/api/chat", query={"whoami": "1"}), SUB_A)
    directory = people.PeopleDirectory(FakeDynamo([ADMIN_ROW]), "people")
    status, body = handler.route(event, None, Invoker(), people=directory)
    assert status == 200 and body["person"]["is_admin"] is True
