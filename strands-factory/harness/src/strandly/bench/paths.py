"""Test path rules: small globs (``**``, ``*``, ``?``, ``{a,b}``) matched against repo paths.

Rules are explicit per repo (``tests/**``, ``web/**/*.test.{ts,tsx}``) rather than a substring
guess, so a file called ``latest.py`` is never a test and ``web/src/x.test.ts`` always is.
"""

from __future__ import annotations

import re
from functools import lru_cache


def _expand_braces(pattern: str) -> list[str]:
    start = pattern.find("{")
    if start < 0:
        return [pattern]
    end = pattern.find("}", start)
    if end < 0:
        return [pattern]
    head, body, tail = pattern[:start], pattern[start + 1 : end], pattern[end + 1 :]
    return [x for alt in body.split(",") for x in _expand_braces(head + alt + tail)]


def _glob_to_regex(pattern: str) -> str:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")  # zero or more whole directories
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return "".join(out)


@lru_cache(maxsize=256)
def _compiled(rules: tuple[str, ...]) -> re.Pattern[str]:
    alternatives = [_glob_to_regex(p) for rule in rules for p in _expand_braces(rule.strip()) if p]
    if not alternatives:
        return re.compile(r"(?!)")  # matches nothing
    return re.compile("^(?:" + "|".join(alternatives) + ")$")


def is_test_path(path: str, rules: tuple[str, ...] | list[str]) -> bool:
    return bool(_compiled(tuple(rules)).match(path.lstrip("/")))


def split_paths(paths: list[str], rules: tuple[str, ...] | list[str]) -> tuple[list[str], list[str]]:
    """``(test_files, source_files)``, each sorted and de-duplicated."""
    tests, sources = set(), set()
    for path in paths:
        if path:
            (tests if is_test_path(path, rules) else sources).add(path)
    return sorted(tests), sorted(sources)
