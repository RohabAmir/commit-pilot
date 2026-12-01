"""Entry point: python -m commitpilot

Pipeline: snapshot repo -> ask Claude for one change -> validate & apply ->
run tests -> (retry with feedback on failure) -> record history ->
  PR mode:     branch -> push -> open PR -> auto-merge -> wait for CI -> merged / closed
  direct mode: commit -> push to the target branch
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import anthropic

from . import applier, claude_code_engine, git_ops
from .config import Config
from .github_api import GitHub, GitHubError
from .planner import ChangePlan, PlanningError, request_plan
from .repo_context import build_context


def log(msg: str) -> None:
    print(f"[commitpilot] {msg}", flush=True)


def write_summary(text: str) -> None:
    """Show a run summary on the GitHub Actions run page."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as fh:
            fh.write(text + "\n")


def pr_body(plan: ChangePlan, test_output: str) -> str:
    files = "\n".join(f"- `{f.path}` ({f.action})" for f in plan.files)
    return (
        f"## {plan.title}\n\n{plan.rationale}\n\n### Files\n{files}\n\n"
        f"### Local test run\n```\n{test_output[-3000:].strip() or 'passed'}\n```\n\n"
        "---\n🤖 Opened by **CommitPilot**. It merges automatically when CI passes "
        "and closes itself if CI fails."
    )


def model_for_attempt(cfg: Config, attempt: int) -> str:
    """Cheap model first; the stronger escalation model only gets the final attempt."""
    if cfg.escalation_model and attempt == cfg.max_attempts and attempt > 1:
        return cfg.escalation_model
    return cfg.model


def ship_direct(cfg: Config, root: Path, plan: ChangePlan) -> int:
    sha = git_ops.commit(root, plan, cfg.author_name, cfg.author_email)
    git_ops.push(root, cfg.branch)
    log(f"pushed {sha} to {cfg.target_repo}@{cfg.branch}")
    write_summary(f"### CommitPilot pushed `{sha}` to `{cfg.target_repo}`\n**{plan.title}**")
    return 0


def ship_pull_request(cfg: Config, root: Path, plan: ChangePlan, test_output: str) -> int:
    gh = GitHub(cfg.github_token, cfg.target_repo)
    branch = git_ops.branch_name(plan)
    sha = git_ops.commit(root, plan, cfg.author_name, cfg.author_email, branch=branch)
    git_ops.push(root, branch)
    title = plan.commit_message.strip().splitlines()[0]
    pr = gh.open_pr(branch, cfg.branch, title, pr_body(plan, test_output), cfg.pr_labels)
    number, url = pr["number"], pr["html_url"]
    log(f"opened PR #{number}: {url}")

    # Preferred path: GitHub's native auto-merge (needs branch protection with
    # required checks + "Allow auto-merge" in repo settings).
    native = False
    try:
        gh.enable_auto_merge(pr["node_id"], cfg.merge_method)
        native = True
        log("native auto-merge enabled; GitHub will merge once required checks pass")
    except GitHubError as exc:
        log(f"native auto-merge unavailable ({exc}); CommitPilot will merge on green itself")

    state = gh.wait_for_checks(number, cfg.ci_timeout)
    log(f"CI state: {state or 'no checks configured'}")

    if state in {"FAILURE", "ERROR", "TIMEOUT"}:
        gh.close_pr(number, f"❌ CI finished with `{state}`, so CommitPilot closed this PR. "
                            "Tomorrow's run starts fresh from the base branch.")
        gh.delete_branch(branch)
        write_summary(f"### CommitPilot: PR [#{number}]({url}) closed, CI {state}\n**{plan.title}**")
        return 1

    merged = False
    if native:
        # Give GitHub a moment to act on the green checks.
        for _ in range(12):
            if gh.rest("GET", f"/pulls/{number}").get("merged"):
                merged = True
                break
            time.sleep(10)
    if not merged:
        gh.merge(number, cfg.merge_method, f"{title} (#{number})")
        merged = True
    gh.delete_branch(branch)
    log(f"merged PR #{number} ({sha})")
    write_summary(
        f"### CommitPilot merged PR [#{number}]({url}) into `{cfg.target_repo}`\n"
        f"**{plan.title}**\n\n{plan.rationale}\n\nCI: `{state or 'none configured'}`"
    )
    return 0


def main() -> int:
    cfg = Config.from_env()
    root = Path(cfg.target_dir)
    if not (root / ".git").exists():
        log(f"target checkout not found at {root}")
        return 2
    if cfg.merge_mode not in {"pr", "direct"}:
        log(f"MERGE_MODE must be 'pr' or 'direct', got {cfg.merge_mode!r}")
        return 2

    if cfg.engine not in {"api", "claude-code"}:
        log(f"ENGINE must be 'api' or 'claude-code', got {cfg.engine!r}")
        return 2
    client = anthropic.Anthropic() if cfg.engine == "api" else None
    feedback: str | None = None

    for attempt in range(1, cfg.max_attempts + 1):
        model = model_for_attempt(cfg, attempt)
        log(f"attempt {attempt}/{cfg.max_attempts}: planning with {model}")
        try:
            if cfg.engine == "claude-code":
                plan = claude_code_engine.request_change(
                    root, model, cfg.test_command, cfg.claude_code_max_files,
                    cfg.claude_code_max_turns, feedback)
            else:
                context = build_context(root, cfg.roadmap_file, cfg.max_context_chars)
                plan = request_plan(client, model, cfg.effort, cfg.target_repo, context, feedback)
        except (PlanningError, json.JSONDecodeError, KeyError, TypeError) as exc:
            applier.rollback(root)
            feedback = f"Planning failed: {exc}"
            log(feedback)
            continue

        log(f"plan: {plan.title} ({len(plan.files)} file(s))")
        try:
            if cfg.engine == "claude-code":
                applier.check_touched(plan, root, cfg.protected_paths, cfg.claude_code_max_files)
            else:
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
        if cfg.merge_mode == "direct":
            return ship_direct(cfg, root, plan)
        return ship_pull_request(cfg, root, plan, output)

    log("all attempts failed; nothing was committed")
    write_summary(f"### CommitPilot: no change today\nLast error:\n```\n{feedback}\n```")
    return 1


if __name__ == "__main__":
    sys.exit(main())
