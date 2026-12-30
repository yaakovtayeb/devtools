"""The runtime's benchmark capture mode: ``{"action": "bench_capture"}`` (no model, no run)."""

from __future__ import annotations

import asyncio

import pytest

from strandly.bench.runtime import parse_capture_request
from strandly.core.config import Config


def _app(monkeypatch):
    pytest.importorskip("bedrock_agentcore")
    import strandly.bench.runtime as bench_runtime
    import strandly.serve.agentcore_app as ac

    calls = []

    async def fake_capture(config, task_id, version):
        calls.append((task_id, version))
        return {"status": "ready"}

    def no_turn(*_a, **_kw):
        raise AssertionError("capture mode must never start an agent turn")

    monkeypatch.setattr(bench_runtime, "capture_from_config", fake_capture)
    monkeypatch.setattr(ac, "run_turn", no_turn)
    return ac.build_app(Config(values={})), calls


async def test_capture_is_accepted_and_runs_in_the_background(monkeypatch):
    app, calls = _app(monkeypatch)
    res = await app.handlers["main"]({"action": "bench_capture", "bench": {"task_id": "bench-a-b-pr1", "version": 2}})
    assert res == {"status": "accepted", "task_id": "bench-a-b-pr1", "version": 2}
    for _ in range(50):
        await asyncio.sleep(0)
    assert calls == [("bench-a-b-pr1", 2)]


async def test_a_bad_capture_payload_is_refused_without_work(monkeypatch):
    app, calls = _app(monkeypatch)
    res = await app.handlers["main"]({"action": "bench_capture", "bench": {"task_id": "../etc", "version": 1}})
    assert res["status"] == "error" and calls == []


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"bench": "x"},
        {"bench": {"task_id": "bench-a-b-pr1"}},
        {"bench": {"task_id": "bench-a-b-pr1", "version": True}},
        {"bench": {"task_id": "bench-a-b-pr1", "version": 0}},
        {"bench": {"task_id": "nope", "version": 1}},
    ],
)
def test_parse_capture_request_rejects(payload):
    with pytest.raises(ValueError):
        parse_capture_request(payload)
