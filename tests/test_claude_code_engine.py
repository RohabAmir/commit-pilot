"""Claude Code engine, driven by a fake `claude` executable on PATH."""
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from commitpilot import applier
from commitpilot.claude_code_engine import changed_files, parse_summary, request_change
from commitpilot.planner import ChangePlan, FileChange, PlanningError

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
Path("args.log").write_text(json.dumps({"argv": sys.argv[1:],
                                        "api_key": os.environ.get("ANTHROPIC_API_KEY"),
                                        "token": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")}))
Path("feature.py").write_text("X = 1\n")
Path("app.py").write_text("changed\n")
Path(".commitpilot").mkdir(exist_ok=True)
with open(".commitpilot/HISTORY.md", "a") as fh:
    fh.write("- agent-written duplicate entry\n")
result = 'Done!\n{"title": "Add X", "rationale": "Needed.", "commit_message": "feat: add X"}'
print(json.dumps({"type": "result", "is_error": False, "num_turns": 4,
                  "total_cost_usd": 0.0123, "result": result}))
'''


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    (tmp_path / "app.py").write_text("x\n")
    (tmp_path / "old.py").write_text("y\n")
    for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    return tmp_path


@pytest.fixture
def fake_claude(tmp_path_factory, monkeypatch):
    bindir = tmp_path_factory.mktemp("bin")
    exe = bindir / "claude"
    exe.write_text(FAKE_CLAUDE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "should-be-removed")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-abc\ndef \n")


def test_changed_files(repo):
    (repo / "new dir").mkdir()
    (repo / "new dir" / "n.py").write_text("n")
    (repo / "app.py").write_text("changed")
    (repo / "old.py").unlink()
    got = {(f.path, f.action) for f in changed_files(repo)}
    assert got == {("new dir/n.py", "create"), ("app.py", "update"), ("old.py", "delete")}


def test_parse_summary_takes_last_json():
    text = 'I changed {"a": 1}\n```json\n{"title": "T", "commit_message": "feat: t"}\n```'
    assert parse_summary(text)["title"] == "T"
    with pytest.raises(PlanningError):
        parse_summary("no json here")


def test_request_change_with_fake_cli(repo, fake_claude):
    plan = request_change(repo, "haiku", "make check", 10, 30)
    assert plan.title == "Add X" and plan.commit_message == "feat: add X"
    paths = {f.path for f in plan.files}
    assert {"feature.py", "app.py"} <= paths
    log = json.loads((repo / "args.log").read_text())
    assert log["api_key"] is None  # subscription token is always the one used
    assert log["token"] == "sk-ant-oat01-abcdef"  # wrapped-copy line breaks removed
    argv = log["argv"]
    assert argv[argv.index("--model") + 1] == "haiku"
    assert "Bash(make check:*)" in argv[argv.index("--allowedTools") + 1]


def test_protected_paths_detected_after_the_fact(repo):
    plan = ChangePlan("t", "r", "feat: t", [FileChange(".github/workflows/x.yml", "create", "")])
    with pytest.raises(applier.UnsafeChange):
        applier.check_touched(plan, repo, [".git/", ".github/workflows/"], 10)


def test_missing_cli(repo, monkeypatch):
    monkeypatch.setenv("PATH", str(Path(repo) / "nothing"))
    with pytest.raises(PlanningError):
        request_change(repo, "haiku", "", 10, 30)


def test_agent_edits_to_history_are_discarded(repo, fake_claude):
    hist = repo / ".commitpilot" / "HISTORY.md"
    hist.parent.mkdir()
    hist.write_text("# CommitPilot history\n\n- 2026-01-01: **Old**\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "h"],
                   cwd=repo, check=True)
    plan = request_change(repo, "haiku", "true", 10, 60, "")
    assert "duplicate" not in hist.read_text()
    assert ".commitpilot/HISTORY.md" not in {f.path for f in plan.files}
