"""Consent, the dragon and the live display."""
import io
import os
import re
import sys
import threading
import time
from pathlib import Path

import pytest

from dragonscan import cli, ui
from dragonscan.checks import scan
from dragonscan.dragon import FLAME_WIDTH, LARGE, SMALL, draw, pick
from dragonscan.keys import read_key
from dragonscan.repo import SCOPES, Repo
from dragonscan.ui import Declined, Show, Style, as_color, ask, ask_scopes, ask_to_list, card

FILES = {"a.py": "x = 1\n", "README.md": "hello\n", "Makefile": "a:\n\tb\n"}
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def color(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLORTERM", "truecolor")
    return Style(Terminal())


def flat(shown):
    """Text inside the cards, with borders and line wrapping removed."""
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", shown).split())


def answer(repo, replies):
    out = Terminal()
    return ask_scopes(repo, io.StringIO(replies), out, Style(out, plain=True)), out.getvalue()


def test_each_scope_is_asked_about_and_explained(make):
    allowed, shown = answer(Repo(make(FILES), allow=()), "y\nn\ny\nn\n")
    assert allowed == ["source", "config"]
    for scope in SCOPES.values():
        assert scope.title in shown and scope.reads in flat(shown) and scope.why in flat(shown)


def test_enter_answers_nothing(make):
    """Typing "y" then Enter must not also answer the next question."""
    repo = Repo(make(FILES), allow=())
    assert answer(repo, "\n\nn\nn\nn\ny\n")[0] == ["history"]
    assert answer(repo, "yyyn")[0] == ["source", "docs", "config"]


def test_allow_the_rest(make):
    assert answer(Repo(make(FILES), allow=()), "n\na\n")[0] == ["docs", "config", "history"]


def test_listing_files_then_answering(make):
    allowed, shown = answer(Repo(make(FILES), allow=()), "f\ny\nn\nn\nn\n")
    assert allowed == ["source"] and "    a.py\n" in shown


def test_other_keys_do_nothing(make):
    assert answer(Repo(make(FILES), allow=()), "x7 ?Ynnn")[0] == ["source"]


def test_escape_stops(make):
    with pytest.raises(Declined):
        answer(Repo(make(FILES), allow=()), "y\x1b")


@pytest.mark.parametrize("replies", ["q\n", "y\nq\n", "", "y\n", "n\nn\nn\nn\n"])
def test_quitting_or_refusing_everything_stops(make, replies):
    with pytest.raises(Declined):
        answer(Repo(make(FILES), allow=()), replies)


def test_file_names_cannot_take_over_the_prompt(make):
    shown = answer(Repo(make({"a\x1b[2J.py": "x"}), allow=()), "f\ny\nn\n")[1]
    assert "\x1b" not in shown


@pytest.mark.parametrize("reply", ["", "\n", "n\n", "q\n"])
def test_listing_needs_a_yes(reply):
    out = Terminal()
    with pytest.raises(Declined):
        ask_to_list("/x", io.StringIO(reply), out, Style(out, plain=True))


def session(monkeypatch, capsys, args, replies):
    """Run the CLI as if at a terminal, returning (exit code, stdout, stderr)."""
    class Input(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.setattr("sys.stdin", Input(replies))
    monkeypatch.setattr("sys.stderr.isatty", lambda: True, raising=False)
    code = cli.main(args)
    return code, *capsys.readouterr()


def test_refusing_the_first_question_never_opens_the_repo(make, monkeypatch, capsys):
    monkeypatch.setattr(cli, "Repo", lambda *a, **k: pytest.fail("opened the repo without permission"))
    code, out, _ = session(monkeypatch, capsys, [str(make(FILES)), "--plain"], "n\n")
    assert code == 2 and out == ""


def test_interactive_scan(make, monkeypatch, capsys):
    code, out, err = session(monkeypatch, capsys, [str(make(FILES)), "--plain"], "y\ny\ny\ny\nn\n")
    assert code == 0 and "Read 3 files and 0 commit messages" in out and "Recent git history" in out
    assert "\x1b" not in out + err


def test_allow_flag_limits_the_scan(make, capsys):
    assert cli.main([str(make(FILES)), "--allow", "docs"]) == 0
    assert "Read 1 files and 0 commit messages" in capsys.readouterr().out


@pytest.mark.parametrize("args", [["--allow", "dcos"], ["--allow", ""], ["--yes", "--allow", "docs"]])
def test_bad_consent_flags(args):
    with pytest.raises(SystemExit) as e:
        cli.main(args)
    assert e.value.code == 2


def test_help_lists_every_scope(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    shown = capsys.readouterr().out
    assert all(key in shown and scope.reads in shown for key, scope in SCOPES.items())


def test_unwritable_html_is_a_clean_error(make, tmp_path, capsys):
    assert cli.main([str(make(FILES)), "--yes", "--html", str(tmp_path / "no" / "r.html")]) == 2
    assert "No such file" in capsys.readouterr().err


@pytest.mark.parametrize("setting", [("NO_COLOR", "1"), ("TERM", "dumb")])
def test_color_can_be_turned_off(color, monkeypatch, setting):
    monkeypatch.setenv(*setting)
    assert Style(Terminal())("x", (1, 2, 3)) == "x"


def test_no_color_when_piped(color):
    assert not Style(io.StringIO()).on


@pytest.mark.parametrize("art", [LARGE, SMALL])
def test_dragon_grids_line_up(art):
    assert all(len(g) == len(b) == len(i) == art.width for g, b, i in art.rows)
    assert art.height == len(art.body.strip().split("\n")) == len(art.ink.strip().split("\n"))
    assert all(ord(ch) < 128 for row in art.rows for ch in row[0])


@pytest.mark.parametrize("art", [LARGE, SMALL])
@pytest.mark.parametrize("truecolor", [True, False])
def test_dragon_draws_at_a_fixed_size(art, truecolor):
    still = [ANSI.sub("", x) for x in draw(art, truecolor=truecolor)]
    moving = [ANSI.sub("", x) for x in draw(art, 1.0, truecolor)]
    assert {len(x) for x in still} == {art.width} and {len(x) for x in moving} == {art.width + FLAME_WIDTH - 6}
    assert "<@>" in still[art.eye[1]]
    assert all(ANSI.findall(x)[-1:] in ([], ["\x1b[0m"]) for x in draw(art, 1.0, truecolor))


def test_dragon_moves_and_breathes_fire():
    assert draw(LARGE, .5) != draw(LARGE, .6)
    fire = [ANSI.sub("", x)[LARGE.width:] for x in draw(LARGE, .5)]
    assert any(x.strip() for x in fire)


def test_dragon_without_color_has_no_escapes():
    assert not any("\x1b" in x for x in draw(SMALL, colored=False))


def test_pick_fits_the_terminal():
    assert pick(200, 60) is LARGE and pick(50, 25) is SMALL and pick(30, 60) is None and pick(200, 5) is None


@pytest.mark.parametrize("columns,rows", [(200, 60), (80, 24), (45, 30), (30, 8), (20, 3)])
def test_frames_never_overflow(make, color, columns, rows):
    show = Show(Repo(make(FILES)), Terminal(), color)
    show.reading("deep/" * 60 + "\x1b[2J.py")
    lines = show.frame(1.0, columns, rows)
    assert len(lines) < rows
    assert all(len(ANSI.sub("", x)) <= columns for x in lines)


@pytest.mark.parametrize("error", [None, KeyboardInterrupt, ValueError])
def test_terminal_is_always_restored(make, color, monkeypatch, error):
    monkeypatch.setattr(ui, "SHOWTIME", 0)
    out = Terminal()
    show = Show(Repo(make(FILES)), out, color)
    try:
        with show:
            if error:
                raise error
    except (KeyboardInterrupt, ValueError):
        pass
    assert out.getvalue().endswith("\x1b[?25h\x1b[?1049l") and not show.thread.is_alive()


def test_progress_reports_each_area(make):
    seen = []
    result = scan(Repo(make(FILES)), seen.append)
    assert seen == [a["title"] for a in result["areas"].values()]


@pytest.mark.parametrize("columns", [40, 80, 100, 160])
def test_color_report_has_the_same_facts(make, color, columns):
    s = scan(Repo(make({**FILES, "AGENTS.md": "`gone/` A human \x1b[2J must review\n"})))
    text = ANSI.sub("", as_color(s, color, columns))
    assert all(c.name in text for c in s["checks"]) and f"{s['score']}/100" in text and "\x1b" not in text


@pytest.fixture
def pty_pair():
    """A real pseudo-terminal: (the keyboard's end, stdin's end)."""
    pty = pytest.importorskip("pty")
    keyboard, terminal = pty.openpty()
    with os.fdopen(terminal, "r", closefd=False) as stdin:
        yield keyboard, stdin
    os.close(keyboard)
    os.close(terminal)


def press(keyboard, *keys):
    """Send keys a moment after the reader starts waiting."""
    def send():
        for key in keys:
            time.sleep(.2)
            os.write(keyboard, key)
    threading.Thread(target=send, daemon=True).start()


@pytest.mark.skipif(sys.platform == "win32", reason="uses a pseudo-terminal")
@pytest.mark.parametrize("sent,expected", [(b"y", "y"), (b"Y", "y"), (b"\x1b[A", "?"), (b"yyyy", "?"), (b"\x1b", "\x1b"), (b"\x04", "\x04")])
def test_one_keystroke_without_enter(pty_pair, sent, expected):
    import termios
    keyboard, stdin = pty_pair
    normal = termios.ECHO | termios.ICANON | termios.ISIG
    before = termios.tcgetattr(stdin)[3] & normal
    press(keyboard, sent)
    assert read_key(stdin) == expected
    assert termios.tcgetattr(stdin)[3] & normal == before == normal


@pytest.mark.skipif(sys.platform == "win32", reason="uses a pseudo-terminal")
def test_keys_typed_before_the_question_are_dropped(pty_pair):
    keyboard, stdin = pty_pair
    os.write(keyboard, b"a\n")
    time.sleep(.1)
    press(keyboard, b"\x1b[A", b"n")
    out = Terminal()
    assert ask("ynaq", stdin, out, Style(out, plain=True)) == "n"


@pytest.mark.parametrize("columns", [30, 50, 80, 200])
def test_cards_line_up(monkeypatch, color, columns):
    monkeypatch.setenv("COLUMNS", str(columns))
    out = Terminal()
    card(out, color, "Title", "a-long-command " * 9, [("Where", "/very/long/path" * 12), ("Why", "words " * 40)], step=(2, 4))
    lines = ANSI.sub("", out.getvalue()).strip("\n").split("\n")
    assert len({len(x) for x in lines}) == 1 and "●●○○" in lines[0]


@pytest.mark.parametrize("columns", [36, 80])
def test_long_labels_keep_cards_aligned(monkeypatch, color, columns):
    monkeypatch.setenv("COLUMNS", str(columns))
    out = Terminal()
    ui.tell_missing([("osv-scanner", "Finds packages with known vulnerabilities.")], out, color)
    lines = ANSI.sub("", out.getvalue()).strip("\n").split("\n")
    assert len({len(x) for x in lines}) == 1 and "osv-scanner  " in "".join(lines)


def test_cards_fall_back_to_ascii():
    class Ascii(Terminal):
        encoding = "ascii"
    out = Ascii()
    card(out, Style(out, plain=True), "Title", "x", [("Why", "because")], step=(1, 4))
    assert out.getvalue().isascii() and "*ooo" in out.getvalue()


def test_key_caps_show_the_choice(color):
    out = Terminal()
    ask("ynfaq", io.StringIO("y"), out, color)
    shown = ANSI.sub("", out.getvalue())
    assert " Y  Allow" in shown and " A  Allow the rest" in shown and "+ Allowed" in shown


def test_every_tool_is_disclosed_with_its_license(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    shown = capsys.readouterr().out
    readme = (Path(ui.__file__).parent.parent / "README.md").read_text("utf-8")
    for tool, (_, license_) in ui.TOOLS.items():
        assert re.search(rf"{tool} +{license_}", shown) and re.search(rf"\[{tool}\]\(.*\| {license_} \|", readme, re.I)


@pytest.mark.parametrize("ask_about,tool", [
    (lambda *a: ui.ask_github("o/r", *a), "gh"), (ui.ask_secrets, "gitleaks"), (lambda *a: ui.ask_dependencies(["uv.lock"], *a), "osv-scanner")])
def test_panels_name_the_tool_and_license(ask_about, tool):
    out = Terminal()
    assert ask_about(io.StringIO("y"), out, Style(out, plain=True))
    assert ui.tool_line(tool) in flat(out.getvalue())
