"""Minimal GitHub REST + GraphQL client (stdlib only, no extra dependency).

Used in PR mode: open a pull request, enable auto-merge, and, when the
target repo has no branch protection (so GitHub's auto-merge is
unavailable), wait for the PR's CI checks ourselves and merge on green.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

API = "https://api.github.com"


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, token: str, repo: str):
        if not token:
            raise GitHubError("TARGET_REPO_TOKEN is required in PR mode")
        self.token = token
        self.owner, self.name = repo.split("/", 1)

    # ------------------------------------------------------------------ transport
    def _request(self, method: str, url: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "commitpilot",
        })
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise GitHubError(f"{method} {url} -> {exc.code}: {exc.read().decode()[:500]}") from exc
        return json.loads(raw) if raw else {}

    def rest(self, method: str, path: str, body: dict | None = None) -> dict:
        return self._request(method, f"{API}/repos/{self.owner}/{self.name}{path}", body)

    def graphql(self, query: str, **variables) -> dict:
        result = self._request("POST", f"{API}/graphql", {"query": query, "variables": variables})
        if result.get("errors"):
            raise GitHubError("; ".join(e.get("message", "") for e in result["errors"]))
        return result["data"]

    # ------------------------------------------------------------------ PR flow
    def open_pr(self, head: str, base: str, title: str, body: str, labels: list[str]) -> dict:
        pr = self.rest("POST", "/pulls", {"title": title, "head": head, "base": base, "body": body})
        if labels:
            try:
                self.rest("POST", f"/issues/{pr['number']}/labels", {"labels": labels})
            except GitHubError:
                pass  # labels are cosmetic; never fail a run over them
        return pr

    def enable_auto_merge(self, pr_node_id: str, method: str) -> None:
        self.graphql(
            """mutation($id: ID!, $m: PullRequestMergeMethod!) {
                 enablePullRequestAutoMerge(input: {pullRequestId: $id, mergeMethod: $m}) {
                   clientMutationId } }""",
            id=pr_node_id, m=method.upper(),
        )

    def checks_state(self, number: int) -> str | None:
        """Combined CI state of the PR head: SUCCESS, FAILURE, ERROR, PENDING, EXPECTED or None."""
        data = self.graphql(
            """query($o: String!, $n: String!, $num: Int!) {
                 repository(owner: $o, name: $n) { pullRequest(number: $num) {
                   commits(last: 1) { nodes { commit { statusCheckRollup { state } } } } } } }""",
            o=self.owner, n=self.name, num=number,
        )
        nodes = data["repository"]["pullRequest"]["commits"]["nodes"]
        rollup = nodes[0]["commit"]["statusCheckRollup"] if nodes else None
        return rollup["state"] if rollup else None

    def wait_for_checks(self, number: int, timeout: int, interval: int = 20,
                        grace: int = 60) -> str | None:
        """Poll until CI finishes. Returns the final state, or None if the repo has no CI."""
        deadline = time.monotonic() + timeout
        started = time.monotonic()
        while time.monotonic() < deadline:
            state = self.checks_state(number)
            if state in {"SUCCESS", "FAILURE", "ERROR"}:
                return state
            if state is None and time.monotonic() - started > grace:
                return None  # no checks ever appeared: repo has no CI configured
            time.sleep(interval)
        return "TIMEOUT"

    def merge(self, number: int, method: str, title: str) -> None:
        self.rest("PUT", f"/pulls/{number}/merge",
                  {"merge_method": method.lower(), "commit_title": title})

    def delete_branch(self, branch: str) -> None:
        try:
            self.rest("DELETE", f"/git/refs/heads/{branch}")
        except GitHubError:
            pass

    def close_pr(self, number: int, comment: str) -> None:
        self.rest("POST", f"/issues/{number}/comments", {"body": comment})
        self.rest("PATCH", f"/pulls/{number}", {"state": "closed"})
