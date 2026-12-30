# Dragonscan

Is your codebase ready for AI agents? Dragonscan scores a git repository from 0 to 100 and shows
what it found in five areas.

It reads tracked files and git history on your machine. It contacts GitHub or runs your tests only if you say
yes to that separately. It needs nothing beyond Python 3.11+ and git.

## Install

To try it once, with [uv](https://docs.astral.sh/uv/):

    uvx dragonscan

To install it with [Homebrew](https://brew.sh):

    brew install mysticcoders/tap/dragonscan

Or with uv:

    uv tool install dragonscan

To install it and be offered the optional tools it can use, on macOS or Linux:

    curl -fsSL https://dragonscan.ai/install.sh | sh

If your shell can't find `dragonscan`, run `uv tool update-shell` and open a new terminal. `uv tool upgrade dragonscan`
updates it, and `uv tool uninstall dragonscan` removes it. If you used Homebrew, those are `brew upgrade dragonscan` and
`brew uninstall dragonscan`. From a checkout, `python3 -m dragonscan` runs it without installing.

## Use

    dragonscan /path/to/repo
    dragonscan /path/to/repo --html report.html
    dragonscan /path/to/repo --yes --json
    dragonscan /path/to/repo --yes --min 60     # exit 1 below 60, for CI

`--no-animation` skips the dragon animation. `--plain` also turns off color, as does setting `NO_COLOR`.

## Use it inside your AI agent

Your agent can run Dragonscan, double-check what it says is missing, explain the results and offer to help fix them.

| Agent | Install | Run |
|---|---|---|
| Claude Code | `/plugin install dragonscan --marketplace mysticcoders/dragonscan` | `/dragonscan:dragonscan` |
| Codex | `codex plugin marketplace add mysticcoders/dragonscan`, then `codex plugin add dragonscan@mystic-coders` | `$dragonscan` |
| Antigravity | `agy plugin install https://github.com/mysticcoders/dragonscan` | `/dragonscan` |

They all use the same
[skill file](https://github.com/mysticcoders/dragonscan/blob/main/plugins/dragonscan/skills/dragonscan/SKILL.md). It's
tested in the command-line versions of all three. For the shorter `/dragonscan` in Claude Code, copy the file to
`~/.claude/skills/dragonscan/SKILL.md` instead of installing the plugin.

The agent asks you what it may include, and still needs your approval to run the command, unless you've already allowed
it. Dragonscan itself sends nothing by default, but the agent reads the report and opens a few files, of the kinds you allow, to
double-check it. So scores, file names and parts of those files go to the company that runs your AI.

## It asks first

Dragonscan asks before it lists your files, then asks about each kind of content separately. It shows how
many files each one covers, and F lists them. Press one key to answer; there's no need for Enter, and nothing is
allowed until you press Y or A.

| Scope | What it reads |
|---|---|
| `source` | Contents of tracked source and test files |
| `docs` | README, CONTRIBUTING, agent instructions, policies, decision logs and PR templates |
| `config` | CI workflows, the repo's own GitHub actions, Makefiles, justfiles, Taskfiles, mise tasks, package manifests and shared AI agent settings |
| `history` | The last 500 commits: messages, with any names and emails in them, author names, and which files changed |

Checks that need something you refused are left out of the score. Files over 1 MB and symlinks are never
read. To answer ahead of time, use `--yes` for everything or `--allow docs,config` for part of it. With no
terminal to ask on and neither flag, it stops without reading anything.

## Optional extras

Dragonscan asks about these separately, and `--yes` never includes them.

- **GitHub** (`--github`): uses your [`gh`](https://cli.github.com) sign-in to look up branch protection, required
  reviews and checks, and recent CI runs. It sends the repo and branch name and only reads.
- **Secrets** (`--secrets`): uses [Gitleaks](https://github.com/gitleaks/gitleaks), if it's installed, to look for
  committed passwords and keys in every tracked file and the whole history. Reports name the file and the kind of
  secret, never the secret.
- **Dependencies** (`--dependencies`): uses [OSV-Scanner](https://github.com/google/osv-scanner), if it's installed,
  to find packages with published vulnerabilities. It downloads OSV's public data, which can be hundreds of MB, and
  compares it on your machine. No code or package names are sent.
- **Workflows** (`--workflows`): uses [zizmor](https://github.com/zizmorcore/zizmor), if it's installed, to find
  security problems in GitHub workflows. It runs offline and sends nothing.
- **Tests** (`--run-tests`): runs your test command once, for up to 10 minutes, to see whether it passes and how
  long it takes. Its output is thrown away. This runs the repo's own code with your permissions, so use it only on repos you trust. Choose the
  command with `--test-command "make test"`.

## Other risks

Reports list these separately, and they never change the score:

- **Knowledge**: files that change often but that only one person has changed lately. It comes from git history.
- **Agent settings**: shared tool servers without a fixed version, secrets written into agent settings, and permissions
  that let agents run anything. Secrets are never shown.
- **Secrets**, **Dependencies** and **Workflows**, if you allowed them. If one didn't run, the report says why, so a missing tool
  never looks like a clean result.

## Where to start

Each report ends with up to three suggestions, for the problems that cost the most points.

Want professionals to take a look? Mystic Coders can help you decide what matters and fix it: https://dragonscan.ai. Dragonscan never sends us your report, so bring it with you.

## Third-party tools

Dragonscan contains no third-party code and has no Python dependencies. It never downloads or installs a tool. It can
run these open source programs, using the copy already on your machine:

| Tool | License | When it runs | What leaves your machine |
|---|---|---|---|
| [git](https://git-scm.com) | GPL-2.0 | Always | Nothing |
| [gh](https://github.com/cli/cli) | MIT | Only if you allow GitHub | The repo and branch name, to GitHub |
| [Gitleaks](https://github.com/gitleaks/gitleaks) | MIT | Only if you allow the secret scan | Nothing |
| [OSV-Scanner](https://github.com/google/osv-scanner) | Apache-2.0 | Only if you allow the dependency check | A request for public data, which shows your package ecosystems |
| [zizmor](https://github.com/zizmorcore/zizmor) | MIT | Only if you allow the workflow check | Nothing |

If you allow it to run your tests, it also runs your own test command.

## What it scores

The overall score is the weighted average of these areas. GitHub and test results count toward the first and third, so
compare scores only between scans that used the same extras.

| Area | Weight |
|---|---|
| Can an agent verify its work? | 30 |
| Code quality | 25 |
| Delivery guardrails (GitHub, GitLab and others) | 20 |
| Agent context | 15 |
| AI governance | 10 |

Checks that don't apply are left out of the score. A repo with source but no automated tests can't
score above 49.

## Limits

- Weights and thresholds are provisional judgment. They haven't been validated against how well agents
  perform on the scored repos.
- Checks are heuristics on text. "CI runs tests" means a test command was found, not that it passes.
- Hotspots use the last 500 commits, so a shallow clone skips or weakens that check.
- Flakiness and AI spend aren't visible to a scan, and branch protection and test speed need the optional extras.
  The report lists whatever it couldn't see as questions.
- This is not a security assessment.

## Development

    uv venv && uv pip install -e ".[dev]"
    uv run pytest -q
    uv run ruff check .
    uv run mypy

Each scoring area has its own file in `dragonscan/`: `verify.py`, `quality.py`, `guardrails.py`, `context.py` and
`governance.py`. `checks.py` runs them and works out the score.

### Releasing

1. Change the version in `pyproject.toml` in a pull request, and merge it.
2. Publish a GitHub release tagged with that version, such as `v0.1.2`.

The [Homebrew tap](https://github.com/mysticcoders/homebrew-tap) picks up the new version from PyPI within about six hours. To
update it right away, run `gh workflow run update-dragonscan.yml -R mysticcoders/homebrew-tap`.

The release workflow runs the tests, builds the package and publishes it to PyPI. It stops if the tag doesn't match the
version or isn't on `main`.

## License

[Apache-2.0](https://github.com/mysticcoders/dragonscan/blob/main/LICENSE). Copyright 2026 Mystic Coders.
