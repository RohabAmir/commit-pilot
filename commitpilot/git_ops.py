"""Thin wrappers around git for committing and pushing."""
from __future__ import annotations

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


def record_history(root: Path, plan: ChangePlan) -> None:
    """Append to an in-repo log so future runs know what was already done."""
    path = root / HISTORY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    files = ", ".join(f.path for f in plan.files)
    with path.open("a") as fh:
        if fh.tell() == 0:
            fh.write("# CommitPilot history\n\nAutomated changes made by CommitPilot.\n\n")
        fh.write(f"- {stamp}: **{plan.title}** — {plan.rationale.strip()} (files: {files})\n")


def commit_and_push(root: Path, plan: ChangePlan, author_name: str, author_email: str,
                    branch: str) -> str:
    git(root, "config", "user.name", author_name)
    git(root, "config", "user.email", author_email)
    git(root, "add", "-A")
    if not git(root, "status", "--porcelain"):
        raise RuntimeError("nothing to commit")
    # The trailer makes it transparent that the change was machine-generated.
    message = plan.commit_message.strip() + "\n\nAutomated-by: CommitPilot"
    git(root, "commit", "-q", "-m", message)
    sha = git(root, "rev-parse", "--short", "HEAD")
    git(root, "push", "origin", f"HEAD:{branch}")
    return sha
