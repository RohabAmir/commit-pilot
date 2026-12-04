"""Daily quota check: has CommitPilot already shipped today's changes?

GitHub Actions cron is best-effort: scheduled runs are often delayed by
hours and are sometimes dropped. So the workflow fires several times a day,
and each run first checks the target repo's .commitpilot/HISTORY.md. If
today's quota (RUNS_PER_DAY) is already met, the run stops in seconds,
before installing anything.

Writes `run=true|false` to $GITHUB_OUTPUT. A run proceeds regardless of the
quota only when FORCE=true (the "force" or "dry_run" box on a manual run).
Runs started through the API by an external scheduler respect the quota.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from .repo_context import HISTORY_FILE


def shipped_today(root: Path, today: str) -> int:
    history = root / HISTORY_FILE
    if not history.is_file():
        return 0
    return sum(1 for line in history.read_text().splitlines() if line.startswith(f"- {today}:"))


def main() -> int:
    root = Path(os.environ.get("TARGET_DIR", "target"))
    try:
        quota = max(1, int(os.environ.get("RUNS_PER_DAY") or "1"))
    except ValueError:
        quota = 1
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    done = shipped_today(root, today)
    force = os.environ.get("FORCE", "false").lower() == "true"
    run = force or done < quota
    print(f"[commitpilot] {today} (UTC): {done}/{quota} change(s) shipped; "
          + ("forced, proceeding" if force else "proceeding" if run else "quota met, skipping"))
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as fh:
            fh.write(f"run={'true' if run else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
