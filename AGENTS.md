# Dragonscan

Scores a git repository's readiness for AI coding agents, from 0 to 100. Python 3.11+, standard library only.

## Commands

- All tests: `python3 -m pytest -q`
- One test: `python3 -m pytest -q -k test_stale_references`
- Lint: `ruff check .`
- Type check: `mypy`
- Install dev tools: `uv venv && uv pip install -e ".[dev]"`
- Scan this repo: `python3 -m dragonscan . --yes`

Before you finish a change, run the tests, lint and type check, then scan this repo.

## Rules that must not break

People run this on private code, so these are promises to them:

- Never run anything from the scanned repo, with one exception: its test command, after the user sees that exact
  command and says yes, or passes `--run-tests`. Otherwise parse files as text.
- Never make a network call or send telemetry, with one exception: read-only `gh api` requests, after a yes or `--github`.
- `--yes` and `--allow` must never turn on either exception. Both live in `dragonscan/extras.py` and nowhere else.
- Gitleaks, OSV-Scanner and zizmor run only after their own yes or flag, only if installed, and only through `run_tool` in
  `dragonscan/risks.py`. Never show, save or log a secret, or a tool's error text. Never send package names.
- Never keep or show the output of the user's tests. Report the exit code and time only.
- Risks never change the score. Knowledge risk counts people and never names them.
- Call git only through `Repo._git` or with the `GIT` prefix in `dragonscan/repo.py`. It turns off
  config settings that a hostile repo could use to launch programs.
- Read files only through `Repo.text`, which refuses symlinks and anything outside the repo or the allowed scopes. `Repo.peek`
  skips the scope check, and only the separately approved secret scan may use it.
- Ask before reading. Every file a scan opens must be in `Repo.plan` under a scope the user allowed. If a
  check needs a new kind of file, add it to the plan and describe it in `SCOPES`.
- A check whose scope was refused is `None`, never a failure. List what it needs in `NEEDS`.
- Escape everything from the scanned repo in HTML output with `e()`, and in terminal output with `clean()`.
- The agent skill in `plugins/` must ask the user what Dragonscan may read, say that the AI's provider will see the report,
  and never pre-approve its own commands. Keep it in step with the flags. Give it a new version when it changes.
- Never bundle, download or install a third-party tool. List any tool it can run, with its license, in `TOOLS` in
  `dragonscan/ui.py` and in the README table, and name both in its permission panel.
- Add no runtime dependencies. Development tools go in the `dev` extra.

## What reports show

Reports show scores, evidence and up to three suggestions, then how to reach Mystic Coders for help. Every scored check
has a one-line suggestion in `dragonscan/advice.py`. Write it for someone who isn't an engineer, and say why it matters.
Never shade a score or evidence to create more gaps. Checks that fail for one shared reason get the same `root`, so they
count as one gap.

## Changing the rubric

Each area's checks live in a file named after it: `verify.py`, `quality.py`, `guardrails.py`, `context.py` and `governance.py` in
`dragonscan/`. `checks.py` runs them. Each check yields a `Check` with a weight, a ratio from 0 to 1, and the evidence.

- Use `None` as the ratio when a check doesn't apply. Don't score it 0.
- A file that couldn't be read isn't an empty file. If it could change the answer, leave the check unscored.
- Evidence says what was found, not what it implies: "CI invokes a test command", not "tests pass".
- Prefer a missed finding to a false one. One wrong finding costs the reader's trust in the rest.
- Every new check, and every fix to a wrong score, needs a test that fails without it.
- Try rubric changes on at least two real repos and compare the findings with the actual files.
  Passing tests don't show that a score is right.
- Never adjust a weight or threshold just to improve one repo's score, including this one's.
- Weights are provisional. Don't describe the score as validated in docs or output.

## Working agreement

- Work on a branch and open a pull request. A human must review every change before it merges.
- Read `docs/decisions.md` before undoing a choice that looks odd. Record new ones there, with the reason.
- Say in the pull request how the change was verified and what AI tools were used.
