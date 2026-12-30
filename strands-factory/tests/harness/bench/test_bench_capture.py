"""The capture pipeline end to end against a scripted fake sandbox and GitHub."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

import pytest

from fake_bench import Clock, make_store
from strandly.bench import model
from strandly.bench.capture import run_capture
from strandly.bench.eligibility import PullFacts
from strandly.bench.github import PullInfo


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(clock):
    return make_store(clock)


MERGE, HEAD, BASE = "m" * 40, "h" * 40, "b" * 40


@dataclass
class R:
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""


def _xml(cases: dict[str, str]) -> bytes:
    body = "".join(
        f'<testcase classname="tests.t" name="{n}">{"<failure/>" if o == "failed" else ""}</testcase>'
        for n, o in cases.items()
    )
    return f"<testsuites><testsuite>{body}</testsuite></testsuites>".encode()


class FakeShell:
    """Tracks which patches are applied, and answers the test command for that tree."""

    def __init__(self, *, setup_fails: bool = False):
        self.commands: list[str] = []
        self.state = "base"
        self.files: dict[str, bytes] = {}
        self.stopped = False
        self.setup_fails = setup_fails

    async def execute(self, command, *, timeout=None, cwd=None):
        self.commands.append(command)
        if command.startswith("git merge-base"):
            return R(stdout=BASE + "\n")
        if command.startswith("git diff --name-only"):
            return R(stdout="tests/test_new.py\nvimax/feature.py\nREADME.md\n")
        if command.startswith("git diff --binary"):
            name = re.search(r"> (\S+)$", command).group(1)
            self.files[name] = b"diff --git a/x b/x\n"
            return R()
        if command.startswith("git checkout"):
            self.state = "gold" if "gold.patch" in command else "tests" if "test.patch" in command else "base"
            return R()
        if command.startswith("uv sync") and self.setup_fails:
            return R(exit_code=1, stderr="no wheel")
        if "split -b" in command:
            pieces = re.search(r"mkdir -p (\S+)", command).group(1)
            self.files[pieces + "/p.0000"] = b"BUNDLE-1"
            self.files[pieces + "/p.0001"] = b"BUNDLE-2"
            return R()
        if command.startswith("ls -1"):
            return R(stdout="p.0001\np.0000\n")
        if "pytest" in command:
            out = re.search(r"--junitxml=(\S+)", command).group(1)
            old = {f"old{i}": "passed" for i in range(10)}
            new = {"tests": {"new": "failed"}, "gold": {"new": "passed"}}.get(self.state, {})
            self.files[out] = _xml({**old, **new})
            return R(exit_code=1 if self.state == "tests" else 0)
        if command.startswith("test -s"):
            return R(exit_code=0 if command.split()[-1] in self.files else 1)
        return R()

    async def read_file(self, path):
        return self.files[path]

    async def stop_session(self):
        self.stopped = True


class FakeGitHub:
    def __init__(self, *, files=("tests/test_new.py", "vimax/feature.py")):
        self.files = files

    def pull(self, repo, number):
        return PullInfo(
            facts=PullFacts(repo=repo, number=number, merged=True, closing_issues=((repo, 10),), files=self.files),
            url=f"https://github.com/{repo}/pull/{number}", title="Add feature", merged_at="2026-12-20T00:00:00Z",
            merge_commit_sha=MERGE, head_sha=HEAD, base_ref="main",
        )

    def issue_thread(self, repo, number):
        return {"issue": {"title": "Feature", "body": "Add it", "user": {"login": "alice"}}, "comments": []}


def _profile_py_only(store, task_id):
    """ViMax profile with only the Python suite, to keep the fake small."""
    record = store.get_version(task_id, 1)
    item = store.table.items[(f"task#{task_id}", "v#0001")]
    item["test_commands"] = [c for c in record["test_commands"] if c["suite"] == "py"]
    item["setup_steps"] = ["uv sync --frozen --group dev"]


def _capture(store, shell, github=None):
    return asyncio.run(
        run_capture("bench-yaakovtayeb-vimax-pr11", 1, store=store, github=github or FakeGitHub(), shell_factory=lambda key: shell)
    )


def test_capture_produces_a_ready_version_with_artifacts(store):
    t = store.create_version(repo="yaakovtayeb/ViMax", pr_number=11, interface_notes="Use Foo()")
    _profile_py_only(store, t["task_id"])
    shell = FakeShell()
    assert _capture(store, shell) == {"status": "ready", "invalid_reason": None}
    rec = store.get_version(t["task_id"], 1)
    assert rec["status"] == "ready" and rec["base_commit"] == BASE and rec["issue_number"] == 10
    assert rec["f2p"] == ["py::tests.t::new"] and len(rec["p2p"]) == 10 and rec["flaky_excluded"] == []
    assert rec["test_files"] == ["tests/test_new.py"] and rec["source_files"] == ["README.md", "vimax/feature.py"]
    prefix = model.artifacts_prefix(t["task_id"], 1)
    keys = set(store.s3.objects)
    for name in ("prompt.md", "issue-thread.json", "gold.patch", "test.patch", "base.bundle", "tests.json", "task.json",
                 "validation/gold-3.log", "validation/tests-1-py.xml", "validation/base-setup.log"):
        assert prefix + name in keys, name
    assert store.s3.objects[prefix + "base.bundle"]["Body"] == b"BUNDLE-1BUNDLE-2"  # pieces in order
    assert b"Use Foo()" in store.s3.objects[prefix + "prompt.md"]["Body"]
    assert shell.stopped
    # Each state ran 3 times; no command ever pushed or talked to GitHub besides the clone/fetch.
    assert sum("pytest" in c for c in shell.commands) == 9
    assert not any("git push" in c or c.startswith("gh ") for c in shell.commands)


def test_capture_marks_setup_failure_invalid_and_keeps_the_log(store):
    t = store.create_version(repo="yaakovtayeb/ViMax", pr_number=11)
    _profile_py_only(store, t["task_id"])
    shell = FakeShell(setup_fails=True)
    result = _capture(store, shell)
    assert result["status"] == "invalid" and result["invalid_reason"].startswith("setup failed (base)")
    assert model.artifacts_prefix(t["task_id"], 1) + "validation/base-setup.log" in store.s3.objects
    assert shell.stopped


def test_capture_rechecks_eligibility_on_fresh_data(store):
    store.create_version(repo="yaakovtayeb/ViMax", pr_number=11)
    shell = FakeShell()
    result = _capture(store, shell, FakeGitHub(files=("docs/a.md",)))
    assert result == {"status": "invalid", "invalid_reason": "no test changes"}
    assert shell.commands == []  # never cloned


def test_capture_runs_only_once_per_version(store):
    t = store.create_version(repo="yaakovtayeb/ViMax", pr_number=11)
    _profile_py_only(store, t["task_id"])
    _capture(store, FakeShell())
    again = FakeShell()
    assert _capture(store, again)["status"] == "skipped" and again.commands == []


def test_capture_turns_an_infrastructure_error_into_invalid(store):
    store.create_version(repo="yaakovtayeb/ViMax", pr_number=11)

    def boom(_key):
        raise RuntimeError("sandbox wake failed")

    result = asyncio.run(run_capture("bench-yaakovtayeb-vimax-pr11", 1, store=store, github=FakeGitHub(), shell_factory=boom))
    assert result["status"] == "invalid" and "sandbox wake failed" in result["invalid_reason"]
