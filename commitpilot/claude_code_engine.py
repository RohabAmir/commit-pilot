"""Claude Code engine: let the Claude Code CLI make the change directly.

Used when ENGINE=claude-code. Authentication comes from a Claude subscription
token (CLAUDE_CODE_OAUTH_TOKEN, created with `claude setup-token`), so runs
use the subscription instead of API billing.

Claude Code edits files itself and can run the project's checks. CommitPilot
then inspects the resulting working tree: protected paths and the file limit
are enforced from `git status`, and the test gate, PR and merge steps are
exactly the same as with the API engine.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from .applier import quiet_env
from .repo_context import HISTORY_FILE
from .planner import ChangePlan, FileChange, PlanningError

PROMPT = """You are CommitPilot, an autonomous engineer who grows this project one small, \
genuinely useful step per run.

1. Read CONTRIBUTING.md (rules and architecture), ROADMAP.md, and .commitpilot/HISTORY.md if it \
exists.
2. Implement the first unchecked "- [ ]" roadmap item. If it is too big for one small change, \
implement its first slice and split the rest into new unchecked sub-items right below it.
3. Add or update tests for the change. Then mark the item "- [x]" in ROADMAP.md.
4. Run `{test_command}` and fix any failures until it passes.
5. Never touch .git/, .github/workflows/ or .commitpilot/HISTORY.md (CommitPilot updates the \
history itself). Do not run git commit or git push; CommitPilot \
commits for you. Keep the change small: at most {max_files} files.

{feedback}When you are done, reply with ONLY a JSON object, no other text:
{{"title": "...", "rationale": "1-2 sentences", "commit_message": "feat: short subject\\n\\n1-3 line body"}}
commit_message must follow Conventional Commits (feat:, fix:, test:, perf:, refactor:, docs:)."""


def restore_history(root: Path) -> None:
    """Undo any edit the agent made to the history file: CommitPilot owns it, and a second
    entry would make the daily quota count one change twice."""
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", HISTORY_FILE], cwd=root,
                             capture_output=True).returncode == 0
    if tracked:
        subprocess.run(["git", "checkout", "--", HISTORY_FILE], cwd=root, check=True)
    else:
        (root / HISTORY_FILE).unlink(missing_ok=True)


def changed_files(root: Path) -> list[FileChange]:
    """Working-tree changes (including untracked files) as FileChange records."""
    out = subprocess.run(["git", "status", "--porcelain", "-z", "-uall"], cwd=root,
                         capture_output=True, text=True, check=True).stdout
    changes: list[FileChange] = []
    entries = out.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        status, path = entry[:2], entry[3:]
        if "R" in status or "C" in status:
            i += 1  # renames/copies carry the original path as the next entry
        if status == "??" or "A" in status:
            action = "create"
        elif "D" in status:
            action = "delete"
        else:
            action = "update"
        changes.append(FileChange(path=path, action=action, content=""))
    return changes


def parse_summary(text: str) -> dict:
    """Pull the final JSON object out of Claude Code's reply."""
    decoder = json.JSONDecoder()
    found = None
    for match in re.finditer(r"\{", text):
        try:
            data, _ = decoder.raw_decode(text, match.start())
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("title") and data.get("commit_message"):
            found = data  # keep the last valid summary
    if found:
        return found
    raise PlanningError("Claude Code did not return the JSON summary")


def request_change(root: Path, model: str, test_command: str, max_files: int,
                   max_turns: int, feedback: str | None = None,
                   timeout: int = 1800) -> ChangePlan:
    feedback_text = ""
    if feedback:
        feedback_text = ("Your previous attempt was rejected and rolled back. Fix the problem or "
                         f"choose a simpler slice.\nFeedback:\n{feedback[-6000:]}\n\n")
    prompt = PROMPT.format(test_command=test_command or "the project's tests",
                           max_files=max_files, feedback=feedback_text)
    allowed = ["Read", "Edit", "Write", "Glob", "Grep",
               "Bash(git status:*)", "Bash(git diff:*)", "Bash(ls:*)"]
    if test_command:
        allowed.append(f"Bash({test_command}:*)")

    env = quiet_env()
    # The CLI prefers an API key over the subscription token: drop it so the
    # subscription is always the one used.
    env.pop("ANTHROPIC_API_KEY", None)
    # Long tokens often get copied from a wrapped terminal with line breaks or spaces in them.
    token = env.get("CLAUDE_CODE_OAUTH_TOKEN")
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = "".join(token.split())
    # The time limit (timeout) bounds each attempt; max_turns is kept in the signature for
    # future CLI versions but not passed, because current releases don't list --max-turns.
    cmd = ["claude", "-p", prompt, "--model", model, "--output-format", "json",
           "--permission-mode", "acceptEdits", "--allowedTools", ",".join(allowed)]
    try:
        proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True,
                              timeout=timeout)
    except FileNotFoundError as exc:
        raise PlanningError("the `claude` CLI is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise PlanningError(f"Claude Code timed out after {timeout}s") from exc

    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise PlanningError(f"Claude Code failed: {(proc.stderr or proc.stdout)[-1500:]}") from exc
    if envelope.get("is_error"):
        raise PlanningError(f"Claude Code error: {str(envelope.get('result'))[-1500:]}")
    cost = envelope.get("total_cost_usd")
    print(f"[commitpilot] claude code: {envelope.get('num_turns')} turns"
          + (f", ~${cost:.4f} API-equivalent (covered by subscription)" if cost else ""),
          flush=True)

    summary = parse_summary(str(envelope.get("result", "")))
    restore_history(root)
    files = changed_files(root)
    if not files:
        raise PlanningError("Claude Code made no changes")
    return ChangePlan(title=summary["title"], rationale=summary.get("rationale", ""),
                      commit_message=summary["commit_message"], files=files)
