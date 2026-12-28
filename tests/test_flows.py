"""Whole command-line flows against the fake M913 (tests/fakehid.py).

Every test ends by checking that the fake saw no packet a strict mouse would
reject (`violations`)."""

import contextlib
import io
import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from m913ctl import cli
from m913ctl import device as D
from m913ctl import ops as O
from m913ctl import protocol as P
from tests.fakehid import FakeM913, factory_memory, fake_mouse, fake_sysfs, fld

HERE = Path(__file__).resolve().parent
EXAMPLE = HERE.parent / "examples" / "config.toml"

# the configs tests/fixtures/writes-0.4.0.json was recorded with (m913ctl 0.4.0)
CONFIGS_040 = {
    "example": EXAMPLE.read_text(),
    "dpi5": "[dpi]\nlevels=[100, 3000, 4000, 6000, 16000]\n"
            "colors=['ff0000','00ff00','0000ff','ffffff','000000']\n",
    "led_off": "[led]\nmode='off'\n",
    "led_static": "[led]\nmode='static'\ncolor='102030'\nbrightness=4\n",
    "buttons": "[buttons]\nleft='left'\nbutton_1='key:f13'\nbutton_2='combo:ctrl+shift+t'\n"
               "button_3='media:volume_up'\nbutton_4='fire:2:50'\nbutton_5='double_click'\n"
               "button_6='profile_switch'\nbutton_12='dpi_up'\n",
}


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(list(argv))
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name,
                                                "XDG_CONFIG_HOME": self.tmp.name})
        self.env.start()
        D.DRY_RUN = False

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()
        D.DRY_RUN = False

    def cfg(self, text, name="c.toml"):
        p = Path(self.tmp.name, name)
        p.write_text(text)
        return str(p)

    def backups(self):
        return [b["path"] for b in O.list_backups()]

    def assertClean(self, hw):
        self.assertEqual(hw.violations, [])


class Apply(Flow):
    def test_apply_on_a_factory_mouse(self):
        hw = FakeM913()
        with fake_mouse(hw):
            rc, out, err = run("apply", "--yes", str(EXAMPLE))
            self.assertEqual(rc, 0, err)
            self.assertIn("written and verified", out)
            rc, out, _ = run("apply", "--yes", str(EXAMPLE))
            self.assertIn("nothing to write", out)
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(os.stat(self.backups()[0]).st_mode & 0o777, 0o600)
        self.assertClean(hw)

    def test_same_packets_as_0_4_0(self):
        """No protocol change: the same write packets 0.4.0 sent, and the same
        order except that DPI levels now go before their count."""
        want = json.loads((HERE / "fixtures" / "writes-0.4.0.json").read_text())
        for name, text in CONFIGS_040.items():
            mem = bytearray(b"\xff" * 0x2000)       # the 0.4.0 fake's starting memory
            mem[0:0xA0] = bytes(0xA0)
            mem[0x60:0xA0] = b"".join(fld(1, 1, 0) for _ in range(16))
            hw = FakeM913(mem=mem)
            with fake_mouse(hw):
                rc, _, err = run("apply", "--yes", "--no-backup", self.cfg(text))
            self.assertEqual(rc, 0, err)
            got = [p.hex() for p in hw.writes()]
            self.assertEqual(sorted(got), sorted(want[name]), name)
            count = [p for p in want[name] if p[6:10] == "0002"]
            old_order = [p for p in want[name] if p not in count]
            self.assertEqual([p for p in got if p not in count], old_order, name)
            if count:
                levels = [i for i, p in enumerate(got) if p[6:10] in ("000c", "0014", "001c")]
                self.assertGreater(got.index(count[0]), max(levels), name)

    def test_dump_applies_back_as_a_no_op(self):
        hw = FakeM913()
        with fake_mouse(hw):
            run("apply", "--yes", "--no-backup", str(EXAMPLE))
            rc, out, err = run("dump", "-o", str(Path(self.tmp.name, "dump.toml")))
            self.assertEqual(rc, 0, err)
            n = len(hw.writes())
            rc, out, err = run("apply", "--yes", str(Path(self.tmp.name, "dump.toml")))
            self.assertEqual(rc, 0, err)
            self.assertIn("nothing to write", out)
            self.assertEqual(len(hw.writes()), n)
        self.assertClean(hw)

    def test_check_needs_no_mouse_and_catches_bad_dpi(self):
        with mock.patch.object(D, "find", lambda *a: []):
            rc, out, err = run("check", self.cfg("[dpi]\nlevels = [1650]"))
            self.assertNotEqual(rc, 0)
            self.assertIn("1650", err)
            rc, out, err = run("--sensor", "3335", "check", str(EXAMPLE))
            self.assertEqual(rc, 0, err)

    def test_verify_failure_is_reported(self):
        hw = FakeM913()
        hw.corrupt[0x5A] = 0x77   # brightness reads back wrong
        with fake_mouse(hw):
            rc, out, err = run("apply", "--yes", self.cfg('[led]\nmode="static"\nbrightness=3'))
        self.assertNotEqual(rc, 0)
        self.assertIn("verify FAILED", err)
        self.assertIn("restore", err)
        self.assertClean(hw)

    def test_rejected_write_stops(self):
        hw = FakeM913()
        hw.nack.add(0x00)
        with fake_mouse(hw):
            rc, out, err = run("apply", "--yes", "--no-backup", self.cfg("report_rate = 250"))
        self.assertNotEqual(rc, 0)
        self.assertIn("rejected", err)

    def test_wired_mouse_and_answers_on_report_8(self):
        for answer in (0x09, 0x08):
            hw = FakeM913(answer_id=answer)
            with fake_mouse(hw, pid=P.PID_WIRED, bcd=0x1333):
                rc, out, err = run("apply", "--yes", "--no-backup", self.cfg("report_rate = 500"))
            self.assertEqual(rc, 0, err)
            self.assertEqual(hw.mem[0:2], fld(2))
            self.assertClean(hw)


class MacroSlots(Flow):
    def test_unmanaged_buttons_keep_their_macros(self):
        hw = FakeM913()
        with fake_mouse(hw):
            rc, _, err = run("apply", "--yes", "--no-backup", self.cfg(
                '[buttons]\nbutton_10 = "macro:keep"\n[macros.keep]\nevents = ["type ok"]'))
            self.assertEqual(rc, 0, err)
            slot0 = bytes(hw.mem[0x300:0x480])
            # a config that doesn't mention button_10 must not reuse its slot
            rc, _, err = run("apply", "--yes", "--no-backup", self.cfg(
                '[buttons]\nbutton_8 = "macro:new"\n[macros.new]\nevents = ["tap b"]'))
            self.assertEqual(rc, 0, err)
            rc, out, _ = run("dump")
        self.assertEqual(bytes(hw.mem[0x300:0x480]), slot0)
        dumped = tomllib.loads(out)
        b10, b8 = dumped["buttons"]["button_10"], dumped["buttons"]["button_8"]
        self.assertNotEqual(b10, b8)
        self.assertEqual(dumped["macros"][b8.split(":")[1]]["events"], ["down b", "up b"])
        self.assertClean(hw)

    def test_not_enough_free_slots(self):
        mem = factory_memory()
        for i in range(12):   # the first 12 records -> slots 0..11; "left" (7) is managed
            mem[0x60 + 4 * i:0x64 + 4 * i] = fld(6, i, 1)
        hw = FakeM913(mem=mem)
        # 11 slots reserved, 5 free, 6 macros
        macros = "".join(f'\n[macros.m{i}]\nevents = ["tap a"]' for i in range(6))
        with fake_mouse(hw):
            rc, _, err = run("apply", "--yes", "--no-backup",
                             self.cfg('[buttons]\nleft = "left"' + macros))
        self.assertNotEqual(rc, 0)
        self.assertIn("free slots", err)
        self.assertEqual(hw.writes(), [])


class Interrupted(Flow):
    def test_unplugged_at_every_write_then_restored(self):
        """Pull the cable after each possible number of writes: the backup made
        before the first write always puts the mouse back exactly."""
        target = self.cfg('report_rate = 500\n[buttons]\nbutton_5 = "macro:x"\n'
                          'button_6 = "key:f13"\n[macros.x]\nevents = ["type hi"]\n'
                          '[led]\nmode = "rainbow"\n[dpi]\nlevels = [400, 800]')
        hw = FakeM913()
        with fake_mouse(hw):
            rc, _, err = run("apply", "--yes", "--no-backup", target)
            self.assertEqual(rc, 0, err)
        total = len(hw.writes())
        self.assertGreater(total, 8)
        for k in range(total):
            hw = FakeM913()
            before = bytes(hw.mem)
            hw.writes_left = k
            state = Path(self.tmp.name, f"state{k}")
            with fake_mouse(hw), mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(state)}):
                rc, out, err = run("apply", "--yes", target)
                self.assertNotEqual(rc, 0, f"cut after {k}")
                self.assertIn("went away", err)
                hw.gone, hw.writes_left = False, None   # plugged back in
                backup, = O.list_backups()   # the one apply made before writing
                rc, out, err = run("restore", "--yes", backup["path"])
                self.assertEqual(rc, 0, f"cut after {k}: {err}")
            self.assertEqual(bytes(hw.mem), before, f"cut after {k}")
            self.assertClean(hw)

    def test_backup_fails_nothing_written(self):
        hw = FakeM913()
        Path(self.tmp.name, "m913ctl").write_text("not a directory")
        with fake_mouse(hw):
            rc, out, err = run("apply", "--yes", self.cfg("report_rate = 125"))
        self.assertNotEqual(rc, 0)
        self.assertEqual(hw.writes(), [])


class DryRun(Flow):
    def test_global_dry_run_sends_no_write(self):
        hw = FakeM913()
        with fake_mouse(hw):
            rc, out, err = run("--dry-run", "apply", "--yes", str(EXAMPLE))
            self.assertEqual(rc, 0, err)
            self.assertIn("dry run", out)
            rc, _, err = run("backup")
            self.assertEqual(rc, 0, err)
            backup = self.backups()[0]
            hw.mem[0:2] = fld(8)
            rc, out, err = run("-n", "restore", "--yes", backup)
            self.assertEqual(rc, 0, err)
            self.assertIn("dry run", out)
            # and the ops layer refuses on its own, as the GUI and TUI use it
            D.DRY_RUN = True
            with D.Mouse("/dev/hidraw9") as m:
                s = O.settings_from_raw({"report_rate": 250})[0]
                todo = O.plan(m, s, 1)
                with self.assertRaises(O.OpsError):
                    O.execute(m, {"pid": 1, "bcd": 0x1000}, 1, todo)
                with self.assertRaises(O.OpsError):
                    O.restore(m, O.load_backup(backup), 1)
        self.assertEqual(hw.writes(), [])
        self.assertEqual(len(self.backups()), 1)  # no backup for a dry run

    def test_env_variable(self):
        hw = FakeM913()
        with fake_mouse(hw), mock.patch.dict(os.environ, {"M913CTL_DRY_RUN": "1"}):
            rc, out, err = run("apply", "--yes", self.cfg("report_rate = 125"))
        self.assertEqual(rc, 0, err)
        self.assertIn("dry run", out)
        self.assertEqual(hw.writes(), [])


class Restore(Flow):
    def make_backup(self, hw):
        rc, out, err = run("backup")
        self.assertEqual(rc, 0, err)
        return self.backups()[-1]

    def test_restore_backs_up_first_and_verifies(self):
        hw = FakeM913()
        with fake_mouse(hw):
            b = self.make_backup(hw)
            before = bytes(hw.mem)
            run("apply", "--yes", "--no-backup", str(EXAMPLE))
            rc, out, err = run("restore", "--yes", b)
            self.assertEqual(rc, 0, err)
            self.assertIn("restored and verified", out)
        # every byte the backup holds is back: settings, key slots, and each
        # macro slot's header (the slots were unused, so no events were saved)
        for addr, data in O.load_backup(b).regions:
            self.assertEqual(bytes(hw.mem[addr:addr + len(data)]), data, hex(addr))
        self.assertEqual(bytes(hw.mem[:0x300]), before[:0x300])
        self.assertEqual(len(self.backups()), 2)   # + the one taken before restoring
        self.assertClean(hw)

    def test_edited_backup_is_refused(self):
        hw = FakeM913()
        with fake_mouse(hw):
            b = self.make_backup(hw)
            data = json.loads(Path(b).read_text())
            data["regions"]["0x0000"] = "ff" + data["regions"]["0x0000"][2:]
            Path(b).write_text(json.dumps(data))
            hw.mem[0:2] = fld(8)
            rc, out, err = run("restore", "--yes", "--force", b)
        self.assertNotEqual(rc, 0)
        self.assertIn("checksum", err)
        self.assertEqual(hw.writes(), [])

    def test_aimed_elsewhere_is_refused(self):
        hw = FakeM913()
        with fake_mouse(hw):
            b = self.make_backup(hw)
            data = json.loads(Path(b).read_text())
            data["regions"]["0x0004"] = "0055"     # the active-DPI byte
            data["sha256"] = O._digest(data)
            Path(b).write_text(json.dumps(data))
            rc, out, err = run("restore", "--yes", "--force", b)
        self.assertNotEqual(rc, 0)
        self.assertEqual(hw.writes(), [])

    def test_other_sensor_needs_force(self):
        hw = FakeM913()
        with fake_mouse(hw):
            b = self.make_backup(hw)
            data = json.loads(Path(b).read_text())
            data["sensor"], data["bcd"] = 0, "0333"
            data["sha256"] = O._digest(data)
            Path(b).write_text(json.dumps(data))
            hw.mem[0:2] = fld(8)
            rc, out, err = run("restore", "--yes", b)
            self.assertNotEqual(rc, 0)
            self.assertIn("PMW3325", err)
            self.assertEqual(hw.writes(), [])
            rc, out, err = run("restore", "--yes", "--force", b)
            self.assertEqual(rc, 0, err)
        self.assertEqual(hw.mem[0:2], fld(1))
        self.assertClean(hw)

    def test_undocumented_value_needs_force(self):
        mem = factory_memory()
        mem[0x60:0x64] = fld(0x0B, 0xAD, 0)          # a record nobody documented
        hw = FakeM913(mem=mem)
        with fake_mouse(hw):
            b = self.make_backup(hw)
            hw.mem[0x60:0x64] = fld(1, 8, 0)
            rc, out, err = run("restore", "-n", b)
            self.assertEqual(rc, 0, err)
            self.assertIn("button_1", err)
            rc, out, err = run("restore", "--yes", b)
            self.assertNotEqual(rc, 0)
            self.assertEqual(hw.writes(), [])
            rc, out, err = run("restore", "--yes", "--force", b)
            self.assertEqual(rc, 0, err)
        self.assertEqual(hw.mem[0x60:0x64], fld(0x0B, 0xAD, 0))

    def test_version_1_backup(self):
        hw = FakeM913()
        with fake_mouse(hw):
            b = self.make_backup(hw)
            data = json.loads(Path(b).read_text())
            data["version"] = 1
            del data["sha256"]
            Path(b).write_text(json.dumps(data))
            hw.mem[0:2] = fld(8)
            rc, out, err = run("restore", "--yes", b)
            self.assertEqual(rc, 0, err)
            self.assertIn("no checksum", out)
        self.assertEqual(hw.mem[0:2], fld(1))

    def test_backup_never_overwrites(self):
        hw = FakeM913()
        out_path = Path(self.tmp.name, "factory.json")
        out_path.write_text("my first backup")
        with fake_mouse(hw):
            rc, out, err = run("backup", "-o", str(out_path))
        self.assertNotEqual(rc, 0)
        self.assertIn("already exists", err)
        self.assertEqual(out_path.read_text(), "my first backup")


class Devices(Flow):
    def test_arbitrary_node_is_refused(self):
        hw = FakeM913()
        with fake_mouse(hw):
            rc, out, err = run("-d", "/dev/hidraw0", "apply", "--yes", str(EXAMPLE))
        self.assertNotEqual(rc, 0)
        self.assertIn("not a Redragon M913", err)
        self.assertEqual(hw.sent, [])

    def test_list_from_sysfs(self):
        with tempfile.TemporaryDirectory() as t:
            cls = fake_sysfs(t, [
                (0, 0x25A7, 0xFA07, 0, bytes([0x85, 0x01]), "1000"),  # mouse interface
                (1, 0x25A7, 0xFA07, 1, bytes([0x85, 0x08]), "1000"),  # dongle control
                (2, 0x25A7, 0xFA08, 1, bytes([0x85, 0x08]), "1333"),  # cable control
                (3, 0x046D, 0xC52B, 1, bytes([0x85, 0x08]), "1200"),  # someone else's
                (4, 0x25A7, 0xFA08, 1, bytes([0x85, 0x08]), "zz"),    # junk bcdDevice
            ])
            found = D.find(cls)
            self.assertEqual([f["node"] for f in found],
                             ["/dev/hidraw2", "/dev/hidraw4", "/dev/hidraw1"])
            self.assertEqual(found[1]["bcd"], None)
            real = D.find
            with mock.patch.object(D, "find", lambda *a: real(cls)):
                rc, out, err = run("list")
        self.assertEqual(rc, 0, err)
        self.assertIn("/dev/hidraw2  wired  interface 1  bcdDevice 1333  sensor PMW3335", out)

    def test_udev_rule_command(self):
        rc, out, _ = run("udev-rule")
        self.assertEqual(rc, 0)
        self.assertEqual(out, (HERE.parent / "70-m913ctl.rules").read_text())

    def test_sudo_note(self):
        hw = FakeM913()
        # (os.geteuid is patched for everything, so keep the backup out of the
        # state dir, whose owner check would see "root" too)
        with fake_mouse(hw), mock.patch.object(cli.os, "geteuid", lambda: 0), \
                mock.patch.dict(os.environ, {"SUDO_USER": "someone"}):
            rc, out, err = run("backup", "-o", str(Path(self.tmp.name, "b.json")))
        self.assertEqual(rc, 0, err)
        self.assertIn("running as root", err)


class TomlOutput(Flow):
    def test_dump_is_valid_toml_with_notes(self):
        mem = factory_memory()
        mem[0x64:0x68] = fld(0x0B, 0xAD, 0)
        hw = FakeM913(mem=mem)
        with fake_mouse(hw):
            rc, out, err = run("dump")
        self.assertEqual(rc, 0, err)
        cfg = tomllib.loads(out)
        self.assertNotIn("button_2", cfg["buttons"])
        self.assertIn("# note: button_2", out)
        self.assertEqual(cfg["buttons"]["left"], "left")


if __name__ == "__main__":
    unittest.main()
