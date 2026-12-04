# CommitPilot 🛫

An autonomous, AI-powered maintainer. Once a day, CommitPilot opens a repository you choose,
asks Claude for **one small, genuinely useful improvement** (a feature, a test, validation, a
performance fix), checks that the change passes the project's tests, then **opens a pull request,
waits for CI, and auto-merges it** (or closes it if CI fails).
It runs entirely on GitHub Actions and needs no server or human in the loop.

```
 GitHub Actions cron (daily)
        │
        ▼
 ┌──────────────┐   file tree, roadmap,    ┌──────────────┐
 │ repo_context │── history, source ──────▶│   planner    │── Claude (structured JSON output)
 └──────────────┘                          └──────┬───────┘
                                                  │ ChangePlan {title, commit_message, files[]}
                                                  ▼
                                           ┌──────────────┐  path confinement, protected paths,
                                           │   applier    │  ≤5 files, then TEST_COMMAND
                                           └──────┬───────┘
                               tests fail ◀───────┤ (rollback, retry with the error as feedback)
                                                  ▼ tests pass
                                           ┌──────────────┐
                                           │   git_ops    │── append .commitpilot/HISTORY.md,
                                           └──────┬───────┘   commit as you on commitpilot/<date>-<slug>
                                                  ▼
                                           ┌──────────────┐  open PR → enable auto-merge → wait for CI
                                           │  github_api  │  green: squash-merge, delete branch
                                           └──────────────┘  red:   comment, close PR, delete branch
```

## Setup (about 10 minutes)

1. **Pick a target repo** with a `main` branch and ideally a test suite. Add a `ROADMAP.md` with
   a list of features you want. The bot works through it in order.
2. **Choose how CommitPilot pays for Claude** (pick one):
   - **Claude subscription (Pro/Max), no API bill:** run `claude setup-token` on your computer, save
     the token as the secret `CLAUDE_CODE_OAUTH_TOKEN`, and set the variable `ENGINE=claude-code`
     with `CLAUDE_MODEL=haiku`. Runs count against your plan's usage limits.
   - **Anthropic API key (pay per use):** create a key at <https://platform.claude.com/> and save it
     as the secret `ANTHROPIC_API_KEY` (`ENGINE=api`, the default).
3. **Create a fine-grained GitHub token** (Settings → Developer settings → Fine-grained tokens):
   - Repository access: *only* the target repo
   - Permissions: **Contents: Read and write**, **Pull requests: Read and write**
   - (Use a token, not the built-in `GITHUB_TOKEN`: PRs opened with `GITHUB_TOKEN` don't trigger
     the target repo's CI, so auto-merge would wait forever.)
4. In the **CommitPilot repo**, go to *Settings → Secrets and variables → Actions*:

   | Kind | Name | Example |
   |---|---|---|
   | Secret | `ANTHROPIC_API_KEY` | `sk-ant-...` |
   | Secret | `TARGET_REPO_TOKEN` | fine-grained token from step 3 |
   | Variable | `TARGET_REPO` | `your-username/your-project` |
   | Variable | `GIT_AUTHOR_NAME` | your name |
   | Variable | `GIT_AUTHOR_EMAIL` | a **verified** email on your GitHub account |
   | Variable | `TEST_COMMAND` *(optional)* | `pytest -q` or `npm test` |
   | Variable | `SETUP_COMMAND` *(optional)* | `pip install -r requirements.txt` or `npm ci` |
   | Variable | `TARGET_BRANCH` *(optional)* | `main` |
   | Variable | `CLAUDE_MODEL` *(optional)* | `claude-opus-5-5` (default), `claude-sonnet-5-5`, or `claude-haiku-5-5` (cheapest) |
   | Variable | `ESCALATION_MODEL` *(optional)* | e.g. `claude-sonnet-5-5`: used only for the final attempt when cheaper attempts fail |
   | Variable | `RUNS_PER_DAY` *(optional)* | `1` (default), `2` or `3` PRs per day |
   | Variable | `CLAUDE_EFFORT` *(optional)* | `low` / `medium` / `high` (default `high`) |
   | Variable | `MERGE_MODE` *(optional)* | `pr` (default) or `direct` (push straight to the branch) |
   | Variable | `MERGE_METHOD` *(optional)* | `squash` (default), `merge`, `rebase` |

5. **In the target repo** (for native auto-merge):
   - *Settings → General → Pull Requests*: tick **Allow auto-merge** and **Automatically delete
     head branches**.
   - *Settings → Rules → Rulesets* (or *Branches*): protect `main` with **Require status checks to
     pass** and pick your CI job.
   - If you skip this step, the bot still works: it waits for CI itself and merges on green.
6. Go to *Actions → CommitPilot daily run → Run workflow*. Tick **dry_run** for the first run to
   preview the change without pushing, then run it for real.

> **Why the email matters:** GitHub counts a commit on your graph only when its author email is
> verified on your account and the commit lands on the default branch of a repo that isn't a fork.

## Run locally

```bash
pip install -r requirements.txt
git clone https://github.com/you/your-project target
export ANTHROPIC_API_KEY=... TARGET_REPO=you/your-project GIT_AUTHOR_NAME="You" \
       GIT_AUTHOR_EMAIL=you@example.com TEST_COMMAND="pytest -q" DRY_RUN=true
python -m commitpilot
python -m pytest -q        # the bot's own test suite (no API key needed)
```

## Design Decisions & Architectures 

- **Workflow, not an open-ended agent.** One structured LLM call per attempt. My code owns the
  control loop, so behaviour is predictable, cheap, and testable.
- **Structured outputs.** A JSON schema constrains the response, so there's no fragile regex
  parsing of model text.
- **Model output is untrusted input.** Paths are resolved and confined to the checkout. `.git/`
  and `.github/workflows/` are off-limits, so the bot can't rewrite its own pipeline. Each change is
  capped at 5 files.
- **Two quality gates.** Tests run inside the bot before anything is pushed, then the target repo's
  own CI runs on the PR. Native GitHub auto-merge (GraphQL `enablePullRequestAutoMerge`) is used
  when branch protection exists; otherwise the bot polls the PR's `statusCheckRollup` and merges on
  green. A red PR is closed with a comment, so stale PRs never pile up.
- **Tests are the quality gate.** If `TEST_COMMAND` fails, the change is rolled back
  (`git reset --hard && git clean -fd`) and the error is sent back to the model for up to 3 attempts.
  If every attempt fails, nothing is pushed.
- **Memory without a database.** `.commitpilot/HISTORY.md` in the target repo is the bot's memory.
  It's versioned, human-readable, and keeps the model from repeating itself.
- **Least privilege.** A fine-grained token scoped to one repo with Contents permission only. The bot
  repo's own `GITHUB_TOKEN` is used only for a keep-alive commit.
- **Reliable scheduling on a best-effort cron.** GitHub's scheduled runs are often hours late and
  are sometimes dropped. An external scheduler (cron-job.org) calls the `workflow_dispatch` API at
  an exact time, and five GitHub cron slots act as a backup. A quota check reads
  `.commitpilot/HISTORY.md` and stops a run in seconds, before installing anything, once that day's
  `RUNS_PER_DAY` changes have shipped. A day whose PR failed CI is retried at the next slot.
- **Operational detail.** GitHub disables cron workflows after 60 days with no repo activity, so the
  workflow makes a keep-alive commit to its own repo every 45 days.
- **Transparency.** Each commit carries an `Automated-by: CommitPilot` trailer, and each run writes
  a summary to the Actions run page.
- **Two engines behind one pipeline.** `ENGINE=api` makes one structured-output call through the
  Anthropic SDK. `ENGINE=claude-code` runs the Claude Code CLI headless on a subscription token, with
  an allow-list of tools; the bot then audits the working tree (`git status`) with the same path and
  size rules. Both share the same test gate, PR flow and history.
- **Cost-aware model routing.** A cheap model (Haiku) does the daily work. A stronger model is
  called only for the final retry after the cheap model's attempts fail tests, so the expensive
  model is paid for only on hard days. Every run logs its token usage and estimated cost.
- **Resilience.** Streaming protects against HTTP timeouts on long outputs. Server-side model
  fallbacks handle declined requests. A `concurrency` group stops runs from overlapping.

## Ideas to extend

- Multiple target repos (a matrix job).
- Have the bot pick up GitHub issues labelled `commitpilot`.
- Feed CI failure logs back to the model and push a fix to the same PR.
- Track cost per run from `usage` and post a weekly digest.
