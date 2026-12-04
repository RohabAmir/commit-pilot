"""Offline tests: everything except the live Claude call."""
import subprocess
from pathlib import Path

import pytest

from commitpilot import applier, git_ops
from commitpilot.planner import ChangePlan, FileChange
from commitpilot.repo_context import build_context

PROTECTED = [".git/", ".github/workflows/"]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (tmp_path / "ROADMAP.md").write_text("- add subtract()\n")
    for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    return tmp_path


def plan(*files: FileChange) -> ChangePlan:
    return ChangePlan("t", "r", "feat: t", list(files))


@pytest.mark.parametrize("bad", ["../evil.py", "/etc/passwd", ".git/config",
                                 ".github/workflows/x.yml", "a/../../evil"])
def test_rejects_unsafe_paths(repo, bad):
    with pytest.raises(applier.UnsafeChange):
        applier.validate(plan(FileChange(bad, "create", "x")), repo, PROTECTED)


def test_rejects_update_of_missing_file(repo):
    with pytest.raises(applier.UnsafeChange):
        applier.validate(plan(FileChange("nope.py", "update", "x")), repo, PROTECTED)


def test_apply_then_rollback(repo):
    applier.apply(plan(FileChange("pkg/new.py", "create", "X = 1"),
                       FileChange("app.py", "update", "changed")), repo, PROTECTED)
    assert (repo / "pkg/new.py").read_text() == "X = 1\n"
    applier.rollback(repo)
    assert not (repo / "pkg").exists()
    assert "return a + b" in (repo / "app.py").read_text()


def test_run_tests(repo):
    assert applier.run_tests(repo, "true")[0]
    assert not applier.run_tests(repo, "false")[0]
    assert applier.run_tests(repo, "")[0]


def test_context_includes_roadmap_and_history(repo):
    git_ops.record_history(repo, plan(FileChange("app.py", "update", "")))
    ctx = build_context(repo, "ROADMAP.md", 100_000)
    assert "add subtract()" in ctx and "def add" in ctx and "Previous CommitPilot" in ctx


def make_remote(repo, tmp_path_factory):
    remote = tmp_path_factory.mktemp("remote")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "remote", "add", "origin", str(remote)], cwd=repo, check=True)
    return remote


def remote_log(remote, ref):
    return subprocess.run(["git", "log", "-1", "--format=%an <%ae>%n%B", ref], cwd=remote,
                          capture_output=True, text=True, check=True).stdout


def test_direct_commit_and_push(repo, tmp_path_factory):
    remote = make_remote(repo, tmp_path_factory)
    p = plan(FileChange("app.py", "update", "def add(a, b):\n    return b + a"))
    applier.apply(p, repo, PROTECTED)
    sha = git_ops.commit(repo, p, "Bot Owner", "owner@example.com")
    git_ops.push(repo, "main")
    log = remote_log(remote, "main")
    assert sha and "Bot Owner <owner@example.com>" in log and "Automated-by: CommitPilot" in log


def test_branch_name_is_safe():
    name = git_ops.branch_name(ChangePlan("Add /health endpoint & tests!!", "r", "feat: x", []))
    assert name.startswith("commitpilot/") and name.endswith("add-health-endpoint-tests")


def test_cost_estimate():
    from commitpilot.planner import estimate_cost
    assert estimate_cost("claude-haiku-5-5", 1_000_000, 0) == 0.10
    assert estimate_cost("unknown-model", 1, 1) is None


def test_escalation_only_on_final_attempt(monkeypatch):
    from commitpilot.__main__ import model_for_attempt
    from commitpilot.config import Config
    for k, v in {"TARGET_REPO": "o/r", "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@b",
                 "CLAUDE_MODEL": "claude-haiku-5-5", "MAX_ATTEMPTS": "3"}.items():
        monkeypatch.setenv(k, v)
    cfg = Config.from_env()
    assert [model_for_attempt(cfg, a) for a in (1, 2, 3)] == ["claude-haiku-5-5"] * 3
    monkeypatch.setenv("ESCALATION_MODEL", "claude-sonnet-5-5")
    cfg = Config.from_env()
    assert [model_for_attempt(cfg, a) for a in (1, 2, 3)] == [
        "claude-haiku-5-5", "claude-haiku-5-5", "claude-sonnet-5-5"]


def test_quota_counts_todays_history(repo, monkeypatch, tmp_path):
    from commitpilot import quota
    out = tmp_path / "out.txt"
    monkeypatch.setenv("TARGET_DIR", str(repo))
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("RUNS_PER_DAY", "1")
    quota.main()
    assert out.read_text().strip() == "run=true"  # nothing shipped yet
    git_ops.record_history(repo, plan(FileChange("app.py", "update", "")))
    out.write_text("")
    quota.main()
    assert out.read_text().strip() == "run=false"  # quota met for today
    monkeypatch.setenv("RUNS_PER_DAY", "2")
    out.write_text("")
    quota.main()
    assert out.read_text().strip() == "run=true"
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("RUNS_PER_DAY", "1")
    out.write_text("")
    quota.main()
    assert out.read_text().strip() == "run=false"  # API-triggered runs respect the quota
    monkeypatch.setenv("FORCE", "true")
    out.write_text("")
    quota.main()
    assert out.read_text().strip() == "run=true"  # forced runs always proceed
