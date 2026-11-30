"""Asks Claude for one small, self-contained improvement as structured JSON.

This is a single-call *workflow*, not a free-roaming agent: our code owns
the loop (plan -> apply -> test -> retry/commit), and the model only
returns a validated JSON change set. That keeps the bot predictable,
cheap, and easy to reason about.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

import anthropic

SYSTEM_PROMPT = """You are CommitPilot, an autonomous engineer who grows a software project one \
small, genuinely useful step per day.

Each run, choose exactly ONE improvement that a thoughtful maintainer would be glad to merge. Good \
choices: a small new feature, a missing test, input validation or error handling, a CLI flag, a \
performance or scalability improvement, a refactor that removes real duplication, or documentation \
for something that is actually undocumented.

Rules:
- Prefer the first unchecked "- [ ]" item on the roadmap when there is one; otherwise pick what \
the project most needs. When you complete a roadmap item, include ROADMAP.md in your files with \
that item changed to "- [x]" (this counts toward the file limit). If an item is too big for one \
change, do its first slice and split the rest into new unchecked sub-items right below it.
- Never repeat or undo a previous CommitPilot change listed in the history.
- No cosmetic churn: no whitespace-only edits, renames for their own sake, or filler comments.
- Keep it small: at most 6 files, and the project must still build and pass its tests.
- Return the COMPLETE new content for every file you create or update (no diffs, no placeholders).
- Never touch .git/ or .github/workflows/.
- commit_message follows Conventional Commits (feat:, fix:, test:, perf:, refactor:, docs:) with a \
short imperative subject under 72 characters, then a blank line and a 1-3 line body."""

CHANGE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "rationale": {"type": "string"},
        "commit_message": {"type": "string"},
        "files": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "action": {"type": "string", "enum": ["create", "update", "delete"]},
                    "content": {"type": "string"},
                },
                "required": ["path", "action", "content"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "rationale", "commit_message", "files"],
    "additionalProperties": False,
}


@dataclass
class FileChange:
    path: str
    action: str
    content: str


@dataclass
class ChangePlan:
    title: str
    rationale: str
    commit_message: str
    files: list[FileChange]


class PlanningError(RuntimeError):
    pass


def request_plan(client: anthropic.Anthropic, model: str, effort: str, repo_name: str,
                 context: str, feedback: str | None = None) -> ChangePlan:
    user_text = f"Repository: {repo_name}\n\n{context}\n\nPropose today's single improvement."
    if feedback:
        user_text += (
            "\n\nYour previous attempt was rejected. Fix the problem or choose a different, "
            f"simpler improvement.\n\nFeedback:\n{feedback[-6000:]}"
        )

    # Streaming protects against HTTP timeouts on long outputs (full file contents).
    # Server-side fallbacks re-run the request on another model if the first one declines.
    with client.beta.messages.stream(
        model=model,
        max_tokens=64000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_text}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": CHANGE_SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    ) as stream:
        message = stream.get_final_message()

    if message.stop_reason == "refusal":
        raise PlanningError("model declined the request")
    if message.stop_reason == "max_tokens":
        raise PlanningError("response was cut off (max_tokens); ask for a smaller change")

    text = next((b.text for b in message.content if b.type == "text"), None)
    if text is None:
        raise PlanningError(f"no text block in response (stop_reason={message.stop_reason})")
    data = json.loads(text)
    return ChangePlan(
        title=data["title"],
        rationale=data["rationale"],
        commit_message=data["commit_message"],
        files=[FileChange(**f) for f in data["files"]],
    )
