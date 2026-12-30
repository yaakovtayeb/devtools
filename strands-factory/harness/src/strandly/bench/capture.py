"""Capture one benchmark task version (spec §5.2): deterministic code, no model.

Started by the dashboard API through the agent runtime (``{"action": "bench_capture", ...}``); runs
in a dedicated sandbox session (``bench-capture-<task_id>-v<n>``) that carries the sandbox's own
git credential, because capture is trusted and has to clone. Every step reports progress on the
version record, and every exit ends the record ``ready`` or ``invalid`` and stops the sandbox.

The sandbox is any object with the :class:`Shell` surface (``RuntimeSandbox`` in production, a
fake in tests), so the whole pipeline is unit-testable without AWS or GitHub.
"""

from __future__ import annotations

import json
import logging
import posixpath
import shlex
from dataclasses import dataclass
from typing import Any, Protocol

from strandly.bench import model
from strandly.bench.eligibility import ineligibility
from strandly.bench.github import GitHubReader
from strandly.bench.paths import split_paths
from strandly.bench.prompt import build_prompt, leak_warnings
from strandly.bench.store import INLINE_TESTS_MAX_BYTES, BenchStore
from strandly.bench.validation import STATES, Results, merge_suites, parse_junit, verdict

logger = logging.getLogger(__name__)

WORK_ROOT = "/mnt/workspace/bench"
SETUP_TIMEOUT = 1800
TEST_TIMEOUT = 1800
GIT_TIMEOUT = 900
LOG_TAIL_BYTES = 256_000
BUNDLE_PIECE = "15m"  # each piece fits RuntimeSandbox.read_file's 16 MiB cap


class Shell(Protocol):
    async def execute(self, command: str, *, timeout: float | None = None, cwd: str | None = None) -> Any: ...

    async def read_file(self, path: str) -> bytes: ...

    async def stop_session(self) -> None: ...


class CaptureInvalid(Exception):
    """The task cannot be a benchmark; ``str(e)`` is the ``invalid_reason``."""


@dataclass
class _Ctx:
    store: BenchStore
    shell: Shell
    record: dict[str, Any]
    prefix: str  # S3 key prefix of this version
    repo_dir: str
    out_dir: str


def _tail(text: str) -> str:
    data = (text or "").encode("utf-8", "replace")
    return data[-LOG_TAIL_BYTES:].decode("utf-8", "replace")


async def _run(ctx: _Ctx, command: str, *, timeout: float = GIT_TIMEOUT, cwd: str | None = None, what: str) -> str:
    result = await ctx.shell.execute(command, timeout=timeout, cwd=cwd or ctx.repo_dir)
    if result.exit_code != 0:
        raise RuntimeError(f"{what} failed (exit {result.exit_code}): {_tail(result.stderr or result.stdout)[-500:]}")
    return result.stdout or ""


async def run_capture(
    task_id: str,
    version: int,
    *,
    store: BenchStore,
    github: GitHubReader,
    shell_factory: Any,
) -> dict[str, Any]:
    """Capture ``task_id`` v``version``; returns ``{"status": ..., ...}``. Never raises."""
    record = store.get_version(task_id, version)
    if record is None:
        return {"status": "error", "error": f"unknown task version {task_id} v{version}"}
    if record.get("status") != model.STATUS_QUEUED:
        # A redelivered invoke, or a version already captured: never capture twice.
        return {"status": "skipped", "reason": f"version is {record.get('status')}"}
    try:
        store.update_version(task_id, version, expect=frozenset({model.STATUS_QUEUED}), status=model.STATUS_CAPTURING)
    except Exception as e:  # noqa: BLE001 — lost the race to a concurrent invoke
        logger.info("bench capture %s v%s: not queued any more (%s)", task_id, version, e)
        return {"status": "skipped", "reason": "already started"}

    shell = None
    try:
        shell = shell_factory(model.capture_session_key(task_id, version))
        repo_name = record["repo"].split("/", 1)[1]
        ctx = _Ctx(
            store=store,
            shell=shell,
            record=record,
            prefix=model.artifacts_prefix(task_id, version),
            repo_dir=posixpath.join(WORK_ROOT, f"{task_id}-v{version}", repo_name),
            out_dir=posixpath.join(WORK_ROOT, f"{task_id}-v{version}", "out"),
        )
        final = await _capture(ctx, github)
    except CaptureInvalid as e:
        final = _finish(store, task_id, version, status=model.STATUS_INVALID, invalid_reason=str(e))
    except Exception as e:  # noqa: BLE001 — an infrastructure failure still ends the version
        logger.exception("bench capture %s v%s failed", task_id, version)
        final = _finish(store, task_id, version, status=model.STATUS_INVALID, invalid_reason=f"capture failed: {e}"[:1000])
    finally:
        if shell is not None:
            try:
                await shell.stop_session()
            except Exception:  # noqa: BLE001 — cleanup only
                logger.warning("bench capture %s v%s: could not stop the sandbox", task_id, version)
    return final


def _finish(store: BenchStore, task_id: str, version: int, **fields: Any) -> dict[str, Any]:
    try:
        store.update_version(task_id, version, expect=model.ACTIVE_STATUSES, **fields)
    except Exception:  # noqa: BLE001 — the record already reached a final state
        logger.exception("bench capture %s v%s: could not record %s", task_id, version, fields.get("status"))
    record = store.get_version(task_id, version) or {}
    if record and store.bucket:
        try:
            store.put_json(model.artifacts_prefix(task_id, version) + "task.json", record)
        except Exception:  # noqa: BLE001 — the table row is authoritative while task.json is missing
            logger.exception("bench capture %s v%s: could not write task.json", task_id, version)
    return {"status": fields.get("status"), "invalid_reason": fields.get("invalid_reason")}


async def _capture(ctx: _Ctx, github: GitHubReader) -> dict[str, Any]:
    store, record = ctx.store, ctx.record
    task_id, version, repo = record["task_id"], int(record["version"]), record["repo"]
    profile = model.RepoProfile.from_record(record)

    # 1. GitHub: the PR (re-checking eligibility on fresh data) and the whole issue thread.
    pull = github.pull(repo, int(record["pr_number"]))
    reason = ineligibility(pull.facts, profile.test_path_rules)
    if reason:
        raise CaptureInvalid(reason)
    if not pull.merge_commit_sha or not pull.head_sha:
        raise CaptureInvalid("PR has no merge commit")
    issue_number = pull.issue_number
    thread = github.issue_thread(repo, issue_number)
    prompt = build_prompt(thread, record.get("interface_notes") or "")
    warnings = leak_warnings(prompt, pr_number=pull.facts.number, shas=[pull.merge_commit_sha, pull.head_sha])
    store.put_artifact(ctx.prefix + "prompt.md", prompt, "text/markdown; charset=utf-8")
    store.put_json(ctx.prefix + "issue-thread.json", thread)
    store.update_version(
        task_id, version, expect=frozenset({model.STATUS_CAPTURING}),
        issue_number=issue_number, title=pull.title, merged_at=pull.merged_at,
        merge_commit_sha=pull.merge_commit_sha, pr_head_sha=pull.head_sha, warnings=warnings,
    )

    # 2. Clone, find the base, split the diff into gold/test patches, bundle the base history.
    q = shlex.quote
    repo_dir, out = ctx.repo_dir, ctx.out_dir
    parent = posixpath.dirname(repo_dir)
    await _run(ctx, f"rm -rf {q(parent)} && mkdir -p {q(out)}", cwd="/", what="prepare workspace")
    await _run(ctx, f"git clone --quiet https://github.com/{repo}.git {q(repo_dir)}", cwd=parent, what="clone")
    await _run(
        ctx,
        f"git fetch --quiet origin {q(pull.merge_commit_sha)} +refs/pull/{pull.facts.number}/head:refs/bench/head",
        what="fetch PR commits",
    )
    await _run(ctx, f"git cat-file -e {q(pull.head_sha)}^{{commit}}", what="find PR head")
    base = (await _run(ctx, f"git merge-base {q(pull.merge_commit_sha)}^1 {q(pull.head_sha)}", what="merge-base")).strip()
    changed = (await _run(ctx, f"git diff --name-only --no-renames {q(base)} {q(pull.head_sha)}", what="list changes")).split()
    tests, sources = split_paths(changed, profile.test_path_rules)
    if not tests:
        raise CaptureInvalid("no test changes")
    if not sources:
        raise CaptureInvalid("tests only")
    for name, files in (("test.patch", tests), ("gold.patch", sources)):
        paths = " ".join(q(f) for f in files)
        await _run(
            ctx,
            f"git diff --binary --no-renames {q(base)} {q(pull.head_sha)} -- {paths} > {q(posixpath.join(out, name))}",
            what=f"write {name}",
        )
        await _upload_file(ctx, posixpath.join(out, name), ctx.prefix + name, "text/x-diff; charset=utf-8")
    bundle = posixpath.join(out, "base.bundle")
    await _run(
        ctx,
        f"git branch -f bench-base {q(base)} && git bundle create {q(bundle)} bench-base && git bundle verify {q(bundle)} >/dev/null",
        what="bundle base history",
    )
    bundle_bytes = await _upload_large(ctx, bundle, ctx.prefix + "base.bundle")
    store.update_version(
        task_id, version, expect=frozenset({model.STATUS_CAPTURING}),
        status=model.STATUS_VALIDATING, base_commit=base, test_files=tests, source_files=sources,
        bundle_bytes=bundle_bytes,
    )

    # 3 + 4. Each state: reset the tree, apply patches, set up, run the tests three times.
    runs: dict[str, list[Results]] = {}
    for state in STATES:
        runs[state] = await _validate_state(ctx, profile, base, state)

    v = verdict(runs)
    tests_doc = {"f2p": v.f2p, "p2p": v.p2p, "flaky_excluded": v.flaky, "broken_by_gold": v.broken_by_gold}
    store.put_json(ctx.prefix + "tests.json", tests_doc)
    inline = len(json.dumps(tests_doc)) <= INLINE_TESTS_MAX_BYTES
    fields: dict[str, Any] = {"counts": v.counts, "tests_inline": inline}
    if inline:
        fields.update(f2p=v.f2p, p2p=v.p2p, flaky_excluded=v.flaky)
    if v.invalid_reason:
        return _finish(store, task_id, version, status=model.STATUS_INVALID, invalid_reason=v.invalid_reason, **fields)
    return _finish(store, task_id, version, status=model.STATUS_READY, **fields)


async def _validate_state(ctx: _Ctx, profile: model.RepoProfile, base: str, state: str) -> list[Results]:
    q = shlex.quote
    keep = " ".join(f"-e {q(d)}" for d in profile.keep_dirs)
    steps = [f"git checkout --quiet -f --detach {q(base)}", f"git clean -qfdx {keep}".strip()]
    if state in ("tests", "gold"):
        steps.append(f"git apply --binary {q(posixpath.join(ctx.out_dir, 'test.patch'))}")
    if state == "gold":
        steps.append(f"git apply --binary {q(posixpath.join(ctx.out_dir, 'gold.patch'))}")
    await _run(ctx, " && ".join(steps), what=f"prepare {state} tree")

    setup_log = []
    for step in profile.setup_steps:
        result = await ctx.shell.execute(step, timeout=SETUP_TIMEOUT, cwd=ctx.repo_dir)
        setup_log.append(f"$ {step}\n[exit {result.exit_code}]\n{result.stdout or ''}\n{result.stderr or ''}")
        if result.exit_code != 0:
            ctx.store.put_artifact(ctx.prefix + f"validation/{state}-setup.log", _tail("\n".join(setup_log)))
            raise CaptureInvalid(f"setup failed ({state}): {step[:120]}")
    if setup_log:
        ctx.store.put_artifact(ctx.prefix + f"validation/{state}-setup.log", _tail("\n".join(setup_log)))

    repeats: list[Results] = []
    for repeat in range(1, model.VALIDATION_REPEATS + 1):
        results_dir = posixpath.join(ctx.out_dir, "results", f"{state}-{repeat}")
        await _run(ctx, f"rm -rf {q(results_dir)} && mkdir -p {q(results_dir)}", what="results dir")
        log, parts = [], []
        for cmd in profile.test_commands:
            command = cmd.command.format(out=q(results_dir))
            result = await ctx.shell.execute(command, timeout=TEST_TIMEOUT, cwd=ctx.repo_dir)
            log.append(f"$ {command}\n[exit {result.exit_code}]\n{result.stdout or ''}\n{result.stderr or ''}")
            junit_path = posixpath.join(results_dir, cmd.junit)
            exists = await ctx.shell.execute(f"test -s {q(junit_path)}", timeout=60, cwd=ctx.repo_dir)
            if exists.exit_code != 0:
                log.append(f"[no JUnit results at {junit_path}: suite {cmd.suite} counted as missing]")
                continue
            xml = await ctx.shell.read_file(junit_path)
            ctx.store.put_artifact(ctx.prefix + f"validation/{state}-{repeat}-{cmd.suite}.xml", xml, "application/xml")
            try:
                parts.append(parse_junit(xml, cmd.suite))
            except ValueError as e:
                log.append(f"[{e}]")
        ctx.store.put_artifact(ctx.prefix + f"validation/{state}-{repeat}.log", _tail("\n".join(log)))
        repeats.append(merge_suites(parts))
    return repeats


async def _upload_file(ctx: _Ctx, path: str, key: str, content_type: str) -> None:
    ctx.store.put_artifact(key, await ctx.shell.read_file(path), content_type)


async def _upload_large(ctx: _Ctx, path: str, key: str) -> int:
    """Split ``path`` in the sandbox and stream the pieces into one multipart object."""
    q = shlex.quote
    pieces_dir = path + ".pieces"
    await _run(
        ctx,
        f"rm -rf {q(pieces_dir)} && mkdir -p {q(pieces_dir)} && split -b {BUNDLE_PIECE} -d -a 4 {q(path)} {q(pieces_dir + '/p.')}",
        what="split bundle",
    )
    listing = await _run(ctx, f"ls -1 {q(pieces_dir)}", what="list bundle pieces")
    upload = ctx.store.multipart(key)
    try:
        for name in sorted(listing.split()):
            upload.write(await ctx.shell.read_file(posixpath.join(pieces_dir, name)))
        upload.complete()
    except BaseException:
        upload.abort()
        raise
    return upload.size
