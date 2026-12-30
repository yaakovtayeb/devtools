"""Agent-runtime glue for capture mode: ``{"action": "bench_capture", "bench": {...}}``.

The payload carries only ids; the version record in the benchmarks table is the record of truth
(created ``queued`` by the dashboard API after its admin check), so a doctored payload can at most
start the capture of a version that an admin already queued, and a version captures once.
"""

from __future__ import annotations

from typing import Any

from strandly.bench import model
from strandly.bench.capture import run_capture
from strandly.bench.github import GitHubReader
from strandly.bench.store import BenchStore
from strandly.core.config import Config
from strandly.core.context import RuntimeContext


def parse_capture_request(payload: dict[str, Any]) -> tuple[str, int]:
    """``(task_id, version)`` from a capture payload. Raises ``ValueError``."""
    bench = payload.get("bench")
    if not isinstance(bench, dict):
        raise ValueError("bench_capture needs a 'bench' object")
    task_id, version = bench.get("task_id"), bench.get("version")
    if not isinstance(task_id, str) or not model.valid_task_id(task_id):
        raise ValueError("bench_capture: invalid task_id")
    if not isinstance(version, int) or isinstance(version, bool) or not 1 <= version <= 9999:
        raise ValueError("bench_capture: invalid version")
    return task_id, version


def store_from_config(config: Config) -> BenchStore | None:
    table = config.get(model.BENCHMARKS_TABLE_ENV)
    if not table:
        return None
    return BenchStore(table, config.session_bucket, region=config.aws_region)


async def capture_from_config(config: Config, task_id: str, version: int) -> dict[str, Any]:
    store = store_from_config(config)
    if store is None:
        return {"status": "error", "error": f"{model.BENCHMARKS_TABLE_ENV} is not configured"}

    def shell_factory(session_key: str) -> Any:
        # The production sandbox factory: the sandbox's own git credential and the session TTL.
        from strandly.sandbox.select import build_sandbox

        return build_sandbox(config, RuntimeContext(session_key=session_key))

    # Read-only GitHub use (PR, issue thread) with the deployment's token.
    return await run_capture(
        task_id, version, store=store, github=GitHubReader(config.github_token), shell_factory=shell_factory
    )
