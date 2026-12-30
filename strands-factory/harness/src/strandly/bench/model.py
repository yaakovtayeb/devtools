"""Benchmark ids, statuses and per-repo profiles."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone

BENCHMARKS_TABLE_ENV = "STRANDLY_BENCHMARKS_TABLE"
# Artifacts live in the session bucket under this prefix (`benchmarks/<task_id>/v<n>/`).
ARTIFACTS_PREFIX = "benchmarks"
RUN_ARTIFACTS_PREFIX = "benchmark-runs"
# S3 tag that the bucket's lifecycle rule expires after ARCHIVE_RETENTION_DAYS.
ARCHIVED_TAG_KEY = "archived"
ARCHIVED_TAG_VALUE = "true"
ARCHIVE_RETENTION_DAYS = 30

# The runtime payload that starts a capture (agent runtime, no model).
CAPTURE_ACTION = "bench_capture"
CAPTURE_SESSION_PREFIX = "bench-capture-"

# Task version statuses. ``archived`` is a separate flag on the task, not a status.
STATUS_QUEUED = "queued"
STATUS_CAPTURING = "capturing"
STATUS_VALIDATING = "validating"
STATUS_READY = "ready"
STATUS_INVALID = "invalid"
ACTIVE_STATUSES = frozenset({STATUS_QUEUED, STATUS_CAPTURING, STATUS_VALIDATING})
FINAL_STATUSES = frozenset({STATUS_READY, STATUS_INVALID})

# Validation thresholds (spec §5.4).
VALIDATION_REPEATS = 3
MAX_FLAKY_FRACTION = 0.10
INTERFACE_NOTES_MAX_CHARS = 4_000

_REPO = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
_TASK_ID = re.compile(r"^bench-[a-z0-9-]{1,140}-pr[0-9]{1,9}$")
_SLUG = re.compile(r"[^a-z0-9]+")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def valid_repo(repo: str) -> bool:
    return bool(_REPO.match(repo or ""))


def valid_task_id(task_id: str) -> bool:
    return bool(_TASK_ID.match(task_id or ""))


def task_id_for(repo: str, pr_number: int) -> str:
    """``bench-<owner>-<repo>-pr<N>``, lowercase, punctuation folded to ``-``."""
    if not valid_repo(repo):
        raise ValueError(f"not an owner/repo: {repo!r}")
    if not isinstance(pr_number, int) or isinstance(pr_number, bool) or pr_number < 1:
        raise ValueError(f"not a PR number: {pr_number!r}")
    owner, name = repo.split("/", 1)
    slug = "-".join(_SLUG.sub("-", part.lower()).strip("-") for part in (owner, name))
    return f"bench-{slug}-pr{pr_number}"


def version_sk(version: int) -> str:
    return f"v#{version:04d}"


def artifacts_prefix(task_id: str, version: int) -> str:
    """Key prefix (no bucket) of one task version's artifacts, ending in ``/``."""
    return f"{ARTIFACTS_PREFIX}/{task_id}/v{version}/"


def capture_session_key(task_id: str, version: int) -> str:
    return f"{CAPTURE_SESSION_PREFIX}{task_id}-v{version}"


def new_run_id(now: datetime | None = None) -> str:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d")
    return f"brun-{stamp}-{secrets.token_hex(4)}"


@dataclass(frozen=True)
class TestCommand:
    """One test suite: the command writes JUnit XML to ``{out}/<junit>``."""

    suite: str  # short id prefix for its tests, e.g. "py" or "web"
    command: str  # may use {out} (absolute results dir); runs from the repo root
    junit: str  # file name the command writes inside {out}


@dataclass(frozen=True)
class RepoProfile:
    """How to recognise tests, set up and test one repo. Stored with each task version."""

    test_path_rules: tuple[str, ...]
    setup_steps: tuple[str, ...] = ()
    test_commands: tuple[TestCommand, ...] = ()
    # Directories kept across state switches (`git clean -x` would otherwise remove them).
    keep_dirs: tuple[str, ...] = (".venv", "node_modules", "web/node_modules")

    def to_record(self) -> dict:
        return {
            "test_path_rules": list(self.test_path_rules),
            "setup_steps": list(self.setup_steps),
            "test_commands": [vars(c).copy() for c in self.test_commands],
            "keep_dirs": list(self.keep_dirs),
        }

    @classmethod
    def from_record(cls, record: dict) -> RepoProfile:
        return cls(
            test_path_rules=tuple(record.get("test_path_rules") or ()),
            setup_steps=tuple(record.get("setup_steps") or ()),
            test_commands=tuple(TestCommand(**c) for c in record.get("test_commands") or ()),
            keep_dirs=tuple(record.get("keep_dirs") or ()),
        )


_VIMAX = RepoProfile(
    test_path_rules=("tests/**", "web/**/*.test.{mjs,ts,tsx,js}", "web/test/**"),
    setup_steps=(
        "uv sync --frozen --group dev",
        # Commits before the headless-OpenCV change pin opencv-python, which needs libGL.
        'uv run python -c "import cv2" 2>/dev/null || uv pip install '
        '"opencv-python-headless==$(uv pip show opencv-python | awk \'/^Version/{print $2}\')"',
        "(cd web && npm ci --no-audit --no-fund)",
    ),
    test_commands=(
        TestCommand("py", "uv run python -m pytest -q tests --junitxml={out}/py.xml", "py.xml"),
        TestCommand(
            "web", "cd web && npx vitest run --reporter=junit --outputFile={out}/web.xml", "web.xml"
        ),
    ),
)

# Generic fallback for a managed repo without its own profile: tests are recognised, but there is
# no setup, so capture usually ends `invalid` (setup failed) until a profile is added here.
DEFAULT_PROFILE = RepoProfile(
    test_path_rules=(
        "tests/**",
        "test/**",
        "**/test_*.py",
        "**/*_test.py",
        "**/*.test.{js,jsx,ts,tsx,mjs,cjs}",
        "**/*.spec.{js,jsx,ts,tsx,mjs,cjs}",
    ),
)

REPO_PROFILES: dict[str, RepoProfile] = {"yaakovtayeb/vimax": _VIMAX}


def profile_for(repo: str) -> RepoProfile:
    return REPO_PROFILES.get((repo or "").lower(), DEFAULT_PROFILE)

