# CommitPilot 🛫

An autonomous, AI-powered maintainer. Once a day, CommitPilot opens a repository you choose,
asks Claude for **one small, genuinely useful improvement** (a feature, a test, validation, a
performance fix), checks that the change passes the project's tests, and pushes it to `main`.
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
                                           └──────────────┘   commit as you, push to main
```

## Setup (about 10 minutes)

1. **Pick a target repo** with a `main` branch and ideally a test suite. Add a `ROADMAP.md` with
   a list of features you want. The bot works through it in order.
2. **Get an Anthropic API key** at <https://platform.claude.com/> (each run costs a few cents).
3. **Create a fine-grained GitHub token** (Settings → Developer settings → Fine-grained tokens):
   - Repository access: *only* the target repo
   - Permissions: **Contents: Read and write**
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
   | Variable | `CLAUDE_EFFORT` *(optional)* | `low` / `medium` / `high` (default `high`) |

5. Go to *Actions → CommitPilot daily run → Run workflow*. Tick **dry_run** for the first run to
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

## Design decisions (and the interview talking points)

- **Workflow, not an open-ended agent.** One structured LLM call per attempt. My code owns the
  control loop, so behaviour is predictable, cheap, and testable.
- **Structured outputs.** A JSON schema constrains the response, so there's no fragile regex
  parsing of model text.
- **Model output is untrusted input.** Paths are resolved and confined to the checkout. `.git/`
  and `.github/workflows/` are off-limits, so the bot can't rewrite its own pipeline. Each change is
  capped at 5 files.
- **Tests are the quality gate.** If `TEST_COMMAND` fails, the change is rolled back
  (`git reset --hard && git clean -fd`) and the error is sent back to the model for up to 3 attempts.
  If every attempt fails, nothing is pushed.
- **Memory without a database.** `.commitpilot/HISTORY.md` in the target repo is the bot's memory.
  It's versioned, human-readable, and keeps the model from repeating itself.
- **Least privilege.** A fine-grained token scoped to one repo with Contents permission only. The bot
  repo's own `GITHUB_TOKEN` is used only for a keep-alive commit.
- **Operational detail.** GitHub disables cron workflows after 60 days with no repo activity, so the
  workflow makes a keep-alive commit to its own repo every 45 days.
- **Transparency.** Each commit carries an `Automated-by: CommitPilot` trailer, and each run writes
  a summary to the Actions run page.
- **Resilience.** Streaming protects against HTTP timeouts on long outputs. Server-side model
  fallbacks handle declined requests. A `concurrency` group stops runs from overlapping.

## Ideas to extend

- Open a pull request instead of pushing to `main`, and auto-merge it once CI passes.
- Multiple target repos (a matrix job).
- Have the bot pick up GitHub issues labelled `commitpilot`.
- Track cost per run from `usage` and post a weekly digest.
