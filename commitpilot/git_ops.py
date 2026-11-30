"""Thin wrappers around git for branching, committing and pushing."""
from __future__ import annotations

import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .planner import ChangePlan
from .repo_context import HISTORY_FILE


def git(root: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed:\n{proc.stderr}")
    return proc.stdout.strip()


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def branch_name(plan: ChangePlan) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", plan.title.lower()).strip("-")[:40].strip("-") or "change"
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H%M")
    return f"commitpilot/{stamp}-{slug}"


def record_history(root: Path, plan: ChangePlan) -> None:
    """Append to an in-repo log so future runs know what was already done."""
    path = root / HISTORY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    files = ", ".join(f.path for f in plan.files)
    with path.open("a") as fh:
        if fh.tell() == 0:
            fh.write("# CommitPilot history\n\nAutomated changes made by CommitPilot.\n\n")
        fh.write(f"- {today()}: **{plan.title}** — {plan.rationale.strip()} (files: {files})\n")


def commit(root: Path, plan: ChangePlan, author_name: str, author_email: str,
           branch: str | None = None) -> str:
    """Commit all changes (optionally on a new branch) and return the short SHA."""
    git(root, "config", "user.name", author_name)
    git(root, "config", "user.email", author_email)
    if branch:
        git(root, "checkout", "-q", "-b", branch)
    git(root, "add", "-A")
    if not git(root, "status", "--porcelain"):
        raise RuntimeError("nothing to commit")
    # The trailer makes it transparent that the change was machine-generated.
    message = plan.commit_message.strip() + "\n\nAutomated-by: CommitPilot"
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "--short", "HEAD")


def push(root: Path, remote_branch: str) -> None:
    git(root, "push", "-q", "origin", f"HEAD:refs/heads/{remote_branch}")
