"""Bugs 26 and 27: configs and backups from someone else.

26: a config section of the wrong type (`macros = 5`, `button_1 = 5`, ...) stopped
the TUI and the GTK window with a traceback; they now refuse it with the same
kind of message the command line gives, before anything is drawn.
27: control characters (C0, DEL, C1) in config or backup text reached the
terminal as they are, so an ESC sequence in a key could recolour it or fake a
line; everything shown from such a file is escaped now.

The GTK half of these runs in tests/test_gui.py (it needs a display)."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from m913ctl import edit
from m913ctl import model as M
from m913ctl import scripts as S
from m913ctl import tui
from m913ctl.safetext import safe_lines, safe_text
from tests.test_flows import run

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "config.toml"
ESC = "\x1b"
CONTROL = [chr(c) for c in list(range(0x20)) + [0x7F] + list(range(0x80, 0xA0))]

try:
    import pyte  # noqa: F401
    from tests.ptyshot import Term
except ImportError:  # pragma: no cover
    Term = None

# (config text, the message the TUI / GTK window stop with); `m913ctl check` refuses each too
WRONG_TYPES = [
    ("macros = 5\n", "[macros.<name>] tables expected"),
    ("[buttons]\nbutton_1 = 5\n", "buttons.button_1 must be a string"),
    ('led = "x"\n', "[led] takes mode, color, brightness, speed"),
    ("[macros.m]\nevents = 5\n", "macros.m.events must be a list of strings"),
    ('[macros.m]\nevents = ["tap a", 5]\n', "macros.m.events must be a list of strings"),
    ('[macros.m]\nevents = ["tap a"]\ndelay = "x"\n', "macros.m.delay must be 3-65535 ms"),
    ('[macros.m]\nevents = ["tap a"]\nrepeat = [1]\n', 'macros.m.repeat must be 1-253'),
    ("[macros]\nm = 5\n", "macros.m must be a table"),
    ('report_rate = "x"\n', "report_rate must be one of [125, 250, 500, 1000]"),
    ('[led]\nmode = ["static"]\n', "led.mode must be one of"),
    ("[led]\ncolor = 5\n", "led.color: colours are hex strings"),
    ('[led]\nbrightness = "x"\n', "led.brightness is 1-10"),
    ("[dpi]\nlevels = [[800]]\n", "dpi.levels entries are 1600 or [1600, 800]"),
    ('[dpi]\nlevels = ["800"]\n', "dpi.levels entries are 1600 or [1600, 800]"),
    ("[dpi]\nlevels = [800]\ncolors = [5]\n", "dpi.colors: colours are hex strings"),
    ("dpi = 5\n", "[dpi] takes levels"),
    ("[commands]\nbutton_1 = 5\n", "commands.button_1 must be a non-empty command string"),
    ("commands = 5\n", "[commands] must be a table"),
    ("buttons = 5\n", "[buttons] must be a table"),
]


def tui_run(path):
    err = io.StringIO()
    with contextlib.redirect_stderr(err), mock.patch.dict(os.environ, {}):
        with mock.patch.object(tui.curses, "wrapper", side_effect=AssertionError("drawn")):
            rc = tui.run(path)
    return rc, err.getvalue()


class SafeText(unittest.TestCase):
    def test_every_control_character_is_escaped(self):
        for c in CONTROL:
            out = safe_text(f"a{c}b")
            self.assertFalse(any(ch in out for ch in CONTROL), repr(c))
            self.assertTrue(out.startswith("a\\") and out.endswith("b"), out)
        self.assertEqual(safe_text("\x1b[31m"), "\\x1b[31m")
        self.assertEqual(safe_text("\x9b2J\x7f"), "\\x9b2J\\x7f")
        self.assertEqual(safe_text("a\nb\tc\rd"), "a\\nb\\tc\\rd")

    def test_everything_else_is_left_alone(self):
        for s in ("button_1: back", "Árvíztűrő tükörfúrógép", "ctrl+shift+t", "日本語", "💡", ""):
            self.assertEqual(safe_text(s), s)
        self.assertEqual(safe_text(5), "5")

    def test_lines_keep_their_breaks(self):
        self.assertEqual(safe_lines("one\x1b\ntwo"), "one\\x1b\ntwo")


class WrongTypes(unittest.TestCase):
    """Bug 26."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name,
                                                "XDG_CONFIG_HOME": self.tmp.name})
        self.env.start()
        self.addCleanup(self.env.stop)

    def cfg(self, text):
        p = Path(self.tmp.name, "c.toml")
        p.write_text(text)
        return str(p)

    def test_shape_errors(self):
        import tomllib
        for text, want in WRONG_TYPES:
            with self.subTest(text=text):
                err = edit.shape_error(tomllib.loads(text))
                self.assertIsNotNone(err)
                self.assertIn(want, err)

    def test_good_configs_and_wrong_values_pass_the_shape_check(self):
        import tomllib
        self.assertIsNone(edit.shape_error(tomllib.loads(EXAMPLE.read_text())))
        for text in ("", "report_rate = 999\n", '[led]\ncolor = "zz0000"\n',
                     "[buttons]\nleft = 'nope'\n", '[macros.m]\nevents = []\n',
                     '[macros.m]\nevents = ["tap a"]\nrepeat = "x"\n',
                     "[dpi]\nlevels = [100, [800, 400]]\n", '[commands]\nfoo = "ls"\n'):
            with self.subTest(text=text):   # the editors show these, with check()'s error
                self.assertIsNone(edit.shape_error(tomllib.loads(text)))

    def test_the_command_line_refuses_each_file_too(self):
        for text, _ in WRONG_TYPES:
            with self.subTest(text=text):
                rc, out, err = run("--sensor", "3335", "check", self.cfg(text))
                self.assertEqual(rc, 1)
                self.assertTrue(err.startswith("m913ctl: "), err)
                self.assertNotIn("Traceback", err)

    def test_tui_refuses_before_drawing(self):
        for text, want in WRONG_TYPES:
            with self.subTest(text=text):
                path = self.cfg(text)
                rc, err = tui_run(path)
                self.assertEqual(rc, 1)
                self.assertTrue(err.startswith(f"m913ctl: {path}: "), err)
                self.assertIn(want, err)

    def test_tui_starts_on_a_good_config(self):
        with mock.patch.object(tui.curses, "wrapper", return_value=0) as w:
            self.assertEqual(tui.run(self.cfg(EXAMPLE.read_text())), 0)
        w.assert_called_once()

    def test_merge_skips_command_keys_that_are_no_button(self):
        # "Read mouse" with `[commands] foo = ...` in the file (check() reports it) used to raise
        new = edit.merge_from_mouse({"commands": {"foo": "ls", "button_1": "echo hi"}},
                                    {"buttons": {"button_1": "macro:cmd1"},
                                     "macros": {"cmd1": {"events": ["type echo hi", "tap enter"]}}})
        self.assertEqual(new["commands"], {"button_1": "echo hi"})


class ControlCharacters(unittest.TestCase):
    """Bug 27: what a config or backup says never reaches the terminal raw."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name,
                                                "XDG_CONFIG_HOME": self.tmp.name})
        self.env.start()
        self.addCleanup(self.env.stop)

    def cfg(self, text, name="c.toml"):
        p = Path(self.tmp.name, name)
        p.write_text(text)
        return str(p)

    def assertNoControl(self, text):
        bad = sorted({repr(c) for c in text if c in CONTROL and c != "\n"})
        self.assertEqual(bad, [], text)

    def test_cli_errors_escape_config_keys(self):
        cases = [
            '[commands]\n"\\u001b[31mbutton_1" = "ls"\n',           # a command key
            '[buttons]\nbutton_1 = "macro:\\u001b[2Jx"\n',          # a macro name in an action
            '[buttons]\nbutton_1 = "macro:a\\u009b2J"\n',           # C1 CSI
            '[buttons]\nbutton_1 = "macro:a\\u007fb"\n',            # DEL
            '[commands]\n"x\\ny" = "ls"\n',                         # a newline: a fake second line
        ]
        for text in cases:
            with self.subTest(text=text):
                rc, out, err = run("--sensor", "3335", "check", self.cfg(text))
                self.assertEqual(rc, 1)
                self.assertNoControl(err)
                self.assertEqual(len(err.strip().splitlines()), 1, err)
                self.assertTrue("\\x" in err or "\\n" in err, err)   # shown, escaped

    def test_messages_from_the_model_are_clean(self):
        with self.assertRaises(M.ConfigError) as e:
            S.split({"commands": {f"{ESC}]0;title{chr(7)}": "ls"}})
        self.assertNoControl(str(e.exception))
        with self.assertRaises(M.ConfigError) as e:
            edit.text_to_macro(f"m{ESC}[2J", "down a\n")   # a name typed into an editor
        self.assertNoControl(str(e.exception))
        self.assertIn("\\x1b[2J", str(e.exception))
        with self.assertRaises(M.ConfigError) as e:
            M.validate({"buttons": {"button_1": f"macro:{ESC}x"}})
        self.assertNoControl(str(e.exception))
        self.assertIsNone(edit.shape_error({"buttons": {"button_1": f"{ESC}[2J"}}))
        self.assertNoControl(edit.shape_error({"macros": {f"{ESC}x": 5}}))

    def test_backup_file_names_are_escaped(self):
        name = Path(self.tmp.name, f"b{ESC}[2J.json")
        rc, out, err = run("--sensor", "3335", "restore", str(name))
        self.assertEqual(rc, 1)
        self.assertNoControl(err)
        self.assertIn("\\x1b[2J", err)
        name.write_text("{")
        rc, out, err = run("--sensor", "3335", "restore", str(name))
        self.assertEqual(rc, 1)
        self.assertNoControl(err)

    def test_tui_load_error_is_escaped(self):
        rc, err = tui_run(self.cfg("x = \x1b\n"))   # not TOML: tomllib names the character
        self.assertEqual(rc, 1)
        self.assertNoControl(err)

    @unittest.skipIf(Term is None, "pyte not installed")
    def test_tui_screen_shows_escapes_not_colours(self):
        path = self.cfg('[buttons]\nbutton_1 = "\\u001b[31mRED\\u001b]0;pwned\\u0007"\n'
                        '[macros."\\u009b2Jm"]\nevents = ["tap a"]\n'
                        '[led]\nmode = "static"\ncolor = "#FF8800"\n')
        env = {"XDG_CONFIG_HOME": self.tmp.name, "XDG_STATE_HOME": self.tmp.name,
               "PYTHONPATH": str(ROOT)}
        t = Term([sys.executable, "-m", "m913ctl", "--sensor", "3335", "tui", path], env=env)
        try:
            txt = t.text()
            self.assertIn("\\x1b[31mRED\\x1b]0;pwned\\x07", txt)    # drawn as text
            self.assertNotIn("Traceback", txt)
            t.send("2")
            self.assertIn("\\x9b2Jm", t.text())
            t.send("3")                                         # "#FF8800" drew a swatch: no crash
            txt = t.text()
            self.assertIn("#FF8800", txt)
            self.assertNotIn("Traceback", txt)
        finally:
            t.close()


if __name__ == "__main__":
    unittest.main()
