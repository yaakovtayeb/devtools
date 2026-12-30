"""Pure benchmark rules: ids, test path rules, eligibility, JUnit + verdict, prompt."""

from __future__ import annotations

import pytest

from strandly.bench import model
from strandly.bench.eligibility import PullFacts, ineligibility
from strandly.bench.paths import is_test_path, split_paths
from strandly.bench.prompt import build_prompt, leak_warnings
from strandly.bench.validation import FAILED, MISSING, PASSED, SKIPPED, parse_junit, verdict

VIMAX_RULES = model.profile_for("yaakovtayeb/ViMax").test_path_rules


# ---- ids ---------------------------------------------------------------------------


def test_task_id_is_lowercase_and_folds_punctuation():
    assert model.task_id_for("yaakovtayeb/ViMax", 11) == "bench-yaakovtayeb-vimax-pr11"
    assert model.task_id_for("Some-Org/my.repo_x", 3) == "bench-some-org-my-repo-x-pr3"
    assert model.valid_task_id("bench-yaakovtayeb-vimax-pr11")


@pytest.mark.parametrize("repo,pr", [("noslash", 1), ("a/b/c", 1), ("a/b", 0), ("a/b", True), ("a/b", "7")])
def test_task_id_rejects_bad_input(repo, pr):
    with pytest.raises(ValueError):
        model.task_id_for(repo, pr)


def test_version_keys_sort_numerically_and_run_ids_are_dated():
    assert model.version_sk(2) < model.version_sk(10)
    assert model.artifacts_prefix("bench-a-b-pr1", 2) == "benchmarks/bench-a-b-pr1/v2/"
    assert model.new_run_id().startswith("brun-")


def test_profile_round_trips_and_unknown_repos_get_the_default():
    vimax = model.profile_for("YAAKOVTAYEB/vimax")
    assert model.RepoProfile.from_record(vimax.to_record()) == vimax
    assert model.profile_for("other/repo") is model.DEFAULT_PROFILE


# ---- test path rules ---------------------------------------------------------------


@pytest.mark.parametrize(
    "path,expected",
    [
        ("tests/test_sagemaker_image_generator.py", True),
        ("tests/fixtures/data/x.json", True),
        ("web/src/features/x/SageMakerPicker.test.tsx", True),
        ("web/lib/a.test.mjs", True),
        ("web/test/setup.ts", True),
        ("web/src/a.test.css", False),
        ("latest.py", False),
        ("src/tests_helper.py", False),
        ("vimax/agents/sagemaker.py", False),
        ("web/src/x.ts", False),
    ],
)
def test_vimax_test_path_rules(path, expected):
    assert is_test_path(path, VIMAX_RULES) is expected


def test_double_star_slash_matches_zero_directories():
    assert is_test_path("test_x.py", ("**/test_*.py",))
    assert is_test_path("a/b/test_x.py", ("**/test_*.py",))
    assert not is_test_path("anything", ())


def test_split_paths_dedupes_and_sorts():
    assert split_paths(["b.py", "tests/t.py", "a.py", "a.py", ""], VIMAX_RULES) == (["tests/t.py"], ["a.py", "b.py"])


# ---- eligibility -------------------------------------------------------------------


def _pr(**kw):
    base = dict(repo="yaakovtayeb/ViMax", number=11, merged=True, closing_issues=(("yaakovtayeb/ViMax", 10),), files=("tests/test_a.py", "vimax/a.py"))
    return PullFacts(**{**base, **kw})


@pytest.mark.parametrize(
    "kw,reason",
    [
        ({}, None),
        ({"merged": False}, "not merged"),
        ({"closing_issues": ()}, "no linked issue"),
        ({"closing_issues": (("yaakovtayeb/ViMax", 1), ("yaakovtayeb/ViMax", 2))}, "fixes 2 issues"),
        ({"closing_issues": (("other/repo", 1),)}, "issue in another repo"),
        ({"files": ("README.md", "docs/x.md")}, "no test changes"),
        ({"files": ("tests/test_a.py",)}, "tests only"),
    ],
)
def test_ineligibility_reasons(kw, reason):
    assert ineligibility(_pr(**kw), VIMAX_RULES) == reason


def test_issue_repo_compare_is_case_insensitive():
    assert ineligibility(_pr(closing_issues=(("YaakovTayeb/vimax", 10),)), VIMAX_RULES) is None


# ---- JUnit -------------------------------------------------------------------------

PYTEST_XML = """<?xml version="1.0"?>
<testsuites><testsuite name="pytest">
  <testcase classname="tests.test_a.TestA" name="test_ok" time="0.1"/>
  <testcase classname="tests.test_a.TestA" name="test_bad"><failure message="x"/></testcase>
  <testcase classname="tests.test_a.TestA" name="test_err"><error message="x"/></testcase>
  <testcase classname="tests.test_a.TestA" name="test_skip"><skipped/></testcase>
</testsuite></testsuites>"""

VITEST_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<testsuites name="vitest tests"><testsuite name="src/a.test.ts">
  <testcase classname="src/a.test.ts" name="picker &gt; lists models" time="0.01"></testcase>
</testsuite></testsuites>"""


def test_parse_pytest_junit():
    assert parse_junit(PYTEST_XML, "py") == {
        "py::tests.test_a.TestA::test_ok": PASSED,
        "py::tests.test_a.TestA::test_bad": FAILED,
        "py::tests.test_a.TestA::test_err": FAILED,
        "py::tests.test_a.TestA::test_skip": SKIPPED,
    }


def test_parse_vitest_junit():
    assert parse_junit(VITEST_XML.encode(), "web") == {"web::src/a.test.ts::picker > lists models": PASSED}


def test_parse_junit_rejects_garbage():
    with pytest.raises(ValueError, match="unreadable"):
        parse_junit("<nope", "py")


# ---- verdict -----------------------------------------------------------------------


def _runs(base, tests, gold, repeats=3):
    return {"base": [dict(base) for _ in range(repeats)], "tests": [dict(tests) for _ in range(repeats)], "gold": [dict(gold) for _ in range(repeats)]}


def test_verdict_derives_f2p_and_p2p():
    old = {f"py::old::t{i}": PASSED for i in range(20)}
    runs = _runs(
        base=old,
        tests={**old, "py::new::fails_first": FAILED},  # new test exists and fails before the fix
        gold={**old, "py::new::fails_first": PASSED, "py::new::import_error_before": PASSED},
    )
    v = verdict(runs)
    assert v.f2p == ["py::new::fails_first", "py::new::import_error_before"]  # missing → pass counts
    assert len(v.p2p) == 20 and v.flaky == [] and v.invalid_reason is None
    assert v.counts == {"tests": 22, "f2p": 2, "p2p": 20, "flaky": 0}


def test_verdict_excludes_flaky_tests_and_invalidates_over_ten_percent():
    old = {f"py::old::t{i}": PASSED for i in range(20)}
    runs = _runs(old, {**old, "py::n::x": FAILED}, {**old, "py::n::x": PASSED})
    runs["gold"][1]["py::old::t0"] = FAILED  # flips once
    v = verdict(runs)
    assert v.flaky == ["py::old::t0"] and "py::old::t0" not in v.p2p and v.invalid_reason is None
    for i in range(1, 4):
        runs["tests"][2][f"py::old::t{i}"] = FAILED
    assert verdict(runs).invalid_reason.startswith("flaky: 4 of 21")


def test_verdict_invalid_when_gold_breaks_a_base_test():
    runs = _runs({"py::a": PASSED}, {"py::a": PASSED, "py::n": FAILED}, {"py::a": FAILED, "py::n": PASSED})
    v = verdict(runs)
    assert v.broken_by_gold == ["py::a"] and v.invalid_reason == "gold patch fails 1 test(s) that pass on base"


def test_verdict_invalid_without_f2p():
    runs = _runs({"py::a": PASSED}, {"py::a": PASSED}, {"py::a": PASSED})
    assert verdict(runs).invalid_reason == "no FAIL_TO_PASS tests"


def test_verdict_needs_every_state():
    with pytest.raises(ValueError):
        verdict({"base": [{}], "tests": [{}]})


def test_a_test_missing_in_gold_is_neither_list():
    runs = _runs({}, {"py::gone": FAILED, "py::n": FAILED}, {"py::n": PASSED})
    v = verdict(runs)
    assert "py::gone" not in v.f2p + v.p2p and MISSING


# ---- prompt ------------------------------------------------------------------------

THREAD = {
    "issue": {"title": "Add SageMaker", "body": "Please add it.", "created_at": "2026-12-01T00:00:00Z", "user": {"login": "alice"}},
    "comments": [
        {"body": "Opened #11 for this (abc1234def)", "created_at": "2026-12-02T00:00:00Z", "user": {"login": "factorybot"}},
        {"body": "See https://github.com/o/r/pull/11", "created_at": "2026-12-03T00:00:00Z", "user": {"login": "bob"}},
    ],
}


def test_prompt_has_the_whole_thread_in_order_and_notes_last():
    text = build_prompt(THREAD, "Use `SageMakerImageGenerator(endpoint=...)`.")
    assert text.startswith("# Add SageMaker\n")
    assert text.index("@alice") < text.index("@factorybot") < text.index("@bob") < text.index("## Interface notes")
    assert "Use `SageMakerImageGenerator" in text
    assert "Interface notes" not in build_prompt(THREAD)


def test_leak_warnings_spot_pr_and_commit_mentions():
    text = build_prompt(THREAD)
    sha = "abc1234def" + "0" * 30
    assert leak_warnings(text, pr_number=11, shas=[sha, "ffffffff"]) == [
        "thread links /pull/11",
        "thread mentions PR #11",
        "thread mentions commit abc1234",
    ]
    assert leak_warnings("issue #110 and #1", pr_number=11, shas=[]) == []
