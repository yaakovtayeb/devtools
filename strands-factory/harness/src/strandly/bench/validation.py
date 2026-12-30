"""JUnit results → FAIL_TO_PASS / PASS_TO_PASS / flaky, and the task's validity (spec §5.4).

A test id is ``<suite>::<classname>::<name>`` (``py::tests.test_x.TestY::test_z``). Outcomes are
``passed``, ``failed`` (failure or error), ``skipped``; a test absent from a run is ``missing``.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from strandly.bench.model import MAX_FLAKY_FRACTION

PASSED, FAILED, SKIPPED, MISSING = "passed", "failed", "skipped", "missing"
STATES = ("base", "tests", "gold")

Results = dict[str, str]  # test id → outcome, for one run of every suite


def parse_junit(xml_text: str | bytes, suite: str) -> Results:
    """Outcomes per test from one JUnit XML document (pytest or vitest). Raises ``ValueError``."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise ValueError(f"unreadable JUnit XML ({suite}): {e}") from e
    out: Results = {}
    for case in root.iter("testcase"):
        name = case.get("name") or ""
        classname = case.get("classname") or case.get("file") or ""
        test_id = f"{suite}::{classname}::{name}"
        tags = {child.tag for child in case}
        if tags & {"failure", "error"}:
            outcome = FAILED
        elif "skipped" in tags:
            outcome = SKIPPED
        else:
            outcome = PASSED
        # A duplicated id (parametrized names that collapse) keeps the worst outcome.
        if out.get(test_id) != FAILED:
            out[test_id] = outcome
    return out


@dataclass
class Verdict:
    f2p: list[str]
    p2p: list[str]
    flaky: list[str]
    invalid_reason: str | None
    counts: dict[str, int] = field(default_factory=dict)
    broken_by_gold: list[str] = field(default_factory=list)


def _outcomes(runs: list[Results], test_id: str) -> set[str]:
    return {run.get(test_id, MISSING) for run in runs}


def verdict(runs: Mapping[str, list[Results]]) -> Verdict:
    """Derive the task's tests from ``{state: [results per repeat]}`` for the three states."""
    for state in STATES:
        if not runs.get(state):
            raise ValueError(f"no results for state {state!r}")
    every = sorted({t for state in STATES for run in runs[state] for t in run})
    flaky = sorted(t for t in every if any(len(_outcomes(runs[s], t)) > 1 for s in STATES))
    stable = [t for t in every if t not in set(flaky)]

    def only(state: str, test_id: str) -> str:
        (outcome,) = _outcomes(runs[state], test_id)
        return outcome

    f2p = [t for t in stable if only("tests", t) in (FAILED, MISSING) and only("gold", t) == PASSED]
    p2p = [t for t in stable if only("tests", t) == PASSED and only("gold", t) == PASSED]
    broken = [t for t in stable if only("base", t) == PASSED and only("gold", t) != PASSED]
    counts = {"tests": len(every), "f2p": len(f2p), "p2p": len(p2p), "flaky": len(flaky)}

    reason = None
    if every and len(flaky) / len(every) > MAX_FLAKY_FRACTION:
        reason = f"flaky: {len(flaky)} of {len(every)} tests changed between repeats"
    elif broken:
        reason = f"gold patch fails {len(broken)} test(s) that pass on base"
    elif not f2p:
        reason = "no FAIL_TO_PASS tests"
    return Verdict(f2p=f2p, p2p=p2p, flaky=flaky, invalid_reason=reason, counts=counts, broken_by_gold=broken)


def merge_suites(parts: Iterable[Results]) -> Results:
    merged: Results = {}
    for part in parts:
        merged.update(part)
    return merged
