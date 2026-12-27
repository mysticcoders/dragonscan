"""Asking permission, and showing the scan as it happens. Everything here is drawn on stderr."""
import os
import shutil
import textwrap
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Self, TextIO

from .dragon import INK, RESET, RGB, color, draw, pick
from .keys import END, read_key
from .repo import SCOPES, Repo
from .report import CONTACT, INSTALL, NOTE, OVERALL, RISKS, SITE, START, Report, clean, gaps, install_hint, mark, receipt

ORANGE, YELLOW, DIM, GREEN, RED = (240, 130, 20), (255, 214, 64), (140, 140, 140), (90, 190, 130), (235, 110, 95)
Fact = tuple[str, str] | tuple[str, str, RGB]  # a label, its text, and sometimes a color
FRAME = 1 / 15
SHOWTIME = 1.8  # small repos scan in a blink, so the animation gets at least this long
# Programs Dragonscan can start but never bundles or installs. Keep README's table in step.
TOOLS = {"git": ("the Git project", "GPL-2.0"), "gh": ("GitHub", "MIT"), "gitleaks": ("the Gitleaks project", "MIT"),
         "osv-scanner": ("Google", "Apache-2.0"), "zizmor": ("the zizmor project", "MIT")}
PROMISE = "Reading only, on this machine. I'll ask separately before contacting GitHub or running your tests."


class Style:
    """Color for one output stream, honoring NO_COLOR and dumb terminals."""
    def __init__(self, stream: TextIO, plain: bool = False) -> None:
        self.on = not plain and stream.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
        self.truecolor = os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit")

    def __call__(self, text: object, rgb: RGB | None = None, bold: bool = False) -> str:
        if not self.on:
            return str(text)
        return ("\x1b[1m" if bold else "") + (color(rgb, self.truecolor) if rgb else "") + str(text) + RESET


class Declined(Exception):
    pass


KEYS = {"y": ("Allow", GREEN), "n": ("Skip", RED), "f": ("Show files", ORANGE), "a": ("Allow the rest", YELLOW), "q": ("Quit", DIM)}


def can_draw(out: TextIO) -> bool:
    """Whether the stream can show box-drawing characters. In-memory streams can."""
    try:
        "╭─●".encode(getattr(out, "encoding", None) or "utf-8")
    except (LookupError, UnicodeEncodeError):
        return False
    return True


def card(out: TextIO, style: Style, title: str, tag: str, facts: Sequence[Fact], tone: RGB = ORANGE, step: tuple[int, int] | None = None) -> None:
    """A bordered panel: a title, a short tag on the right, then labeled facts. `step` is (number, total)."""
    width = max(36, min(88, shutil.get_terminal_size().columns - 1))
    room = width - 4
    corner, side, line, full, empty = ("╭╮╰╯", "│", "─", "●", "○") if can_draw(out) else ("++++", "|", "-", "*", "o")

    def row(*parts: tuple[str, RGB | None, bool]) -> str:
        """Parts are (text, color, bold). The text is measured before color is added."""
        pad = room - sum(len(text) for text, _, _ in parts)
        return f"{style(side, tone)} {''.join(style(*x) if x[1] or x[2] else x[0] for x in parts)}{' ' * max(0, pad)} {style(side, tone)}\n"

    dots = f" {full * step[0]}{empty * (step[1] - step[0])} " if step else ""
    out.write("\n" + style(corner[0] + line * (width - 3 - len(dots)) + dots + line + corner[1], tone) + "\n")
    tag = clean(tag)
    if len(title) + len(tag) + 2 <= room:
        out.write(row((title, YELLOW, True), (" " * (room - len(title) - len(tag)), None, False), (tag, ORANGE, True)))
    else:
        for text in (title, *textwrap.wrap(tag, room)):
            out.write(row((text[:room], YELLOW if text is title else ORANGE, True)))
    out.write(row())
    column = max(8, *(len(label) + 2 for label, *_ in facts))
    for label, text, *tint in facts:
        for n, part in enumerate(textwrap.wrap(clean(text), max(12, room - column)) or [""]):
            out.write(row((f"{label if not n else '':{column}}", DIM, False), (part, tint[0] if tint else None, False)))
    out.write(style(corner[2] + line * (width - 2) + corner[3], tone) + "\n")


def key_cap(style: Style, key: str, label: str, tone: RGB) -> str:
    """A key drawn like a keyboard cap, or as [Y] without color."""
    if not style.on:
        return f"[{key.upper()}] {label}"
    return f"\x1b[1m{color(INK, style.truecolor)}{color(tone, style.truecolor, 48)} {key.upper()} {RESET} {label}"


def ask(answers: str, stdin: TextIO, out: TextIO, style: Style, labels: dict[str, tuple[str, RGB]] | None = None) -> str:
    """Wait for one of the keys in `answers`, without Enter, and return it.

    Other keys do nothing. That includes Enter, because someone who types "y" and Enter would otherwise answer
    the next question too. Esc and the end of input stop the scan.
    """
    names = {k: (labels or {}).get(k, KEYS[k]) for k in answers}
    plain = "  " + "   ".join(f" {k.upper()}  {names[k][0]}" for k in answers)
    out.write("  " + "   ".join(key_cap(style, k, *names[k]) for k in answers))
    out.flush()
    while (key := read_key(stdin)) not in names:
        if key in END:
            out.write("\n")
            raise Declined
    result = {"y": "Allowed", "a": "Allowed, and the rest", "n": "Skipped", "f": "Files", "q": "Quit"}[key]
    fits = style.on and len(plain) < shutil.get_terminal_size().columns
    mark_ = {"y": "+", "a": "+", "n": "-"}.get(key, ">")
    out.write(("\r\x1b[K" if fits else "\n") + "  " + style(f"{mark_} {result}", names[key][1], True) + "\n")
    out.flush()
    return key


def banner(out: TextIO, style: Style) -> None:
    size = shutil.get_terminal_size()
    art = pick(size.columns, max(0, size.lines - 10)) if style.on else None
    if art:
        out.write("\n" + "\n".join(draw(art, truecolor=style.truecolor)) + "\n")
    out.write("\n" + style("DRAGONSCAN", ORANGE, True) + "  Is your codebase ready for AI agents?\n")
    out.write(style(PROMISE, DIM) + "\n")


def ask_to_list(path: Path, stdin: TextIO, out: TextIO, style: Style) -> None:
    """The first question, asked before anything at all is read."""
    card(out, style, "May I list the files in this repo?", "",
         [("Where", str(path)), ("Does", "Runs git to get the names of tracked files. It doesn't open them."),
          ("Next", "You'll see what I'd like to read, and can allow or skip each part.")])
    if ask("yn", stdin, out, style) != "y":
        raise Declined


def ask_scopes(repo: Repo, stdin: TextIO, out: TextIO, style: Style) -> list[str]:
    """Ask about each scope with the exact files it covers. Returns the scopes the user allowed."""
    allowed, everything = [], False
    out.write(f"\n  Found {style(f'{len(repo.files):,}', YELLOW, True)} tracked files. Files over 1 MB and symlinks are always skipped.\n")
    for number, (key, scope) in enumerate(SCOPES.items(), 1):
        files = repo.plan.get(key)
        size = "up to 500 commits" if files is None else f"{len(files):,} {'file' if len(files) == 1 else 'files'}"
        card(out, style, scope.title, size, [("Reads", scope.reads), ("Why", scope.why)], step=(number, len(SCOPES)))
        if files == [] or everything:
            out.write("  " + (style("+ Allowed", GREEN, True) if files != [] else style("Nothing to read here", DIM)) + "\n")
            allowed.append(key)
            continue
        while (reply := ask("ynaq" if files is None else "ynfaq", stdin, out, style)) == "f":
            out.write("".join(f"    {clean(f)}\n" for f in files or ()) + "\n")
        if reply == "q":
            raise Declined
        everything = reply == "a"
        if reply in "ya":
            allowed.append(key)
    if not any(key == "history" or repo.plan[key] for key in allowed):
        raise Declined
    return allowed


def tool_line(tool: str) -> str:
    maker, license_ = TOOLS[tool]
    return f"{tool}, from {maker}. Open source ({license_}). It's your installed copy; Dragonscan doesn't include it."


def ask_github(name: str, stdin: TextIO, out: TextIO, style: Style) -> bool:
    card(out, style, "Optional: ask GitHub?", name,
         [("Tool", tool_line("gh")), ("Does", "Uses your gh sign-in to look up branch protection, required reviews and checks, and recent CI runs."),
          ("Sends", "The repo and branch name, to api.github.com. It only reads, and sends no code.")])
    return ask("yn", stdin, out, style) == "y"


def ask_secrets(stdin: TextIO, out: TextIO, style: Style) -> bool:
    card(out, style, "Optional: look for leaked secrets?", "gitleaks",
         [("Tool", tool_line("gitleaks")), ("Reads", "Every tracked file and the whole git history, including parts you skipped above."),
          ("Why", "Finds passwords and API keys that were committed, even if they were deleted later."),
          ("Shows", "File names and the kind of secret. Never the secret itself. Nothing is sent.")])
    return ask("yn", stdin, out, style) == "y"


def ask_dependencies(files: list[str], stdin: TextIO, out: TextIO, style: Style) -> bool:
    card(out, style, "Optional: check dependencies?", "osv-scanner",
         [("Tool", tool_line("osv-scanner")), ("Reads", f"{', '.join(files[:4])}{f' and {len(files) - 4} more' if len(files) > 4 else ''}"),
          ("Why", "Finds packages with published vulnerabilities."),
          ("Gets", "Public vulnerability data from osv-vulnerabilities.storage.googleapis.com. It can be hundreds of MB, and stays in "
                   "OSV-Scanner's cache. That server sees which package ecosystems you use, but no code or package names.")])
    return ask("yn", stdin, out, style) == "y"


def ask_workflows(files: list[str], stdin: TextIO, out: TextIO, style: Style) -> bool:
    card(out, style, "Optional: check GitHub workflows?", "zizmor",
         [("Tool", tool_line("zizmor")), ("Reads", f"{', '.join(files[:4])}{f' and {len(files) - 4} more' if len(files) > 4 else ''}"),
          ("Why", "Finds unsafe steps, such as actions that can change without you knowing."),
          ("Sends", "Nothing. It runs in offline mode.")])
    return ask("yn", stdin, out, style) == "y"


def tell_missing(tools: list[tuple[str, str]], out: TextIO, style: Style) -> None:
    """Say which optional checks can't be offered. This only informs, because Dragonscan never installs anything."""
    card(out, style, "Not available on this computer", "", [(tool, why) for tool, why in tools]
         + [("Get them", f"Dragonscan doesn't install anything itself. See {INSTALL}")], tone=DIM)


def ask_tests(root: Path, command: str, stdin: TextIO, out: TextIO, style: Style) -> str | None:
    """Show the exact command and what running it means. Returns the command, or None."""
    card(out, style, "Optional: run your tests?", command,
         [("Does", f"Runs that command once in {root}, to see if it passes and how long it takes."),
          ("Risk", "This runs the repo's own code with your full permissions. It can change files and use the network. "
                   "Only say yes if you trust this repo.", RED)], tone=RED)
    return command if ask("yn", stdin, out, style, {"y": ("Run it", GREEN)}) == "y" else None


class Show:
    """Draws the dragon on the alternate screen while a scan runs, then puts the terminal back."""
    def __init__(self, repo: Repo, out: TextIO, style: Style, clock: Callable[[], float] = time.monotonic) -> None:
        self.repo, self.out, self.style, self.clock = repo, out, style, clock
        self.area, self.file, self.finished = "Starting", "", False
        self.total = len(repo.readable)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def progress(self, title: str) -> None:
        self.area = title

    def reading(self, name: str) -> None:
        self.file = name

    def frame(self, t: float, columns: int, rows: int) -> list[str]:
        """One frame as text, never larger than the terminal."""
        style, done = self.style, len(self.repo.reads)
        share = 1 if self.finished or not self.total else min(1, done / self.total)
        wide = max(10, min(60, columns - 24))
        filled = round(wide * share)
        room = max(10, columns - 14)
        name = clean(self.file)
        status = [
            "",
            style("DRAGONSCAN", ORANGE, True) + "  " + clean(self.repo.root.name)[:room],
            style("#" * filled, YELLOW) + style("-" * (wide - filled), DIM) + f"  {done:,} of {self.total:,} files"[:max(0, columns - wide - 1)],
            f"  Checking  {'Done' if self.finished else self.area}"[:columns - 1],
            "  Reading   " + ("" if self.finished else name if len(name) < room else "..." + name[-(room - 4):]),
        ]
        art = pick(columns - 1, rows - len(status) - 1)
        dragon = draw(art, t, style.truecolor, width=columns - 1) if art else []
        return [*dragon, *status][:rows - 1]

    def _loop(self) -> None:
        start = self.clock()
        while not self.stop.is_set():
            size = shutil.get_terminal_size()
            lines = self.frame(self.clock() - start, size.columns, size.lines)
            self.out.write("\x1b[H" + "".join(x + "\x1b[K\r\n" for x in lines) + "\x1b[J")
            self.out.flush()
            self.stop.wait(FRAME)

    def __enter__(self) -> Self:
        self.began = self.clock()
        self.repo.on_read = self.reading
        self.out.write("\x1b[?1049h\x1b[?25l")
        self.thread.start()
        return self

    def __exit__(self, kind: type[BaseException] | None, *_: object) -> None:
        try:
            if kind is None:
                self.finished = True
                time.sleep(max(FRAME * 3, SHOWTIME - (self.clock() - self.began)))
        finally:
            self.stop.set()
            self.thread.join()
            self.out.write("\x1b[?25h\x1b[?1049l")
            self.out.flush()


def as_color(s: Report, style: Style, columns: int) -> str:
    """The report for a color terminal. Same facts as the plain one."""
    tint = {"pass": GREEN, "part": YELLOW, "fail": RED, "n/a": DIM}
    grade = GREEN if s["score"] >= 80 else YELLOW if s["score"] >= 40 else RED
    head = [style(clean(s["repo"]), None, True), "", style(f"{s['score']}/100 overall", grade, True), style(s["level"], grade), ""]
    for a in s["areas"].values():
        score = a["score"]
        filled = round((score or 0) / 5)
        tone = DIM if score is None else GREEN if score >= 80 else YELLOW if score >= 30 else RED
        bar = style("#" * filled, tone) + style("-" * (20 - filled), DIM)
        head.append(f"{bar} {'n/a' if score is None else score:>3}  {a['title']}")
    art = pick(columns - 58, 99)
    if art:
        dragon = draw(art, truecolor=style.truecolor)
        top = max(0, (len(dragon) - len(head)) // 2)
        side = [""] * top + head + [""] * (len(dragon) - top - len(head))
        head = [f"{d}  {h}" for d, h in zip(dragon, side, strict=False)]
    out = ["", *head, "", style(OVERALL, DIM)]
    if s["cap"]:
        out += ["", style(s["cap"], RED)]
    for key, a in s["areas"].items():
        out += ["", style(a["title"], ORANGE, True) + style(f"  weight {a['weight']}", DIM)]
        for c in s["checks"]:
            if c.area == key:
                m = mark(c)
                out.append(f"  {style(f'{m:4}', tint[m], True)}  {c.name}  {style(clean(c.evidence), DIM)}")
                out += [style(f"          {clean(x)}", DIM) for x in c.details if m != "pass"]
    if s["risks"]:
        out += ["", style(RISKS, ORANGE, True)]
        for x in s["risks"]:
            out.append(f"  {style(f'{x.status:7}', {'found': RED, 'clear': GREEN}.get(x.status, DIM), True)}  {x.name}  {style(clean(x.evidence), DIM)}")
            out += [style(f"             {clean(d)}", DIM) for d in x.details]
        out += [style(f"  {x}", YELLOW) for x in [install_hint(s)] if x]
    end = [style(x, YELLOW, True) for x in [gaps(s)] if x]
    if s["suggestions"]:
        end += ["", style(START, ORANGE, True), *(f"  {i}. {x['suggestion']}" for i, x in enumerate(s["suggestions"], 1)), ""]
    end += [style(CONTACT, YELLOW), style(SITE, ORANGE, True)]
    out += ["", style("Ask the team (a scan can't see these)", ORANGE, True), *(f"  - {q}" for q in s["not_visible"])]
    return "\n".join([*out, "", receipt(s), style(NOTE, DIM), "", *end, ""])
