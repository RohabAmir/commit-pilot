"""Entry point: python -m commitpilot

Pipeline: snapshot repo -> ask Claude for one change -> validate & apply ->
run tests -> (retry with feedback on failure) -> record history -> commit -> push.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import anthropic

from . import applier, git_ops
from .config import Config
from .planner import PlanningError, request_plan
from .repo_context import build_context


def log(msg: str) -> None:
    print(f"[commitpilot] {msg}", flush=True)


def write_summary(text: str) -> None:
    """Show a run summary on the GitHub Actions run page."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as fh:
            fh.write(text + "\n")


def main() -> int:
    cfg = Config.from_env()
    root = Path(cfg.target_dir)
    if not (root / ".git").exists():
        log(f"target checkout not found at {root}")
        return 2

    client = anthropic.Anthropic()
    feedback: str | None = None

    for attempt in range(1, cfg.max_attempts + 1):
        log(f"attempt {attempt}/{cfg.max_attempts}: planning")
        context = build_context(root, cfg.roadmap_file, cfg.max_context_chars)
        try:
            plan = request_plan(client, cfg.model, cfg.effort, cfg.target_repo, context, feedback)
        except (PlanningError, json.JSONDecodeError, KeyError, TypeError) as exc:
            feedback = f"Planning failed: {exc}"
            log(feedback)
            continue

        log(f"plan: {plan.title} ({len(plan.files)} file(s))")
        try:
            applier.apply(plan, root, cfg.protected_paths)
        except (applier.UnsafeChange, OSError) as exc:
            applier.rollback(root)
            feedback = f"Change rejected by safety checks: {exc}"
            log(feedback)
            continue

        ok, output = applier.run_tests(root, cfg.test_command)
        if not ok:
            applier.rollback(root)
            feedback = f"Tests failed after your change. Output:\n{output}"
            log("tests failed; rolled back")
            continue

        git_ops.record_history(root, plan)
        if cfg.dry_run:
            log("DRY_RUN=true: change applied and tested locally, not committed")
            write_summary(f"### CommitPilot (dry run)\n**{plan.title}**\n\n{plan.rationale}")
            return 0

        sha = git_ops.commit_and_push(root, plan, cfg.author_name, cfg.author_email, cfg.branch)
        log(f"pushed {sha} to {cfg.target_repo}@{cfg.branch}")
        write_summary(
            f"### CommitPilot pushed `{sha}` to `{cfg.target_repo}`\n"
            f"**{plan.title}**\n\n{plan.rationale}\n\n"
            "Files: " + ", ".join(f"`{f.path}`" for f in plan.files)
        )
        return 0

    log("all attempts failed; nothing was committed")
    write_summary(f"### CommitPilot: no commit today\nLast error:\n```\n{feedback}\n```")
    return 1


if __name__ == "__main__":
    sys.exit(main())
