"""The rerun prompt: the entire issue thread plus the admin's interface notes (spec decision 7)."""

from __future__ import annotations

import re
from typing import Any


def build_prompt(thread: dict[str, Any], interface_notes: str = "") -> str:
    """``prompt.md``: issue title, body, then every comment in order with author and date."""
    issue = thread.get("issue") or {}
    lines = [f"# {issue.get('title') or ''}".rstrip(), ""]
    author, created = _who(issue), issue.get("created_at") or ""
    lines += [f"_Opened by {author} on {created}_", "", (issue.get("body") or "").strip(), ""]
    for comment in thread.get("comments") or []:
        lines += [
            "---",
            "",
            f"**Comment by {_who(comment)} on {comment.get('created_at') or ''}**",
            "",
            (comment.get("body") or "").strip(),
            "",
        ]
    notes = (interface_notes or "").strip()
    if notes:
        lines += ["---", "", "## Interface notes", "", notes, ""]
    return "\n".join(lines).rstrip() + "\n"


def _who(item: dict[str, Any]) -> str:
    login = ((item.get("user") or {}).get("login")) or "unknown"
    return f"@{login}"


def leak_warnings(text: str, *, pr_number: int, shas: list[str]) -> list[str]:
    """Places where the prompt already points at the solution (warned in the UI, never removed)."""
    found = []
    if re.search(rf"(?<![\w/])#{pr_number}\b", text):
        found.append(f"thread mentions PR #{pr_number}")
    if re.search(rf"/pull/{pr_number}\b", text):
        found.append(f"thread links /pull/{pr_number}")
    lowered = text.lower()
    for sha in shas:
        sha = (sha or "").lower()
        if len(sha) < 7:
            continue
        for match in re.finditer(r"\b[0-9a-f]{7,40}\b", lowered):
            if sha.startswith(match.group(0)):
                found.append(f"thread mentions commit {sha[:7]}")
                break
    return sorted(set(found))
