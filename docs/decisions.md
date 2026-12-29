# Decisions

Choices that aren't obvious from the code, and why they were made. Read this before undoing one. To change a decision, edit
its entry in the same pull request as the change. Rules that must never break are in [AGENTS.md](../AGENTS.md).

## Stay in Python for now

*December 2026.* The scoring rules still change often, and scans of repos with around 100,000 lines take under a second,
so a rewrite would cost a lot and gain little speed. Homebrew, uv and the install script already set up Python for people.

Look at Rust again if the rules settle down, or if people ask for a download that doesn't need Python.

## Risks don't change the score

*December 2026.* Secrets, vulnerable packages and workflow problems are found by optional tools that not everyone has or allows.
If they changed the score, it would depend on what's installed, and a repo could score better by not checking.

## A file that can't be read leaves the check unscored

*December 2026.* Files over 1 MB aren't read. Treating one as empty could give a wrong answer, so a check it could change goes
unscored and the report names the file.

## Only `testdata` folders are skipped as test data

*December 2026.* Go's own tools ignore `testdata` too. Names such as `fixtures` and `corpus` look similar, but in real repos
(FerretDB and XState) they hold code that people maintain, so skipping them would be wrong.

## Blood commands count only in Blood projects

*December 2026.* "Blood test" is also a medical phrase. `blood test` and similar commands count only when the repo has `.blood`
files, so a health app doesn't get credit for tests it doesn't have.

## Each scoring area has its own file, and `repo.py` stays whole

*December 2026.* Splitting the areas keeps files small and changes easy to review. `repo.py` is longer than most, but it controls
what Dragonscan may read, and that's easier to review in one place.
