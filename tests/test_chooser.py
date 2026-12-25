"""The arrow-key chooser of rh setup (#15)."""

import contextlib
import io
import os
import unittest
from unittest import mock

from radarhound import chooser
from radarhound import setup as setup_mod

try:
    import pty
    import termios
except ImportError:
    pty = termios = None

ROWS = ["1. first", "2. second", "3. third"]


def _reader(*keys):
    left = iter(keys)
    return lambda: next(left)


class PickTest(unittest.TestCase):
    def _pick(self, at, *keys):
        self.stream = io.StringIO()
        return chooser.pick(self.stream, ROWS, at, _reader(*keys))

    def test_arrow_keys_move_the_marker_and_enter_chooses(self):
        self.assertEqual(self._pick(1, "enter"), 1)
        self.assertEqual(self._pick(0, "down", "down", "enter"), 2)
        self.assertEqual(self._pick(0, "up", "enter"), 2)
        self.assertEqual(self._pick(2, "down", "enter"), 0)
        self.assertEqual(self._pick(0, "j", "j", "k", "enter"), 1)

    def test_a_digit_goes_to_its_row_and_other_keys_do_nothing(self):
        self.assertEqual(self._pick(0, "3", "enter"), 2)
        self.assertEqual(self._pick(1, "9", "0", "x", "", "enter"), 1)

    def test_each_move_draws_the_rows_again_in_place(self):
        self._pick(0, "down", "enter")
        first, second = self.stream.getvalue().split(chooser.UP_LINES % 3)
        self.assertEqual(
            [line.replace(chooser.CLEAR_LINE, "") for line in
             first.split("\n")], ["> 1. first", "  2. second", "  3. third", ""])
        self.assertEqual(
            [line.replace(chooser.CLEAR_LINE, "") for line in
             second.split("\n")], ["  1. first", "> 2. second", "  3. third", ""])


class KeysTest(unittest.TestCase):
    def test_what_a_windows_console_sends(self):
        sent = iter("\xe0H\x00P\xe0K\r3\x03")
        with chooser._windows_keys(lambda: next(sent)) as read:
            self.assertEqual([read() for _ in range(5)],
                             ["up", "down", "", "enter", "3"])
            with self.assertRaises(KeyboardInterrupt):
                read()

    def test_an_escape_takes_no_key_that_follows_it(self):
        for data, keys in ((b"\x1b\x1b\r", ["\x1b", "\x1b", "enter"]),
                           (b"\x1b\x5b1\r", ["\x1b\x5b1", "enter"]),
                           (b"\x1b\x1b\x5bA", ["\x1b", "up", "enter"]),
                           (b"\x1b", ["\x1b", "enter"])):
            left = [bytes([byte]) for byte in data]
            with self.subTest(data=data), \
                    mock.patch.dict("sys.modules", termios=mock.Mock(),
                                    tty=mock.Mock()), \
                    mock.patch("select.select", return_value=([0], [], [])), \
                    mock.patch.object(
                        chooser.os, "read",
                        lambda *_: left.pop(0) if left else b""), \
                    chooser._posix_keys(0) as read:
                self.assertEqual([read() for _ in keys], keys)

    @unittest.skipIf(pty is None, "needs a POSIX terminal")
    def test_what_a_posix_terminal_sends(self):
        master, handle = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, handle)
        line_mode = termios.ICANON | termios.ECHO
        self.assertEqual(termios.tcgetattr(handle)[3] & line_mode, line_mode)
        with chooser._posix_keys(handle) as read:
            self.assertEqual(termios.tcgetattr(handle)[3] & line_mode, 0)
            for data, name in ((b"\x1b\x5bA", "up"), (b"\x1bOB", "down"),
                               (b"\x1b", "\x1b"), (b"2", "2"),
                               (b"\x1b\x5b1;2A", "\x1b\x5b1;2A"),
                               (b"\x1b\x5b12~", "\x1b\x5b12~"),
                               (b"\n", "enter"), (b"\r", "enter"),
                               (b"\x04", "enter")):
                os.write(master, data)
                self.assertEqual(read(), name)
            with mock.patch.object(chooser.os, "read", return_value=b""):
                self.assertEqual(read(), "enter")
        self.assertEqual(termios.tcgetattr(handle)[3] & line_mode, line_mode)

    def test_no_keys_without_a_terminal_that_can_do_it(self):
        stream = mock.Mock()
        with mock.patch.object(chooser.banner, "_enable_windows_vt",
                               return_value=True) as escapes:
            for term, columns in (("dumb", "80"), ("x", "40")):
                with mock.patch.dict(os.environ, {"TERM": term,
                                                  "COLUMNS": columns}):
                    self.assertIsNone(chooser.keys(stream))
            # Both answers came before the terminal itself was asked.
            escapes.assert_not_called()
            with mock.patch.dict(os.environ, {"TERM": "x", "COLUMNS": "80"}), \
                    open(os.devnull, encoding="utf-8") as nothing, \
                    mock.patch.object(chooser.sys, "stdin", nothing):
                self.assertIsNone(chooser.keys(stream))
            escapes.assert_called_once_with(stream)


class SetupChooserTest(unittest.TestCase):
    def _choose(self, keys):
        out = setup_mod._Out(io.StringIO(), False, False)
        ask = mock.Mock(return_value="3")
        agent = setup_mod.choose_agent(out, ["claude-code"], ask, keys)
        return agent, ask.called, out.stream.getvalue()

    def test_setup_uses_the_keys_and_asks_for_a_number_without_them(self):
        agent, asked, text = self._choose(
            contextlib.nullcontext(_reader("down", "enter")))
        self.assertEqual((agent, asked), ("codex", False))
        self.assertIn("Arrow keys move, Enter chooses.", text)
        agent, asked, text = self._choose(None)
        self.assertEqual((agent, asked), ("opencode", True))
        self.assertNotIn("Arrow keys", text)

    def test_an_interactive_setup_reads_keys_from_its_terminal(self):
        # The first step fails, so setup writes nothing here.
        out = io.StringIO()
        keys = mock.Mock(return_value=contextlib.nullcontext(
            _reader("3", "enter")))
        with mock.patch.object(setup_mod, "_is_tty", return_value=True), \
                mock.patch.object(chooser, "keys", keys), \
                mock.patch("radarhound.project.find_root", return_value="."), \
                mock.patch("radarhound.project.init", return_value=1):
            setup_mod.run(stream=out)
        keys.assert_called_once_with(out)
        self.assertIn("Setting up Radarhound for OpenCode", out.getvalue())


if __name__ == "__main__":
    unittest.main()
