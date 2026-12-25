"""Arrow-key chooser for ``rh setup`` (#15), standard library only.

``keys`` gives a reader of single keys, or None where the terminal cannot
do it; the caller then asks for a number instead.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sys

from . import banner

# A row must fit on one line, or going back up ends on the wrong one.
MIN_COLUMNS = 60

UP_LINES = "\x1b\x5b%dA"
CLEAR_LINE = "\r\x1b\x5b2K"

# What a POSIX terminal sends. The end of the input counts as Enter, as an
# empty answer does in the numbered prompt.
_POSIX = {b"\x1b\x5bA": "up", b"\x1bOA": "up",
          b"\x1b\x5bB": "down", b"\x1bOB": "down",
          b"\r": "enter", b"\n": "enter", b"\x04": "enter", b"": "enter"}


@contextlib.contextmanager
def _posix_keys(handle):
    import select
    import termios
    import tty

    held = []

    def read():
        data = held.pop() if held else os.read(handle, 1)
        if data == b"\x1b":
            # The Esc key sends one byte. Other keys send more at once, up to
            # a letter or a tilde; read them all, or a digit is left over. A
            # control byte is no part of them: it is the next key.
            while ((len(data) < 3 or not 64 <= data[-1] < 127)
                   and select.select([handle], [], [], 0.05)[0]):
                more = os.read(handle, 1)
                if not more or not 32 <= more[0] < 127:
                    held.append(more)
                    break
                data += more
        return _POSIX.get(data, data.decode("ascii", "replace"))

    before = termios.tcgetattr(handle)
    try:
        tty.setcbreak(handle)
        yield read
    finally:
        termios.tcsetattr(handle, termios.TCSADRAIN, before)


@contextlib.contextmanager
def _windows_keys(getwch):
    def read():
        key = getwch()
        if key in ("\x00", "\xe0"):
            return {"H": "up", "P": "down"}.get(getwch(), "")
        if key == "\x03":
            raise KeyboardInterrupt
        return "enter" if key == "\r" else key

    yield read


def _console_input():
    """True when stdin is a Windows console; ``NUL`` calls itself a
    terminal too, but no key ever comes from it."""
    import ctypes
    import msvcrt

    handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    mode = ctypes.c_uint32()
    return bool(ctypes.windll.kernel32.GetConsoleMode(
        handle, ctypes.byref(mode)))


def keys(stream):
    """A context manager whose value reads one key, or None."""
    if (os.environ.get("TERM") == "dumb"
            or shutil.get_terminal_size((80, 24)).columns < MIN_COLUMNS
            or not banner._enable_windows_vt(stream)):
        return None
    try:
        if os.name == "nt":
            import msvcrt

            return _windows_keys(msvcrt.getwch) if _console_input() else None
        import termios

        handle = sys.stdin.fileno()
        termios.tcgetattr(handle)
        return _posix_keys(handle)
    except Exception:
        return None


def pick(stream, rows, at, read, colour=False):
    """Show ``rows`` with a marker at index ``at``; return the chosen index.

    The arrow keys (or k and j) move the marker, a digit puts it on that
    row, Enter chooses.
    """
    while True:
        for index, row in enumerate(rows):
            mark = banner.paint(">", 42, colour) if index == at else " "
            stream.write("%s%s %s\n" % (CLEAR_LINE, mark, row))
        stream.flush()
        key = read()
        if key == "enter":
            return at
        if key in ("up", "k"):
            at = (at - 1) % len(rows)
        elif key in ("down", "j"):
            at = (at + 1) % len(rows)
        elif key.isdecimal() and 1 <= int(key) <= len(rows):
            at = int(key) - 1
        stream.write(UP_LINES % len(rows))
