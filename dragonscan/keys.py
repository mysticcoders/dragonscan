"""Reading one keystroke at a time, without Enter."""
import os
import sys
from typing import TextIO

if sys.platform == "win32":
    import msvcrt
else:
    import termios
    import tty

END = ("", "\x04", "\x1b")  # end of input, Ctrl-D and Esc


def read_key(stdin: TextIO) -> str:
    """One key press, lowercased. Returns "" at the end of input, and "?" for arrows, pastes and other sequences.

    Keys typed before the question appeared are thrown away, so they can't approve something unseen.
    """
    try:
        fd = stdin.fileno()
    except (AttributeError, OSError, ValueError):
        return stdin.read(1).lower()
    if not os.isatty(fd):
        return stdin.read(1).lower()
    if sys.platform == "win32":
        while msvcrt.kbhit():
            msvcrt.getwch()
        key = msvcrt.getwch()
        if key in ("\x00", "\xe0"):
            msvcrt.getwch()
            return "?"
        if key == "\x03":
            raise KeyboardInterrupt
        return key.lower()
    before = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd, termios.TCSANOW)
        termios.tcflush(fd, termios.TCIFLUSH)
        data = os.read(fd, 1024).decode("utf-8", "replace")
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, before)
    return data.lower() if len(data) <= 1 else "?"
