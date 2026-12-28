"""GTK window tests. They need a display, so they only run with
M913_GUI_TESTS=1 (e.g. under gtk4-broadwayd with GDK_BACKEND=broadway)."""

import copy
import os
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

RUN = os.environ.get("M913_GUI_TESTS") == "1"
if RUN:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib

    from m913ctl import gui
    from tests.test_m913ctl import FakeHardware, fake_mouse

from m913ctl import protocol as P  # noqa: E402

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "config.toml"


def spin(seconds=0.3, until=None):
    ctx = GLib.MainContext.default()
    end = time.time() + seconds
    while time.time() < end:
        while ctx.pending():
            ctx.iteration(False)
        if until and until():
            return True
        time.sleep(0.01)
    return until() if until else True


@unittest.skipUnless(RUN, "set M913_GUI_TESTS=1 with a display")
class Window(unittest.TestCase):
    n = 0

    @classmethod
    def setUpClass(cls):
        Adw.init()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name,
                                                "XDG_CONFIG_HOME": self.tmp.name})
        self.env.start()
        self.cfg = Path(self.tmp.name, "c.toml")
        self.cfg.write_text(EXAMPLE.read_text())
        # a fresh id per test: with a D-Bus session bus (as on CI) the previous
        # test's application object is still exported under the old one
        Window.n += 1
        self.app = Adw.Application(application_id=f"io.github.m913ctl.test{Window.n}")
        self.app.register(None)
        self.hw = FakeHardware()
        self.hw.mem[0x60:0xA0] = b"".join(P.field(1, 1, 0) for _ in range(16))
        self.fm = fake_mouse(self.hw)
        self.fm.__enter__()
        self.w = gui.Window(self.app, str(self.cfg))
        self.w.present()
        spin()

    def tearDown(self):
        self.w.saved = self.w.raw
        self.w.destroy()
        spin(0.1)
        self.fm.__exit__(None, None, None)
        self.env.stop()
        self.tmp.cleanup()

    def test_led_rate_dpi_edits(self):
        self.w.set_led("mode", "rainbow")
        self.w.set_rate(1)
        self.w.dpi_edit(add=True)
        spin()
        self.w.dpi_edit(0, value=1234)
        spin()
        r = self.w.raw
        self.assertEqual(r["led"]["mode"], "rainbow")
        self.assertEqual(r["report_rate"], 125)
        self.assertEqual(r["dpi"]["levels"], [1200, 1600, 3200, 6400])
        self.assertEqual(len(r["dpi"]["colors"]), 4)
        self.assertIn("•", self.w.get_title())

    def test_colour_dots_and_rainbow(self):
        self.w.set_led("mode", "static")
        spin()
        self.w.set_led("color", "00ffff")
        spin()
        self.assertEqual(self.w.raw["led"]["color"], "00ffff")
        row = self.w.groups["led"]
        found = []

        def walk(wd):
            if "m913-active" in wd.get_css_classes():
                found.append(wd.get_tooltip_text())
            c = wd.get_first_child()
            while c:
                walk(c)
                c = c.get_next_sibling()
        walk(row)
        self.assertEqual(found, ["#00ffff"])
        self.w.set_led("mode", "rainbow")
        spin()
        found.clear()
        walk(self.w.groups["led"])
        self.assertEqual(found, [])  # no colour row in rainbow

    def test_led_not_managed(self):
        self.w.set_led("mode", gui.NOT_MANAGED)
        spin()
        self.assertNotIn("led", self.w.raw)

    def test_bad_change_is_reverted(self):
        before = copy.deepcopy(self.w.raw)
        self.w.raw["buttons"]["button_1"] = "key:nope"
        self.w.changed(before)
        self.assertEqual(self.w.raw["buttons"]["button_1"], "back")

    def test_apply_writes_mouse_and_config(self):
        answers = []

        def present(dlg, parent):
            answers.append(dlg.get_heading())
            GLib.idle_add(lambda: (dlg.emit("response", "write"), False)[1])

        with mock.patch.object(Adw.AlertDialog, "present", present):
            self.w.set_led("brightness", 3)
            spin()
            self.w.apply()
            done = spin(10, until=lambda: not self.w.busy and self.w.raw == self.w.saved)
        self.assertTrue(done)
        self.assertTrue(answers and answers[0].startswith("Write "))
        saved = tomllib.loads(self.cfg.read_text())
        self.assertEqual(saved["led"]["brightness"], 3)
        self.assertEqual(bytes(self.hw.mem[0x5A:0x5C]), P.field(P.BRIGHTNESS[2]))
        self.assertTrue(list(Path(self.tmp.name, "m913ctl").glob("backup-*.json")))

    def test_backup_restore_roundtrip(self):
        import os
        from m913ctl import ops as O
        # the window saves a baseline backup by itself on first connect
        spin(5, until=lambda: len(O.list_backups()) == 1)
        self.assertEqual(len(O.list_backups()), 1)
        # start from a known mouse state, back it up, change it, restore it
        self.hw.mem[0x54:0x58] = P.field(0, 255, 0)  # green LED
        with gui.D.Mouse(self.w.dev["node"]) as m:
            path = O.make_backup(m, self.w.dev, self.w.sensor)
        self.assertTrue(os.path.exists(path))
        baseline = bytes(self.hw.mem)
        self.hw.mem[0x54:0x58] = P.field(0x11, 0, 0)  # mutate the mouse
        backup = O.load_backup(path)
        with gui.D.Mouse(self.w.dev["node"]) as m:
            changed, bad, pre = O.restore(m, backup, self.w.sensor, dev=self.w.dev)
        self.assertFalse(bad)
        self.assertEqual(changed, 1)
        self.assertEqual(bytes(self.hw.mem), baseline)
        # baseline + the explicit backup + the one restore takes first, none overwritten
        self.assertEqual(len(O.list_backups()), 3)
        self.assertNotEqual(O.list_backups()[0]["path"], path)
        self.assertFalse(self.hw.violations)

    def test_macro_name_is_shown_as_text_not_markup(self):
        # a macro name from a config file someone else wrote: row titles are Pango markup, so
        # an unescaped name could put a clickable link (or broken markup) into the window
        name = '<a href="https://example.com/">click</a>'
        self.w.raw.setdefault("macros", {})[name] = {"events": ["tap a"]}
        self.w.refresh()
        spin()
        titles = []

        def walk(wd):
            if isinstance(wd, Adw.ActionRow):
                titles.append(wd.get_title())
            c = wd.get_first_child()
            while c:
                walk(c)
                c = c.get_next_sibling()
        walk(self.w)
        self.assertIn(GLib.markup_escape_text(name), titles)
        self.assertFalse([t for t in titles if "<" in t])
        del self.w.raw["macros"][name]

    def test_restore_refuses_a_bad_backup(self):
        import json
        from m913ctl import ops as O
        with gui.D.Mouse(self.w.dev["node"]) as m:
            b = O.full_backup(m, self.w.dev, self.w.sensor)
        b["sensor"] = 0  # a backup from a PMW3325 mouse
        b["sha256"] = O._digest(b)
        path = Path(self.tmp.name, "other.json")
        path.write_text(json.dumps(b))
        shown = []

        def present(dlg, parent):
            shown.append((dlg.get_heading(), dlg.get_body()))

        n = len(self.hw.writes())
        with mock.patch.object(Adw.AlertDialog, "present", present):
            self.w.confirm_restore(str(path), "other.json")
            spin()
        self.assertEqual(shown[0][0], "Not restoring this backup")
        self.assertIn("PMW3325", shown[0][1])
        self.assertEqual(len(self.hw.writes()), n)

    def rows(self):
        out = []

        def walk(wd):
            if isinstance(wd, Adw.ActionRow):
                out.append((wd.get_title(), wd.get_subtitle() or ""))
            c = wd.get_first_child()
            while c:
                walk(c)
                c = c.get_next_sibling()
        walk(self.w)
        return out

    def test_refuses_a_config_of_the_wrong_type(self):
        # bug 26: these ended in a traceback while the window was built
        import contextlib
        import io
        for text, want in [("macros = 5\n", "[macros.<name>] tables expected"),
                           ("[buttons]\nbutton_1 = 5\n", "buttons.button_1 must be a string"),
                           ('led = "x"\n', "[led] takes mode"),
                           ("[macros.m]\nevents = 5\n", "macros.m.events must be a list"),
                           ('report_rate = "x"\n', "report_rate must be one of")]:
            with self.subTest(text=text):
                self.cfg.write_text(text)
                err = io.StringIO()
                with mock.patch.object(gui.os, "geteuid", lambda: 1000), \
                        mock.patch.object(gui.Adw, "Application", side_effect=AssertionError), \
                        contextlib.redirect_stderr(err):
                    self.assertEqual(gui.run(str(self.cfg)), 1)
                self.assertTrue(err.getvalue().startswith(f"m913ctl: {self.cfg}: "), err.getvalue())
                self.assertIn(want, err.getvalue())

    def test_odd_values_open_with_the_banner(self):
        # right types, values the mouse can't take: the window shows them and says why
        self.w.raw["report_rate"] = 999                    # used to raise ValueError (rates.index)
        self.w.raw["led"] = {"mode": "static", "color": "#FF8800"}
        self.w.raw["buttons"]["button_99"] = "macro:nothing"   # an unknown button using a macro
        self.w.raw.setdefault("macros", {})["nothing"] = {"events": ["tap a"]}
        self.w.refresh()
        spin()
        self.assertTrue(self.w.banner.get_revealed())
        self.assertIn("report_rate", self.w.banner.get_title())
        self.assertIn(("Colour", "#ff8800"), self.rows())

    def test_control_characters_are_shown_escaped(self):
        # bug 27: an ESC sequence (or a C1 CSI, DEL, a newline) from a config file
        esc = "\x1b[31m"
        self.w.raw["buttons"]["button_1"] = f"{esc}red\x7f"
        self.w.raw.setdefault("macros", {})["m\x9b2J"] = {"events": [f"type {esc}x", "tap a\nb"]}
        self.w.refresh()
        spin()
        rows = self.rows()
        text = "".join(t + s for t, s in rows)
        self.assertFalse([c for c in text if ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f], rows)
        self.assertIn(("Side button 1", "\\x1b[31mred\\x7f"), rows)
        self.assertIn("m\\x9b2J", [t for t, _ in rows])
        self.assertIn("type \\x1b[31mx · tap a\\nb", [s for _, s in rows])
        self.assertIn("\\x", self.w.banner.get_title())       # check()'s error, escaped too
        del self.w.raw["macros"]["m\x9b2J"]

    def test_refuses_root(self):
        with mock.patch.object(gui.os, "geteuid", lambda: 0):
            self.assertEqual(gui.run(str(self.cfg)), 1)

    def test_read_mouse(self):
        self.hw.mem[0x54:0x5E] = P.field(0, 0, 255) + P.field(1) + P.field(255) + P.field(3)
        self.w.saved = self.w.raw
        self.w.read_mouse()
        spin(5, until=lambda: not self.w.busy)
        self.assertEqual(self.w.raw["led"], {"mode": "static", "color": "0000ff",
                                             "brightness": 10})
        # fake mouse has no command macros, so no [commands] survive the read
        self.assertNotIn("commands", self.w.raw)


if __name__ == "__main__":
    unittest.main()
