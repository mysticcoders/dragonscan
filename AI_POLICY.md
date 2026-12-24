# AI policy

This covers how AI tools are used to build Dragonscan. It applies to maintainers and contributors.

## Which tools

Any AI coding tool is fine. So far, most of the code has been written with Claude Code and reviewed with OpenAI Codex.

## On what code

- AI tools may work on anything in this repository, because it's all public.
- Never give an AI tool secrets, tokens, or code from someone else's private repository to work on Dragonscan. When you
  report a problem, describe it or make a small example instead.

## With what review

- A person reviews every change before it merges, and is responsible for it, whoever or whatever wrote it.
- Take extra care with `repo.py`, `extras.py` and `risks.py`. They keep the promises in `AGENTS.md` about what Dragonscan
  reads, runs and sends.
- Agents don't merge, publish a release or change repository settings unless a maintainer asks for that specific action.

## What to say in a pull request

- Which AI tools you used, if any. Commits written with one say so, such as "Generated with Claude Code".
- How you checked that the change works. "The AI said so" isn't a check.
- Every fix needs a test that fails without it.
