"""Every encoder and decoder against PROTOCOL.md, table by table.

The expected bytes here are typed in from PROTOCOL.md, not computed with the
code under test, so a change to the wire format has to change this file too.
"""

import tomllib
import unittest
from pathlib import Path

from m913ctl import dpi as dpimod
from m913ctl import keys as K
from m913ctl import model as M
from m913ctl import ops as O
from m913ctl import protocol as P
from m913ctl import safety

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "config.toml"


def example_settings():
    return O.settings_from_raw(tomllib.loads(EXAMPLE.read_text()))[0]


def chk(b):
    return (0x55 - sum(b)) & 0xFF


def fld(*b):
    return bytes(b) + bytes([chk(b)])


def settings(text):
    return M.validate(tomllib.loads(text))


def writes(text, sensor=1):
    return {w.label: w for w in M.encode(settings(text), sensor)}


def blank_mem():
    """Memory where every button is a valid "disabled" record."""
    mem = M.Mem()
    mem.put(0, bytes(0x2000))
    for i in range(P.N_BUTTONS):
        mem.put(P.ADDR_BUTTONS + 4 * i, fld(0, 0, 0))
    return mem


def decode_after(text, sensor=1):
    mem = blank_mem()
    for w in M.encode(settings(text), sensor):
        mem.put(w.addr, w.data)
    macros = {i: mem.get(P.ADDR_MACRO + P.MACRO_SIZE * i, P.MACRO_SIZE)
              for i in M.macro_slots_used(mem)}
    return M.decode(mem, sensor, macros)


class Transport(unittest.TestCase):
    """PROTOCOL.md "Transport"."""

    def test_ids(self):
        self.assertEqual((P.VID, P.PID_WIRELESS, P.PID_WIRED), (0x25A7, 0xFA07, 0xFA08))
        self.assertEqual((P.REPORT_ID, P.PACKET_LEN), (0x08, 17))
        self.assertIn(0x09, P.ANSWER_IDS)

    def test_packet_layout(self):
        # 08 cmd status addr_hi addr_lo len data[10] chk
        p = P.packet(0x07, 0x1234, b"\x01\x02\x03")
        self.assertEqual(p[:9], bytes([0x08, 0x07, 0x00, 0x12, 0x34, 0x03, 1, 2, 3]))
        self.assertEqual(p[9:16], bytes(7))
        self.assertEqual(p[16], chk(p[:16]))
        self.assertEqual(sum(p) & 0xFF, 0x55)

    def test_read_request_carries_length_not_data(self):
        p = P.read_packets(0x300, 25)
        self.assertEqual([(q[3] << 8 | q[4], q[5]) for q in p],
                         [(0x300, 10), (0x30A, 10), (0x314, 5)])
        self.assertTrue(all(not any(q[6:16]) for q in p))

    def test_write_chunks_at_most_10(self):
        p = P.write_packets(0x100, bytes(range(23)))
        self.assertEqual([(q[4], q[5]) for q in p], [(0x00, 10), (0x0A, 10), (0x14, 3)])
        self.assertEqual(p[2][6:9], bytes([20, 21, 22]))

    def test_packet_refuses_what_would_wrap(self):
        for bad in [dict(cmd=7, addr=0x10054, data=b"\0"), dict(cmd=7, addr=-1, data=b"\0"),
                    dict(cmd=7, addr=0, data=bytes(11)), dict(cmd=8, addr=0, length=11),
                    dict(cmd=0x107, addr=0)]:
            with self.assertRaises(ValueError, msg=bad):
                P.packet(**bad)

    def test_answers(self):
        # input report 9, same layout; also tolerate an echo of report 8
        for rid in (0x09, 0x08):
            a = bytearray(P.packet(P.CMD_READ, 0x60, bytes(range(10))))
            a[0] = rid
            self.assertEqual(P.parse_response(bytes(a)),
                             (0x08, 0x00, 0x60, 10, bytes(range(10))))
        self.assertIsNone(P.parse_response(b"\x09" * 16))           # short
        self.assertIsNone(P.parse_response(bytes([0x01]) + bytes(16)))  # mouse movement

    def test_commands(self):
        self.assertEqual((P.CMD_HANDSHAKE, P.CMD_DRV_STATUS, P.CMD_PREAMBLE, P.CMD_BATTERY,
                          P.CMD_WRITE, P.CMD_READ), (0x01, 0x02, 0x03, 0x04, 0x07, 0x08))
        self.assertEqual(P.preamble_packets()[1][5:10], bytes([4, 0x34, 0x2E, 0x4C, 0x57]))


class Fields(unittest.TestCase):
    """PROTOCOL.md "Fields": addresses and checksums."""

    def test_every_field_sums_to_0x55(self):
        for w in M.encode(example_settings(), 1):
            if w.addr < 0x100 and w.label != "led":
                step = 4 if w.addr in (P.ADDR_DPI, P.ADDR_DPI_COLOR) or \
                    P.ADDR_BUTTONS <= w.addr < 0xA0 else 2
                for k in range(0, len(w.data), step):
                    self.assertEqual(sum(w.data[k:k + step]) & 0xFF, 0x55, w.label)

    def test_report_rate(self):
        for hz, code in [(1000, 1), (500, 2), (250, 4), (125, 8)]:
            w = writes(f"report_rate = {hz}")["report rate"]
            self.assertEqual((w.addr, w.data), (0x00, fld(code)))
            self.assertEqual(decode_after(f"report_rate = {hz}")[0]["report_rate"], hz)

    def test_dpi_addresses(self):
        w = writes("[dpi]\nlevels = [100, 200, 300, 400, 500]\n"
                   "colors = ['010203', '040506', '070809', '0a0b0c', '0d0e0f']")
        self.assertEqual((w["dpi level count"].addr, w["dpi level count"].data),
                         (0x02, fld(5)))
        self.assertEqual(w["dpi levels"].addr, 0x0C)
        self.assertEqual(w["dpi levels"].data,
                         b"".join(fld(c, c, 0) for c in (0, 2, 3, 4, 5)))
        self.assertEqual(w["dpi levels"].chunk, 8)  # written 8 bytes per packet
        self.assertEqual(w["dpi colours"].addr, 0x2C)
        self.assertEqual(w["dpi colours"].data[4:8], fld(4, 5, 6))

    def test_active_dpi_index_is_never_written(self):
        for w in M.encode(example_settings(), 1):
            self.assertFalse(w.addr <= 0x04 < w.addr + len(w.data), w.label)
        with self.assertRaises(safety.UnsafeWrite):
            safety.region_of(0x04, 2)

    def test_led(self):
        # r g b chk mode ~mode bright ~bright, ~x = 0x55 - x
        for mode, code in [("static", 1), ("breathing", 2), ("rainbow", 3), ("neon", 3)]:
            for level, byte in enumerate([1, 30, 60, 90, 128, 150, 180, 210, 230, 255], 1):
                w = writes(f'[led]\nmode="{mode}"\ncolor="a0b0c0"\nbrightness={level}')
                led_bytes = fld(0xA0, 0xB0, 0xC0) + bytes([code, 0x55 - code,
                                                           byte, (0x55 - byte) & 0xFF])
                self.assertEqual((w["led"].addr, w["led"].data), (0x54, led_bytes))
                self.assertEqual("led speed" in w, code in (2, 3))
                led = decode_after(f'[led]\nmode="{mode}"\ncolor="a0b0c0"\n'
                                   f'brightness={level}')[0]["led"]
                self.assertEqual((led["mode"], led["color"], led["brightness"]),
                                 ("rainbow" if mode == "neon" else mode, "a0b0c0", level))

    def test_led_off_writes_only_the_mode(self):
        w = M.encode(settings('[led]\nmode="off"'), 1)
        self.assertEqual([(x.addr, x.data) for x in w], [(0x58, bytes([0x00, 0x55]))])

    def test_led_speed(self):
        for sp in range(1, 11):
            w = writes(f'[led]\nmode="breathing"\nspeed={sp}')["led speed"]
            self.assertEqual((w.addr, w.data), (0x5C, fld(sp)))
        self.assertEqual(writes('[led]\nmode="rainbow"')["led speed"].data, fld(3))  # default

    def test_button_order(self):
        self.assertEqual(P.BUTTONS, [
            "button_1", "button_2", "button_3", "button_4", "button_5", "button_6",
            "right", "left", "button_7", "button_8", "middle", "fire",
            "button_9", "button_10", "button_11", "button_12"])
        for i, b in enumerate(P.BUTTONS):
            w = writes(f'[buttons]\n{b} = "key:a"')
            self.assertEqual(w[b].addr, 0x60 + 4 * i)
            self.assertEqual(w[f"{b} key action"].addr, 0x100 + 0x20 * i)


class ButtonRecords(unittest.TestCase):
    """PROTOCOL.md "Button records", row by row."""

    ROWS = {
        "none": (0, 0, 0), "left": (1, 1, 0), "right": (1, 2, 0), "middle": (1, 4, 0),
        "back": (1, 8, 0), "forward": (1, 0x10, 0), "dpi_loop": (2, 1, 0),
        "dpi_up": (2, 2, 0), "dpi_down": (2, 3, 0), "double_click": (4, 0x32, 2),
        "triple_click": (4, 0x32, 3), "fire:1:40": (4, 40, 1), "rate_switch": (7, 0, 0),
        "led_toggle": (8, 0, 0), "profile_switch": (9, 0, 0),
    }

    def test_rows(self):
        for action, rec in self.ROWS.items():
            self.assertEqual(M.parse_action(action), rec, action)
            w = writes(f'[buttons]\nbutton_1 = "{action}"')["button_1"]
            self.assertEqual(w.data, fld(*rec))
            self.assertIsNone(safety.record_problem(*rec))
            self.assertEqual(decode_after(f'[buttons]\nbutton_1 = "{action}"')[0]["buttons"]
                             ["button_1"], "none" if action == "none" else action)

    def test_key_action_points_at_its_own_slot(self):
        # mouse_m908 always writes slot 0; m913ctl uses the button's own slot
        w = writes('[buttons]\nbutton_3 = "key:a"\nbutton_12 = "key:b"')
        self.assertEqual(w["button_3"].data, fld(5, 2, 0))
        self.assertEqual(w["button_12"].data, fld(5, 15, 0))

    def test_macro_record(self):
        for rep, byte in [(1, 1), (253, 253), ('"hold"', 0xFF), ('"until_key"', 0xFE)]:
            w = writes(f'[buttons]\nbutton_1 = "macro:m"\n[macros.m]\nrepeat = {rep}\n'
                       'events = ["tap a"]')
            self.assertEqual(w["button_1"].data, fld(6, 0, byte))

    def test_undocumented_records_are_refused(self):
        for rec in [(3, 0, 0), (0x0A, 0, 0), (1, 3, 0), (1, 1, 1), (2, 4, 0), (4, 2, 1),
                    (4, 50, 4), (5, 16, 0), (5, 0, 1), (6, 16, 1), (6, 0, 0), (7, 1, 0),
                    (9, 0, 1), (0xFF, 0xFF, 0xFF)]:
            self.assertIsNotNone(safety.record_problem(*rec), rec)
            if rec[0] not in (5, 6):
                with self.assertRaises(M.ConfigError):
                    M.parse_action("raw:" + bytes(rec).hex(" "))

    def test_undocumented_record_on_the_mouse_is_left_alone_by_dump(self):
        mem = blank_mem()
        mem.put(P.ADDR_BUTTONS, fld(0x0B, 0xAD, 0x00))
        cfg, notes = M.decode(mem, 1, {})
        self.assertNotIn("button_1", cfg["buttons"])
        self.assertTrue(any("button_1" in n and "left as it is" in n for n in notes))


class KeyActions(unittest.TestCase):
    """PROTOCOL.md "Key actions"."""

    def test_layout(self):
        # count, events[count x 3], chk; events = type code_lo code_hi
        w = writes('[buttons]\nbutton_1 = "key:f13"')["button_1 key action"]
        body = bytes([2, 0x81, 0x68, 0, 0x41, 0x68, 0])
        self.assertEqual(w.data, body + bytes([chk(body)]))

    def test_event_types(self):
        cases = {"key:a": (0x81, 0x04, 0, 0x41), "key:ctrl": (0x80, 0x01, 0, 0x40),
                 "key:rsuper": (0x80, 0x80, 0, 0x40), "key:mouse_back": (0x84, 0x08, 0, 0x44),
                 "media:play_pause": (0x82, 0xCD, 0x00, 0x42),
                 "media:www_home": (0x82, 0x23, 0x02, 0x42)}   # 16-bit little endian
        for action, (down, lo, hi, up) in cases.items():
            self.assertEqual(M.parse_action(action).events, [(down, lo, hi), (up, lo, hi)])

    def test_combo_order(self):
        # modifiers down, keys down, modifiers up, keys up
        ev = M.parse_action("combo:ctrl+alt+t+y").events
        self.assertEqual([e[0] for e in ev], [0x80, 0x80, 0x81, 0x81, 0x40, 0x40, 0x41, 0x41])
        self.assertEqual([e[1] for e in ev][4:], [1, 4, 0x1C, 0x17])

    def test_ten_events_fit(self):
        a = M.parse_action("combo:ctrl+shift+alt+super+a")
        self.assertEqual(len(a.events), 10)
        self.assertEqual(len(M.keyslot_bytes(a.events)), 32)  # exactly one 0x20 slot
        with self.assertRaises(M.ConfigError):
            settings('[buttons]\nbutton_1 = "combo:ctrl+shift+alt+super+a+b"')

    def test_decode_every_key_and_media(self):
        for name in list(K.KEYS) + list(K.MODIFIERS) + list(K.MOUSE):
            ev = M.parse_action(f"key:{name}").events
            back = M.decode_keyslot(M.keyslot_bytes(ev))
            self.assertEqual(M.parse_action(back).events, ev, name)
            self.assertIsNone(safety.keyslot_problem(M.keyslot_bytes(ev)))
        for name in K.MEDIA:
            ev = M.parse_action(f"media:{name}").events
            back = M.decode_keyslot(M.keyslot_bytes(ev))
            self.assertTrue(back.startswith("media:"), back)
            self.assertEqual(M.parse_action(back).events, ev)

    def test_decode_rejects_bad_slots(self):
        good = M.keyslot_bytes(M.parse_action("key:a").events)
        for bad in [b"", bytes([0]), bytes([11]) + bytes(31), good[:-1] + bytes([good[-1] ^ 1]),
                    bytes([1, 0x81, 4, 0, chk([1, 0x81, 4, 0])])]:  # down without up
            self.assertIsNone(M.decode_keyslot(bad), bad.hex())


class Macros(unittest.TestCase):
    """PROTOCOL.md "Macros"."""

    def test_layout(self):
        w = writes('[buttons]\nbutton_1 = "macro:m"\n[macros.m]\ndelay = 300\n'
                   'events = ["tap a"]')["macro m (slot 0)"]
        d = w.data
        self.assertEqual(w.addr, 0x300)
        self.assertEqual(d[0], 0)                   # name length: empty
        self.assertEqual(d[1:0x1F], bytes(30))      # UTF-16LE name area
        self.assertEqual(d[0x1F], 2)                # event count
        # type code 00 delay_hi delay_lo, big endian
        self.assertEqual(d[0x20:0x2A], bytes([0x81, 4, 0, 0x01, 0x2C, 0x41, 4, 0, 0x01, 0x2C]))
        self.assertEqual(d[0x2A], chk(d[:0x2A]))    # chk over bytes 0 .. 0x20 + 5n
        self.assertEqual(d[0x2B:], bytes(3))        # then 00 00 00

    def test_slots(self):
        body = "\n".join(f'button_{i + 1} = "macro:m{i}"' for i in range(12))
        mac = "".join(f'\n[macros.m{i}]\nevents = ["tap a"]' for i in range(16))
        w = M.encode(settings("[buttons]\n" + body + mac), 1)
        addrs = sorted(x.addr for x in w if x.addr >= 0x300)
        self.assertEqual(addrs, [0x300 + 0x180 * i for i in range(16)])
        with self.assertRaises(M.ConfigError):  # a 17th slot
            settings(mac + '\n[macros.m16]\nevents = ["tap a"]')

    def test_limits(self):
        self.assertEqual(P.MACRO_SIZE, 0x180)
        self.assertEqual((P.MACRO_SIZE - 0x20 - 4) // 5, 69)   # what fits
        self.assertEqual(P.MACRO_MAX_EVENTS, 64)               # m913ctl's cap
        M.parse_macro("m", {"events": ["tap a"] * 32})          # 64 events
        with self.assertRaises(M.ConfigError):
            M.parse_macro("m", {"events": ["tap a"] * 32 + ["tap b"]})
        with self.assertRaises(M.ConfigError):                  # delay >= 3 ms
            M.parse_macro("m", {"events": ["tap a"], "delay": 2})

    def test_decode_roundtrip(self):
        spec = {"delay": 15, "events": ["down shift", "tap a", "up shift", "delay 400",
                                        "combo ctrl+v", "tap mouse_left"]}
        rb, ev = M.parse_macro("m", spec)
        lines, delay = M.decode_macro(M.macro_bytes(ev))
        self.assertEqual(M.parse_macro("m", {"events": lines, "delay": delay})[1], ev)

    def test_decode_accepts_a_named_slot_from_the_mouse(self):
        _, ev = M.parse_macro("m", {"events": ["tap a"]})
        d = bytearray(M.macro_bytes(ev))
        name = "Hi".encode("utf-16-le")
        d[0], d[1:1 + len(name)] = len(name), name
        self.assertIsNotNone(M.decode_macro(bytes(d)))   # checksum computed without the name
        self.assertIsNotNone(safety.macro_problem(bytes(d)))  # but m913ctl never writes one

    def test_typed_command_is_about_31_plain_characters(self):
        from m913ctl import scripts as S
        S.split({"commands": {"button_1": "a" * 31}})
        with self.assertRaises(M.ConfigError):
            S.split({"commands": {"button_1": "a" * 32}})


class DpiCodes(unittest.TestCase):
    """PROTOCOL.md "DPI codes"."""

    def test_sensor_from_bcd(self):
        from m913ctl import device as D
        self.assertEqual(D.sensor_from_bcd(0x1333), 1)   # PMW3335
        self.assertEqual(D.sensor_from_bcd(0x0333), 0)   # PMW3325

    def test_pmw3335(self):
        t = dpimod.table(1)
        self.assertEqual(sorted(t), list(range(100, 16001, 100)))
        self.assertTrue(all(f == 0 for _, f in t.values()))
        # where mouse_m908 is one too high
        self.assertEqual(t[6100][0], 72)

    def test_pmw3325(self):
        t = dpimod.table(0)
        self.assertEqual(sorted(t), list(range(200, 5001, 100)) + list(range(6000, 10001, 1000)))
        for d in range(6000, 10001, 1000):
            self.assertEqual(t[d], (t[d // 2][0], 1))     # code(dpi / 2), flag 1

    def test_encode_decode_every_code(self):
        for s in (0, 1):
            for d in dpimod.table(s):
                w = writes(f"[dpi]\nlevels = [{d}]", s)["dpi levels"]
                c, f = dpimod.encode(s, d)
                self.assertEqual(w.data, fld(c, c, f))
                self.assertEqual(decode_after(f"[dpi]\nlevels = [{d}]", s)[0]["dpi"]["levels"],
                                 [d])

    def test_x_and_y(self):
        w = writes("[dpi]\nlevels = [[1600, 800]]")["dpi levels"]
        self.assertEqual(w.data, fld(dpimod.PMW3335[1600], dpimod.PMW3335[800], 0))
        self.assertEqual(decode_after("[dpi]\nlevels = [[1600, 800]]")[0]["dpi"]["levels"],
                         [[1600, 800]])

    def test_out_of_range(self):
        for bad in ["[dpi]\nlevels = [50]", "[dpi]\nlevels = [16100]", "[dpi]\nlevels = [1650]",
                    "[dpi]\nlevels = [true]", "[dpi]\nlevels = [[800, true]]",
                    "[dpi]\nlevels = []", "[dpi]\nlevels = [800, 800, 800, 800, 800, 800]"]:
            with self.assertRaises(M.ConfigError, msg=bad):
                settings(bad)
        with self.assertRaises(M.ConfigError):   # valid on PMW3335, not on PMW3325
            M.encode(settings("[dpi]\nlevels = [12000]"), 0)


class MouseM908Differences(unittest.TestCase):
    """PROTOCOL.md "Where mouse_m908 is wrong for the M913"."""

    def test_led_does_not_touch_the_report_rate(self):
        for mode in ("static", "breathing", "rainbow", "off"):
            for w in M.encode(settings(f'[led]\nmode="{mode}"'), 1):
                self.assertGreaterEqual(w.addr, 0x54)

    def test_breathing_is_mode_2(self):
        self.assertEqual(writes('[led]\nmode="breathing"')["led"].data[4], 2)

    def test_colour_checksum_is_computed(self):
        self.assertEqual(writes('[led]\ncolor="123456"')["led"].data[:4], fld(0x12, 0x34, 0x56))

    def test_no_filler_for_unconfigured_levels(self):
        w = writes("[dpi]\nlevels = [800, 1600]")
        self.assertEqual(len(w["dpi levels"].data), 8)


if __name__ == "__main__":
    unittest.main()
