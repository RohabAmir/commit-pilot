"""Safely writes a ChangePlan to disk, verifies it, and can roll it back.

Model output is untrusted input. Every path is resolved and confined to the
repository root, and protected paths (.git, CI workflows) are refused, so a
bad plan can never escape the checkout or rewrite the pipeline that runs it.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .planner import ChangePlan

MAX_FILES = 6


class UnsafeChange(ValueError):
    pass


def resolve_safe(root: Path, rel_path: str, protected: list[str]) -> Path:
    if not rel_path or rel_path.startswith(("/", "\\")) or "\x00" in rel_path:
        raise UnsafeChange(f"invalid path: {rel_path!r}")
    root = root.resolve()
    target = (root / rel_path).resolve()
    if root != target and root not in target.parents:
        raise UnsafeChange(f"path escapes repository: {rel_path!r}")
    rel = target.relative_to(root).as_posix()
    for prefix in protected:
        if rel == prefix.rstrip("/") or rel.startswith(prefix):
            raise UnsafeChange(f"protected path: {rel_path!r}")
    return target


def validate(plan: ChangePlan, root: Path, protected: list[str]) -> None:
    if not plan.files:
        raise UnsafeChange("plan contains no file changes")
    if len(plan.files) > MAX_FILES:
        raise UnsafeChange(f"plan touches {len(plan.files)} files (max {MAX_FILES})")
    for change in plan.files:
        resolve_safe(root, change.path, protected)
        if change.action == "update" and not (root / change.path).is_file():
            raise UnsafeChange(f"cannot update missing file: {change.path}")
        if change.action == "delete" and not (root / change.path).is_file():
            raise UnsafeChange(f"cannot delete missing file: {change.path}")


def check_touched(plan: ChangePlan, root: Path, protected: list[str], max_files: int) -> None:
    """Validate changes that were already made on disk (Claude Code engine)."""
    if not plan.files:
        raise UnsafeChange("no files were changed")
    if len(plan.files) > max_files:
        raise UnsafeChange(f"change touches {len(plan.files)} files (max {max_files})")
    for change in plan.files:
        resolve_safe(root, change.path, protected)


def apply(plan: ChangePlan, root: Path, protected: list[str]) -> None:
    validate(plan, root, protected)
    for change in plan.files:
        target = resolve_safe(root, change.path, protected)
        if change.action == "delete":
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            content = change.content if change.content.endswith("\n") else change.content + "\n"
            target.write_text(content)


def rollback(root: Path) -> None:
    """Discard every uncommitted change, including new untracked files."""
    subprocess.run(["git", "reset", "--hard", "-q"], cwd=root, check=True)
    subprocess.run(["git", "clean", "-fdq"], cwd=root, check=True)


def quiet_env() -> dict:
    """Environment for child processes, without the Actions job-summary file, so test
    runners (e.g. Vitest) don't add their own reports to CommitPilot's run summary."""
    env = dict(os.environ)
    env.pop("GITHUB_STEP_SUMMARY", None)
    return env


def run_tests(root: Path, command: str, timeout: int = 900) -> tuple[bool, str]:
    if not command:
        return True, "no TEST_COMMAND configured; skipped"
    try:
        proc = subprocess.run(command, shell=True, cwd=root, capture_output=True,
                              text=True, timeout=timeout, env=quiet_env())
    except subprocess.TimeoutExpired:
        return False, f"test command timed out after {timeout}s"
    return proc.returncode == 0, (proc.stdout + proc.stderr)[-8000:]
