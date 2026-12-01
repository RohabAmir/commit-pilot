"""Runtime configuration, read from environment variables.

Every setting comes from the environment so the same code runs locally
and inside GitHub Actions (where values come from repo secrets/variables).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.environ.get(name, default)
    if required and not value:
        raise SystemExit(f"[commitpilot] missing required environment variable: {name}")
    return value or ""


@dataclass
class Config:
    target_repo: str                 # "owner/name" of the repo the bot improves
    target_dir: str                  # local checkout path of the target repo
    branch: str                      # branch to push to (usually main)
    author_name: str                 # commit author name  (must match your GitHub account)
    author_email: str                # commit author email (must be verified on your GitHub account)
    engine: str                      # "api" (Anthropic API key) or "claude-code" (subscription)
    model: str                       # Claude model id (API) or alias like "haiku" (Claude Code)
    effort: str                      # low | medium | high | xhigh | max
    escalation_model: str            # stronger model for the final attempt ("" = none)
    test_command: str                # shell command that must pass before committing ("" = skip)
    max_attempts: int                # retries when the test command fails
    max_context_chars: int           # cap on source text sent to the model
    roadmap_file: str                # optional file in target repo with feature ideas
    dry_run: bool                    # plan + apply + test, but never commit/push
    merge_mode: str                  # "pr" (branch + PR + auto-merge) or "direct" (push to branch)
    merge_method: str                # squash | merge | rebase
    ci_timeout: int                  # seconds to wait for the PR's CI checks
    pr_labels: list[str]             # labels added to each PR
    github_token: str                # token for the GitHub API (PR mode)
    claude_code_max_turns: int = 60  # tool-use turns allowed per Claude Code attempt
    claude_code_max_files: int = 10  # file limit for Claude Code changes (includes tests)
    protected_paths: list[str] = field(default_factory=lambda: [".git/", ".github/workflows/"])

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            target_repo=_env("TARGET_REPO", required=True),
            target_dir=_env("TARGET_DIR", "target"),
            branch=_env("TARGET_BRANCH", "main"),
            author_name=_env("GIT_AUTHOR_NAME", required=True),
            author_email=_env("GIT_AUTHOR_EMAIL", required=True),
            engine=_env("ENGINE", "api").lower(),
            model=_env("CLAUDE_MODEL", "claude-opus-5-5"),
            effort=_env("CLAUDE_EFFORT", "high"),
            escalation_model=_env("ESCALATION_MODEL", ""),
            test_command=_env("TEST_COMMAND", ""),
            max_attempts=int(_env("MAX_ATTEMPTS", "3")),
            max_context_chars=int(_env("MAX_CONTEXT_CHARS", "120000")),
            roadmap_file=_env("ROADMAP_FILE", "ROADMAP.md"),
            dry_run=_env("DRY_RUN", "false").lower() in {"1", "true", "yes"},
            merge_mode=_env("MERGE_MODE", "pr").lower(),
            merge_method=_env("MERGE_METHOD", "squash").lower(),
            ci_timeout=int(_env("CI_TIMEOUT", "1500")),
            pr_labels=[l.strip() for l in _env("PR_LABELS", "commitpilot,automated").split(",") if l.strip()],
            github_token=_env("TARGET_REPO_TOKEN", ""),
        )
