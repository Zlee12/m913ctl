"""The fail-closed checks: packets, values, backups, files, root and exec."""

import os
import stat
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from m913ctl import cli
from m913ctl import device as D
from m913ctl import model as M
from m913ctl import ops as O
from m913ctl import protocol as P
from m913ctl import safety
from tests.fakehid import PROTOCOL_FIELDS, FakeM913, factory_memory, fake_mouse, fld

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "config.toml"


def factory_backup(sensor=1):
    mem = factory_memory()
    regions = {0x0000: bytes(mem[0:0xA0]), 0x0100: bytes(mem[0x100:0x300])}
    for i in range(16):
        regions[0x300 + 0x180 * i] = bytes(mem[0x300 + 0x180 * i:0x320 + 0x180 * i])
    b = {"format": "m913ctl-backup", "version": 2, "created": "x", "pid": "fa07",
         "bcd": "1000" if sensor == 1 else "0000", "sensor": sensor,
         "regions": {f"{a:#06x}": d.hex() for a, d in sorted(regions.items())}}
    b["sha256"] = O._digest(b)
    return b


class PacketGuard(unittest.TestCase):
    def test_accepts_what_m913ctl_sends(self):
        for p in [P.packet(P.CMD_DRV_STATUS, 0, b"\x01"), P.packet(P.CMD_DRV_STATUS, 0, b"\x00"),
                  P.packet(P.CMD_BATTERY), *P.preamble_packets(),
                  *P.read_packets(0x0000, 0xA0), *P.read_packets(0x1A80, 0x80),
                  *P.write_packets(0x60, bytes(64), 8), P.packet(P.CMD_WRITE, 0x58, b"\x00\x55")]:
            safety.check_packet(p)

    def test_refuses_writes_outside_the_map(self):
        for addr, n in [(0x04, 2), (0x06, 2), (0x40, 4), (0x5E, 2), (0xA0, 1), (0x1B00, 1),
                        (0xFFF0, 10), (0x5A, 4),       # LED into speed
                        (0x11E, 4),                    # key slot 0 into slot 1
                        (0x47A, 10), (0x02, 4)]:       # macro slot 0 into 1; count into 0x04
            with self.assertRaises(safety.UnsafeWrite, msg=hex(addr)):
                safety.check_packet(P.packet(P.CMD_WRITE, addr, bytes(n)))

    def test_refuses_malformed_frames(self):
        good = bytearray(P.packet(P.CMD_WRITE, 0x60, bytes(4)))
        for mutate in [lambda p: p.__setitem__(16, p[16] ^ 1),      # checksum
                       lambda p: p.__setitem__(0, 0x09),            # report id
                       lambda p: p.__setitem__(2, 1),               # status
                       lambda p: p.__setitem__(5, 11),              # length > 10
                       lambda p: p.__setitem__(12, 7),              # data past len
                       lambda p: p.__setitem__(1, 0x09),            # unused command
                       lambda p: p.__setitem__(1, 0x0A)]:
            p = bytearray(good)
            mutate(p)
            p[16] = P.chk(p[:16]) if p[16] == good[16] else p[16]
            with self.assertRaises(safety.UnsafeWrite):
                safety.check_packet(bytes(p))
        with self.assertRaises(safety.UnsafeWrite):
            safety.check_packet(bytes(good[:16]))
        with self.assertRaises(safety.UnsafeWrite):   # handshake with other bytes
            safety.check_packet(P.packet(P.CMD_HANDSHAKE, 0, b"\x01\x02\x03\x04"))
        with self.assertRaises(safety.UnsafeWrite):   # read beyond mapped memory
            safety.check_packet(P.packet(P.CMD_READ, 0x1AFC, b"", 10))

    def test_regions_match_protocol_md(self):
        ours = sorted((r.start, r.size) for r in safety.REGIONS)
        self.assertEqual(ours, sorted(PROTOCOL_FIELDS))

    def test_transport_refuses_before_sending(self):
        hw = FakeM913()
        with fake_mouse(hw), D.Mouse("/dev/hidraw9") as m:
            n = len(hw.sent)
            for addr, data in [(0x04, b"\x00\x55"), (0x5A, bytes(4)), (0x2F0, bytes(0x20)),
                               (0x1B00, b"\x00")]:
                with self.assertRaises(D.Refused):
                    m.write(addr, data)
            with self.assertRaises(D.Refused):
                m.send(bytes(17))
            self.assertEqual(len(hw.sent), n)  # nothing went out
        self.assertFalse(hw.violations)

    def test_dry_run_refuses_writes_at_the_transport(self):
        hw = FakeM913()
        with fake_mouse(hw), D.Mouse("/dev/hidraw9", dry_run=True) as m:
            self.assertEqual(m.read(0, 2), fld(1))
            with self.assertRaises(D.Refused):
                m.write(0x00, fld(2))
            with self.assertRaises(D.Refused):
                m.send(P.packet(P.CMD_WRITE, 0x00, fld(2)))
        self.assertFalse(hw.writes())


class ValueGuard(unittest.TestCase):
    def test_encoder_output_is_checked(self):
        s = O.settings_from_raw(tomllib.loads(EXAMPLE.read_text()))[0]
        safety.check_writes(M.encode(s, 1), 1)
        # a bad value that slipped past validate() is still caught
        s["led"]["speed"] = 11
        with self.assertRaises(M.ConfigError):
            M.encode(s, 1)

    def test_field_values(self):
        bad = [
            (0x00, fld(3)), (0x00, b"\x01\x00"), (0x02, fld(0)), (0x02, fld(6)),
            (0x0C, fld(200, 200, 0)),                  # not a PMW3335 code
            (0x0C, fld(9, 9, 2)),                      # flag
            (0x0C, bytes(4)),                          # checksum
            (0x2C, bytes([1, 2, 3, 4])),
            (0x54, fld(1, 2, 3) + fld(4) + fld(255)),  # mode 4
            (0x54, fld(1, 2, 3) + fld(1) + fld(100)),  # brightness not a level
            (0x54, fld(1, 2, 3) + fld(1)),             # partial
            (0x58, fld(5)), (0x5C, fld(0)), (0x5C, fld(11)),
            (0x60, fld(3, 0, 0)), (0x60, fld(1, 1, 0)[:3] + b"\x00"),
            (0x100, M.keyslot_bytes([(0x81, 4, 0)])),            # key left down
            (0x100, M.keyslot_bytes([(0x81, 0xE8, 0), (0x41, 0xE8, 0)])),  # unknown usage
            (0x100, M.keyslot_bytes([(0x83, 4, 0), (0x43, 4, 0)])),        # unknown type
            (0x300, M.macro_bytes([(0x81, 4, 2), (0x41, 4, 20)])),         # delay 2
            (0x300, M.macro_bytes([(0x82, 0xCD, 20), (0x42, 0xCD, 20)])),  # media in macro
            (0x300, M.macro_bytes([(0x81, 4, 20)])),                       # left pressed
            (0x300, M.macro_bytes([(0x81, 4, 20), (0x41, 4, 20)])[:-3]),   # no tail
        ]
        for addr, data in bad:
            self.assertTrue(safety.field_problems(addr, data, 1), f"{addr:#x} {data.hex()}")
        good = [(0x00, fld(8)), (0x02, fld(1)), (0x0C, fld(9, 18, 0)), (0x58, fld(0)),
                (0x54, fld(1, 2, 3) + fld(3) + fld(230)), (0x5C, fld(10)), (0x9C, fld(9, 0, 0)),
                (0x100, M.keyslot_bytes([(0x81, 4, 0), (0x41, 4, 0)])),
                (0x300, M.macro_bytes([(0x81, 4, 3), (0x41, 4, 0xFFFF)]))]
        for addr, data in good:
            self.assertEqual(safety.field_problems(addr, data, 1), [], f"{addr:#x}")
        # PMW3325 high range needs flag 1 on both axes' codes
        self.assertEqual(safety.field_problems(0x0C, fld(69, 69, 1), 0), [])
        self.assertTrue(safety.field_problems(0x0C, fld(9, 9, 0), None))  # sensor unknown

    def test_record_must_come_with_its_slot(self):
        w = [M.Write("button_1", 0x60, fld(5, 0, 0))]
        with self.assertRaises(safety.UnsafeWrite):
            safety.check_writes(w, 1)
        w.append(M.Write("k", 0x100, M.keyslot_bytes([(0x81, 4, 0), (0x41, 4, 0)])))
        safety.check_writes(w, 1)

    def test_image_check(self):
        mem = M.Mem({0: bytes(factory_memory()[0:0x2000])})
        self.assertEqual(safety.check_image(mem, 1), [])
        mem.put(0x60, fld(6, 2, 1))   # button_1 -> macro slot 2, which holds 0xff
        self.assertTrue(any("macro" in p for p in safety.check_image(mem, 1)))
        mem.put(0x60, fld(0x0B, 0xAD, 0))
        self.assertTrue(any("button_1" in p for p in safety.check_image(mem, 1)))
        # unused DPI levels and unreferenced slots are not interpreted
        mem.put(0x60, fld(0, 0, 0))
        mem.put(0x02, fld(1))
        mem.put(0x10, b"\xff" * 16)
        mem.put(0x100, b"\xff" * 0x200)
        self.assertEqual(safety.check_image(mem, 1), [])


class Backups(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_factory_backup_loads(self):
        b = O.parse_backup(factory_backup())
        self.assertEqual((b.sensor, b.bcd, b.pid, b.version), (1, 0x1000, 0xFA07, 2))
        self.assertEqual(O.restore_check(b, 1), [])

    def test_damaged_or_edited_backups_are_refused(self):
        def edit(f):
            b = factory_backup()
            f(b)
            return b
        cases = {
            "checksum": edit(lambda b: b["regions"].__setitem__("0x0000", "00" * 0xA0)),
            "not a backup": {"format": "x"},
            "version": edit(lambda b: b.__setitem__("version", 9)),
            "wrapping address": edit(lambda b: (b["regions"].__setitem__("0x10054", "00"),)),
            "extra region": edit(lambda b: b["regions"].__setitem__("0x0040", "00")),
            "missing region": edit(lambda b: b["regions"].pop("0x0300")),
            "short settings": edit(lambda b: b["regions"].__setitem__("0x0000", "00")),
            "long macro": edit(lambda b: b["regions"].__setitem__("0x0300", "00" * 0x181)),
            "bad hex": edit(lambda b: b["regions"].__setitem__("0x0300", "zz" * 0x20)),
            "sensor": edit(lambda b: b.__setitem__("sensor", "PMW")),
            "bcd": edit(lambda b: b.__setitem__("bcd", 4096)),
        }
        for why, b in cases.items():
            if why not in ("checksum", "not a backup", "version"):
                b["sha256"] = O._digest(b)  # even with a matching checksum
            with self.assertRaises(O.OpsError, msg=why):
                O.parse_backup(b)

    def test_version_1_still_loads(self):
        b = factory_backup()
        b["version"] = 1
        del b["sha256"]
        p = O.parse_backup(b)
        self.assertTrue(p.notes)

    def test_restore_check(self):
        b = O.parse_backup(factory_backup(sensor=1))
        self.assertTrue(any("PMW3325" in p for p in O.restore_check(b, 0)))
        raw = factory_backup()
        settings = bytearray(bytes.fromhex(raw["regions"]["0x0000"]))
        settings[0x60:0x64] = fld(0x0B, 0xAD, 0)
        raw["regions"]["0x0000"] = settings.hex()
        raw["sha256"] = O._digest(raw)
        self.assertTrue(O.restore_check(O.parse_backup(raw), 1))

    def test_save_is_private_atomic_and_never_overwrites(self):
        old = os.umask(0)
        try:
            p = O.save_backup(factory_backup())
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(O.state_dir()).st_mode), 0o700)
        # same second: a new name, the first file untouched
        before = Path(p).read_bytes()
        p2 = O.save_backup(factory_backup())
        self.assertNotEqual(p, p2)
        self.assertEqual(Path(p).read_bytes(), before)
        self.assertEqual([b["path"] for b in O.list_backups()], [p, p2])
        with self.assertRaises(O.OpsError):
            O.save_backup(factory_backup(), p)
        self.assertEqual(Path(p).read_bytes(), before)
        # no temp files left behind
        self.assertEqual(sorted(os.listdir(O.state_dir())), sorted([Path(p).name, Path(p2).name]))
        self.assertEqual(O.load_backup(p).regions, O.parse_backup(factory_backup()).regions)

    def test_save_refuses_an_invalid_backup(self):
        b = factory_backup()
        b["regions"]["0x0300"] = "00"
        with self.assertRaises(O.OpsError):
            O.save_backup(b)
        self.assertFalse(os.path.exists(O.state_dir()) and os.listdir(O.state_dir()))

    def test_refuses_to_overwrite_through_a_symlink(self):
        target = Path(self.tmp.name, "precious")
        target.write_text("keep me")
        link = Path(self.tmp.name, "b.json")
        link.symlink_to(target)
        with self.assertRaises(O.OpsError):
            O.save_backup(factory_backup(), str(link))
        self.assertEqual(target.read_text(), "keep me")

    def test_list_ignores_symlinks_and_other_names(self):
        d = O.ensure_state_dir()
        p = O.save_backup(factory_backup())
        Path(d, "backup-x.json").write_text("{}")
        Path(d, "notes.txt").write_text("")
        os.symlink(p, os.path.join(d, "backup-20000101-000000.json"))
        self.assertEqual([b["path"] for b in O.list_backups()], [p])

    def test_load_refuses_fifo_and_huge_files(self):
        fifo = os.path.join(self.tmp.name, "fifo.json")
        os.mkfifo(fifo)
        with self.assertRaises(O.OpsError):
            O.load_backup(fifo)          # and does not hang
        big = Path(self.tmp.name, "big.json")
        big.write_text(" " * (O.MAX_FILE + 1))
        with self.assertRaises(O.OpsError):
            O.load_backup(str(big))
        with self.assertRaises(O.OpsError):
            O.load_raw(fifo)

    def test_load_refuses_deeply_nested_files_cleanly(self):
        # json and tomllib raise RecursionError (not their own error) on thousands of nested
        # brackets; a file under the 1 MiB limit can hold them. It must be a plain refusal,
        # for the command line (no traceback) and for the windows that catch OpsError.
        deep = Path(self.tmp.name, "deep.json")
        deep.write_text("[" * 100_000 + "]" * 100_000)
        with self.assertRaisesRegex(O.OpsError, "not a backup"):
            O.load_backup(str(deep))
        for name, text in (("arrays.toml", "a = " + "[" * 100_000 + "]" * 100_000 + "\n"),
                           ("tables.toml", "a = " + "{b=" * 50_000 + "1" + "}" * 50_000 + "\n")):
            p = Path(self.tmp.name, name)
            p.write_text(text)
            with self.assertRaises(O.OpsError):   # RecursionError, or a newer tomllib's own limit
                O.load_raw(str(p))
        with mock.patch("sys.argv", ["m913ctl", "restore", "-n", str(deep)]), \
                mock.patch.object(D, "find", return_value=[]), \
                self.assertRaises(SystemExit) as e:
            cli.main()
        self.assertNotEqual(e.exception.code, 0)

    def test_state_dir_of_someone_else_is_refused(self):
        os.makedirs(O.state_dir())
        st = os.stat(O.state_dir())
        other = os.stat_result((st.st_mode, 0, 0, 0, os.geteuid() + 1, 0, 0, 0, 0, 0))
        with mock.patch.object(O.os, "stat", lambda p: other):
            with self.assertRaises(O.OpsError):
                O.ensure_state_dir()


class Configs(unittest.TestCase):
    def test_save_keeps_symlink_and_mode(self):
        with tempfile.TemporaryDirectory() as t:
            real = Path(t, "dotfiles", "m913.toml")
            real.parent.mkdir()
            real.write_text("report_rate = 500\n")
            real.chmod(0o640)
            link = Path(t, "config.toml")
            link.symlink_to(real)
            O.save_raw(link, {"report_rate": 1000})
            self.assertTrue(link.is_symlink())
            self.assertEqual(tomllib.loads(real.read_text()), {"report_rate": 1000})
            self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o640)
            O.save_raw(Path(t, "new.toml"), {"report_rate": 250})
            self.assertEqual(stat.S_IMODE(Path(t, "new.toml").stat().st_mode), 0o600)
            self.assertEqual(sorted(os.listdir(t)), ["config.toml", "dotfiles", "new.toml"])

    def test_save_refuses_what_would_not_read_back(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t, "c.toml")
            for raw in [{"led": {"mode": {"nested": 1}}}, {"buttons": {"a b": object()}}]:
                with self.assertRaises(O.OpsError):
                    O.save_raw(p, raw)
            self.assertFalse(p.exists())

    def test_odd_macro_names_are_quoted_in_toml(self):
        text = M.to_toml({"macros": {'x]\n[evil': {"events": ["tap a"]}}})
        self.assertEqual(list(tomllib.loads(text)["macros"]), ['x]\n[evil'])
        with self.assertRaises(M.ConfigError):
            M.validate(tomllib.loads(text))

    def test_types_are_checked(self):
        for bad in ["report_rate = true", "report_rate = 1000.0", '[led]\nbrightness = true',
                    '[led]\nspeed = false', '[led]\nmode = ["static"]', '[led]\ncolor = "ff 00 0"',
                    '[led]\ncolor = "##ff0000"', '[macros."é"]\nevents = ["tap a"]',
                    '[buttons]\nbutton_1 = "fire:２:50"', '[buttons]\nbutton_1 = 3']:
            with self.assertRaises(M.ConfigError, msg=bad):
                M.validate(tomllib.loads(bad))


class NoExecution(unittest.TestCase):
    """Macros and typed commands become key events on the mouse; m913ctl
    never runs anything, whatever a config or macro says."""

    def test_nothing_is_executed(self):
        evil = {"commands": {"button_1": "$(touch /tmp/pwned)", "button_2": "`id`;rm -rf ~"},
                "macros": {"m": {"events": ["type $(reboot)", "tap enter"]}},
                "buttons": {"button_3": "macro:m"}}

        def boom(*a, **kw):
            raise AssertionError("tried to execute something")

        with mock.patch.object(subprocess, "Popen", boom), mock.patch.object(os, "system", boom), \
                mock.patch.object(os, "execvp", boom), mock.patch.object(os, "posix_spawn", boom):
            s, cmds = O.settings_from_raw(evil)
            writes = M.encode(s, 1)
        self.assertEqual(cmds["button_1"], "$(touch /tmp/pwned)")
        # all of it is key events in macro slots
        for w in writes:
            self.assertIn(safety.region_of(w.addr, len(w.data)).name.split(" ")[0],
                          ("macro", "buttons"))
        self.assertFalse(os.path.exists("/tmp/pwned"))

    def test_only_the_tui_editor_is_ever_started(self):
        # the one process the package starts is the TUI's $EDITOR
        hits = []
        for f in sorted((ROOT / "m913ctl").glob("*.py")):
            for n, line in enumerate(f.read_text().splitlines(), 1):
                if any(x in line for x in ("subprocess.", "os.system", "os.exec", "os.spawn",
                                           "os.popen", "eval(", "exec(", "pickle",
                                           "shell=True", "__import__")):
                    hits.append((f.name, line.strip()))
        self.assertEqual(hits, [("tui.py", "subprocess.run(shlex.split(ed) + [tmp])")])


class DeviceSelection(unittest.TestCase):
    def test_only_an_m913_node_is_accepted(self):
        hw = FakeM913()
        with fake_mouse(hw):
            for node in ("/dev/hidraw0", "/dev/sda", "/tmp/x"):
                with self.assertRaises(O.OpsError):
                    O.find_device(node)
            dev, sensor = O.find_device("/dev/hidraw9")
            self.assertEqual((dev["node"], sensor), ("/dev/hidraw9", 1))
        self.assertEqual(hw.sent, [])


class Root(unittest.TestCase):
    def test_cli_refuses_gui_as_root(self):
        with mock.patch.object(cli.os, "geteuid", lambda: 0), \
                mock.patch.dict("sys.modules", {"m913ctl.gui": None}):
            with self.assertRaises(SystemExit) as e, \
                    mock.patch("sys.stderr"):
                cli.main(["gui"])
        self.assertEqual(e.exception.code, 1)


class Packaging(unittest.TestCase):
    def test_udev_rule(self):
        rules = [ln for ln in (ROOT / "70-m913ctl.rules").read_text().splitlines()
                 if ln.strip() and not ln.startswith("#")]
        self.assertEqual(len(rules), 1)
        r = rules[0]
        self.assertIn('SUBSYSTEM=="hidraw"', r)
        self.assertIn('ATTRS{idVendor}=="25a7"', r)
        self.assertIn('ATTRS{idProduct}=="fa07|fa08"', r)
        self.assertIn('TAG+="uaccess"', r)
        for word in ("MODE", "GROUP", "OWNER", "RUN", "PROGRAM", "0666"):
            self.assertNotIn(word, r)
        # 70-*: uaccess must be tagged before 73-seat-late.rules applies it
        self.assertLess(int("70"), 73)
        self.assertEqual((ROOT / "70-m913ctl.rules").read_text(), cli.UDEV_RULE)

    def test_desktop_file(self):
        lines = dict(ln.split("=", 1) for ln in (ROOT / "m913ctl.desktop").read_text()
                     .splitlines() if "=" in ln)
        self.assertEqual(lines["Exec"], "m913ctl gui")
        self.assertEqual(lines["Type"], "Application")
        self.assertEqual(lines["Terminal"], "false")
        self.assertEqual(lines["StartupWMClass"], "io.github.m913ctl")
        self.assertNotIn("sudo", lines["Exec"] + lines.get("TryExec", ""))
        self.assertNotIn("pkexec", lines["Exec"])

    def test_versions_agree(self):
        import m913ctl
        for pkgbuild in (ROOT / "PKGBUILD", ROOT / "packaging" / "aur" / "PKGBUILD"):
            pkgver = next(ln.split("=")[1] for ln in pkgbuild.read_text().splitlines()
                          if ln.startswith("pkgver="))
            self.assertEqual(pkgver, m913ctl.__version__, pkgbuild)
        changelog = (ROOT / "CHANGELOG.md").read_text()
        self.assertIn(f"## {m913ctl.__version__}", changelog)

    def test_licence_is_consistent(self):
        text = (ROOT / "LICENSE").read_text()
        self.assertIn("GNU GENERAL PUBLIC LICENSE", text)
        self.assertIn("Version 3, 29 June 2007", text)
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertEqual(pyproject["project"]["license"], "GPL-3.0-or-later")
        for pkgbuild in (ROOT / "PKGBUILD", ROOT / "packaging" / "aur" / "PKGBUILD"):
            self.assertIn("license=('GPL-3.0-or-later')", pkgbuild.read_text())

    def test_aur_recipe_is_verified(self):
        text = (ROOT / "packaging" / "aur" / "PKGBUILD").read_text()
        sums = [ln for ln in text.splitlines() if ln.startswith("sha256sums=")]
        self.assertEqual(len(sums), 1)
        self.assertNotIn("SKIP", sums[0])
        self.assertRegex(sums[0], r"^sha256sums=\('[0-9a-f]{64}'\)$")
        self.assertIn("archive/refs/tags/v$pkgver.tar.gz", text)


if __name__ == "__main__":
    unittest.main()
