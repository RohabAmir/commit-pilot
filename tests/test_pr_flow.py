"""PR-mode flow against a fake GitHub API and a local bare remote."""
import subprocess
from pathlib import Path

import pytest

import commitpilot.__main__ as cp
from commitpilot import applier
from commitpilot.config import Config
from commitpilot.github_api import GitHubError
from commitpilot.planner import ChangePlan, FileChange


class FakeGitHub:
    def __init__(self, ci_state, native_auto_merge):
        self.ci_state, self.native = ci_state, native_auto_merge
        self.calls = []

    def open_pr(self, head, base, title, body, labels):
        self.calls.append(("open_pr", head, base, title))
        return {"number": 7, "html_url": "https://github.com/o/r/pull/7", "node_id": "N"}

    def enable_auto_merge(self, node_id, method):
        if not self.native:
            raise GitHubError("Pull request is in clean status")
        self.calls.append(("auto_merge", method))

    def wait_for_checks(self, number, timeout):
        return self.ci_state

    def rest(self, method, path, body=None):
        return {"merged": True}

    def merge(self, number, method, title):
        self.calls.append(("merge", method, title))

    def delete_branch(self, branch):
        self.calls.append(("delete_branch", branch))

    def close_pr(self, number, comment):
        self.calls.append(("close_pr", number))


@pytest.fixture
def setup(tmp_path, monkeypatch):
    repo, remote = tmp_path / "repo", tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "app.py").write_text("x = 1\n")
    for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
                 ["remote", "add", "origin", str(remote)], ["push", "-q", "origin", "main"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    monkeypatch.setenv("TARGET_REPO", "o/r")
    monkeypatch.setenv("TARGET_DIR", str(repo))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Owner")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "owner@example.com")
    monkeypatch.setenv("TARGET_REPO_TOKEN", "x")
    p = ChangePlan("Add y", "because", "feat: add y\n\nbody", [FileChange("y.py", "create", "y = 2")])
    applier.apply(p, repo, [".git/"])
    return Config.from_env(), repo, remote, p


def run(setup, monkeypatch, fake):
    cfg, repo, remote, p = setup
    monkeypatch.setattr(cp, "GitHub", lambda token, name: fake)
    return cp.ship_pull_request(cfg, Path(repo), p, "1 passed"), remote


def branches(remote):
    out = subprocess.run(["git", "branch", "--list", "commitpilot/*"], cwd=remote,
                         capture_output=True, text=True).stdout
    return out.split()


def test_native_auto_merge_green(setup, monkeypatch):
    fake = FakeGitHub("SUCCESS", native_auto_merge=True)
    code, remote = run(setup, monkeypatch, fake)
    kinds = [c[0] for c in fake.calls]
    assert code == 0 and "auto_merge" in kinds and "merge" not in kinds
    assert fake.calls[0][2] == "main" and fake.calls[0][3] == "feat: add y"
    assert branches(remote)  # the feature branch was pushed (fake API doesn't really delete it)


def test_fallback_merges_itself_when_no_branch_protection(setup, monkeypatch):
    fake = FakeGitHub(None, native_auto_merge=False)  # no CI configured at all
    code, _ = run(setup, monkeypatch, fake)
    assert code == 0 and ("merge", "squash", "feat: add y (#7)") in fake.calls


def test_red_ci_closes_pr(setup, monkeypatch):
    fake = FakeGitHub("FAILURE", native_auto_merge=False)
    code, _ = run(setup, monkeypatch, fake)
    kinds = [c[0] for c in fake.calls]
    assert code == 1 and "close_pr" in kinds and "merge" not in kinds
