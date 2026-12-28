"""Property-based tests (Hypothesis): round trips of every encoder/decoder and
fuzzing of everything that parses outside input.

Hypothesis is a test-only dependency (requirements-dev.txt); without it these
tests are skipped. M913_FUZZ_EXAMPLES=5000 runs more examples per property.
"""

import json
import os
import string
import tomllib
import unittest

try:
    from hypothesis import HealthCheck, assume, given, settings
    from hypothesis import strategies as st
except ImportError:  # pragma: no cover
    st = None

from m913ctl import dpi as dpimod
from m913ctl import keys as K
from m913ctl import model as M
from m913ctl import ops as O
from m913ctl import protocol as P
from m913ctl import safety
from tests.fakehid import PROTOCOL_FIELDS, factory_memory

if st is None:
    raise unittest.SkipTest("hypothesis is not installed (pip install -r requirements-dev.txt)")

N = int(os.environ.get("M913_FUZZ_EXAMPLES", "200"))
FUZZ = settings(max_examples=N, deadline=None,
                suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])

# -- strategies ---------------------------------------------------------------------

KEY_NAMES = sorted(set(K.KEY_NAMES.values()))
MOD_NAMES = sorted(set(K.MOD_NAMES.values()))
MOUSE_NAMES = sorted(K.MOUSE)
MEDIA_NAMES = sorted(set(K.MEDIA_NAMES.values()))
SIMPLE = sorted(set(M.SIMPLE) - {"disable"})
TYPEABLE = string.ascii_letters + string.digits + " !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"


def dpi_level(sensor):
    t = sorted(dpimod.table(sensor))
    low = [d for d in t if dpimod.table(sensor)[d][1] == 0]
    high = [d for d in t if dpimod.table(sensor)[d][1] == 1]
    groups = [g for g in (low, high) if g]
    return st.sampled_from(groups).flatmap(
        lambda g: st.one_of(st.sampled_from(g),
                            st.lists(st.sampled_from(g), min_size=2, max_size=2)))


hexcol = st.binary(min_size=3, max_size=3).map(bytes.hex)


def combo_names():
    return st.lists(st.sampled_from(MOD_NAMES + KEY_NAMES + MOUSE_NAMES), min_size=1,
                    max_size=5, unique=True)


def button_action(macro_names):
    opts = [
        st.sampled_from(SIMPLE),
        st.tuples(st.integers(0, 3), st.integers(3, 255)).map(lambda t: f"fire:{t[0]}:{t[1]}"),
        st.sampled_from(KEY_NAMES + MOD_NAMES + MOUSE_NAMES).map(lambda k: f"key:{k}"),
        st.sampled_from(MEDIA_NAMES).map(lambda k: f"media:{k}"),
        combo_names().map(lambda ks: "combo:" + "+".join(ks)),
        st.sampled_from(sorted(set(M.SIMPLE.values()))).map(
            lambda r: "raw:" + bytes(r).hex(" ")),
    ]
    if macro_names:
        opts.append(st.sampled_from(macro_names).map(lambda n: f"macro:{n}"))
    return st.one_of(opts)


macro_event = st.one_of(
    st.sampled_from(KEY_NAMES + MOD_NAMES + MOUSE_NAMES).map(lambda k: f"tap {k}"),
    combo_names().map(lambda ks: "combo " + "+".join(ks)),
    st.text(TYPEABLE, min_size=1, max_size=8).map(lambda t: f"type {t}"),
)


@st.composite
def macro_spec(draw):
    events = []
    for e in draw(st.lists(macro_event, min_size=1, max_size=5)):
        events.append(e)
        if draw(st.booleans()):
            events.append(f"delay {draw(st.integers(3, 0xFFFF))}")
    spec = {"events": events}
    if draw(st.booleans()):
        spec["delay"] = draw(st.integers(3, 0xFFFF))
    if draw(st.booleans()):
        spec["repeat"] = draw(st.one_of(st.integers(1, 253), st.sampled_from(["hold",
                                                                              "until_key"])))
    try:
        M.parse_macro("m", spec)
    except M.ConfigError:
        assume(False)
    return spec


@st.composite
def config(draw, sensor):
    cfg = {}
    if draw(st.booleans()):
        cfg["report_rate"] = draw(st.sampled_from(sorted(P.RATES)))
    if draw(st.booleans()):
        levels = draw(st.lists(dpi_level(sensor), min_size=1, max_size=5))
        cfg["dpi"] = {"levels": levels}
        if draw(st.booleans()):
            cfg["dpi"]["colors"] = draw(st.lists(hexcol, min_size=len(levels),
                                                 max_size=len(levels)))
    if draw(st.booleans()):
        led = {"mode": draw(st.sampled_from(sorted(P.LED_MODES)))}
        for k, s in [("color", hexcol), ("brightness", st.integers(1, 10)),
                     ("speed", st.integers(1, 10))]:
            if draw(st.booleans()):
                led[k] = draw(s)
        cfg["led"] = led
    names = draw(st.lists(st.from_regex(r"[A-Za-z0-9_-]{1,10}", fullmatch=True),
                          max_size=4, unique=True))
    if names:
        cfg["macros"] = {n: draw(macro_spec()) for n in names}
    buttons = draw(st.dictionaries(st.sampled_from(P.BUTTONS), button_action(names),
                                   max_size=8))
    if buttons:
        cfg["buttons"] = buttons
    return cfg


# -- helpers ------------------------------------------------------------------------

def base(sensor):
    """A factory mouse with the given sensor (all live fields valid)."""
    mem = M.Mem({0: factory_memory()})
    if sensor == 0:
        mem.put(P.ADDR_DPI, b"".join(P.field(c, c, 0) for c in (8, 18, 36, 73, 115)))
    return mem


def apply(mem, writes):
    for w in writes:
        mem.put(w.addr, w.data)
    return mem


def dump(mem, sensor):
    macros = {i: mem.get(P.ADDR_MACRO + P.MACRO_SIZE * i, P.MACRO_SIZE)
              for i in M.macro_slots_used(mem)}
    return M.decode(mem, sensor, macros)


def resolve(s, b):
    """What a button does, independent of macro names and slot numbers."""
    a = s["buttons"][b]
    if isinstance(a, M.KeySlot):
        return ("keys", tuple(a.events))
    if isinstance(a, M.MacroRef):
        rb, ev = s["macros"][a.name]
        return ("macro", rb, tuple(ev))
    return ("record", tuple(a))


def same_settings(test, s1, s2):
    for k in ("report_rate", "dpi_levels"):
        if k in s1:
            test.assertEqual(s1[k], s2.get(k), k)
    if "dpi_colors" in s1:
        test.assertEqual(s1["dpi_colors"], s2.get("dpi_colors"))
    if "led" in s1:
        l1, l2 = s1["led"], s2["led"]
        test.assertEqual(l1["mode"], l2["mode"])
        if l1["mode"] != "off":
            test.assertEqual((l1["color"], l1["brightness"]), (l2["color"], l2["brightness"]))
        if l1["mode"] in ("breathing", "rainbow"):
            test.assertEqual(l1["speed"], l2["speed"])
    for b in s1["buttons"]:
        test.assertEqual(resolve(s1, b), resolve(s2, b), b)


def inside_protocol_fields(addr, n):
    return any(s <= addr and addr + n <= s + size for s, size in PROTOCOL_FIELDS)


# -- properties ---------------------------------------------------------------------

class RoundTrip(unittest.TestCase):
    @FUZZ
    @given(st.sampled_from([0, 1]).flatmap(lambda s: st.tuples(st.just(s), config(s))))
    def test_config_bytes_config(self, sc):
        """config -> bytes -> dump -> config means the same; the dump writes the
        same bytes again; every packet passes the transport's check."""
        sensor, cfg = sc
        s1 = M.validate(cfg)
        writes = M.encode(s1, sensor)
        for w in writes:
            for p in P.write_packets(w.addr, w.data, w.chunk):
                safety.check_packet(p)
                self.assertTrue(inside_protocol_fields((p[3] << 8) | p[4], p[5]))
        mem = apply(base(sensor), writes)
        self.assertEqual(safety.check_image(mem, sensor), [])
        d, notes = dump(mem, sensor)
        self.assertEqual(notes, [])
        s2 = M.validate(tomllib.loads(M.to_toml(d)))
        same_settings(self, s1, s2)
        # applying the dump to the mouse it came from changes nothing it manages
        mem2 = apply(M.Mem(dict([(0, mem.get(0, 0x2000))])), M.encode(s2, sensor))
        d2, _ = dump(mem2, sensor)
        same_settings(self, s2, M.validate(d2))
        self.assertEqual(mem2.get(0, 0x60), mem.get(0, 0x60))

    @FUZZ
    @given(st.text(TYPEABLE, min_size=1, max_size=30))
    def test_typed_text(self, text):
        try:
            rb, ev = M.parse_macro("m", {"events": [f"type {text}"]})
        except M.ConfigError:
            assume(False)
        lines, delay = M.decode_macro(M.macro_bytes(ev))
        self.assertEqual(M.parse_macro("m", {"events": lines, "delay": delay})[1], ev)
        self.assertIsNone(safety.macro_problem(M.macro_bytes(ev)))

    @FUZZ
    @given(st.sampled_from([0, 1]), st.integers(0, 255), st.integers(0, 255), st.integers(0, 1))
    def test_dpi_codes(self, sensor, x, y, flag):
        dx, dy = dpimod.decode(sensor, x, flag), dpimod.decode(sensor, y, flag)
        problem = safety.field_problems(P.ADDR_DPI, P.field(x, y, flag), sensor)
        self.assertEqual(problem == [], dx is not None and dy is not None)
        if dx is not None:
            self.assertEqual(dpimod.encode(sensor, dx), (x, flag))


class DumpAlwaysApplies(unittest.TestCase):
    @FUZZ
    @given(st.binary(min_size=0xA0, max_size=0xA0), st.binary(min_size=0x200, max_size=0x200),
           st.sampled_from([0, 1, None]), st.data())
    def test_any_memory(self, settings_bytes, keyslots, sensor, data):
        """Whatever the mouse holds, dump never crashes and what it prints is a
        valid config the encoder accepts (so `dump | apply` never writes an
        undocumented value)."""
        mem = M.Mem({0: factory_memory()})
        # keep some structure so the decoder gets past the checksums sometimes
        if data.draw(st.booleans()):
            mem.put(0, settings_bytes)
        else:
            for k in range(0x60, 0xA0, 4):
                mem.put(k, P.field(*data.draw(st.sampled_from(
                    [(0, 0, 0), (1, 8, 0), (5, k // 4 % 16, 0), (6, 0, 1), (4, 9, 2),
                     (9, 1, 1), (0x0B, 0xAD, 0)]))))
        mem.put(0x100, keyslots)
        d, notes = dump(mem, sensor)
        s = M.validate(tomllib.loads(M.to_toml(d)))
        if sensor is not None or "dpi_levels" not in s:
            M.encode(s, sensor)
        safety.check_image(mem, sensor)


class Fuzz(unittest.TestCase):
    @FUZZ
    @given(st.binary(min_size=17, max_size=17))
    def test_random_packets(self, pkt):
        self._packet(pkt)

    @FUZZ
    @given(st.integers(0, 0x0A), st.integers(0, 0xFFFF), st.integers(0, 12),
           st.binary(max_size=10))
    def test_framed_packets(self, cmd, addr, n, data):
        p = bytearray(17)
        p[0], p[1], p[3], p[4], p[5] = 8, cmd, addr >> 8, addr & 0xFF, n
        p[6:6 + len(data)] = data
        p[16] = P.chk(p[:16])
        self._packet(bytes(p))

    def _packet(self, pkt):
        try:
            safety.check_packet(pkt)
        except safety.UnsafeWrite:
            return
        self.assertEqual((len(pkt), pkt[0], pkt[2], P.chk(pkt[:16])), (17, 8, 0, pkt[16]))
        self.assertIn(pkt[1], (1, 2, 3, 4, 7, 8))
        if pkt[1] == P.CMD_WRITE:
            self.assertTrue(inside_protocol_fields((pkt[3] << 8) | pkt[4], pkt[5]))

    @FUZZ
    @given(st.text(max_size=40))
    def test_actions(self, text):
        try:
            a = M.parse_action(text)
        except M.ConfigError:
            return
        if isinstance(a, tuple):
            self.assertIsNone(safety.record_problem(*a))
        elif isinstance(a, M.KeySlot) and len(a.events) <= P.KEYSLOT_MAX_EVENTS:
            self.assertIsNone(safety.keyslot_problem(M.keyslot_bytes(a.events)))

    toml_value = st.recursive(
        st.one_of(st.none(), st.booleans(), st.integers(-2 ** 40, 2 ** 40), st.floats(),
                  st.text(max_size=12)),
        lambda c: st.one_of(st.lists(c, max_size=5),
                            st.dictionaries(st.text(max_size=8), c, max_size=5)),
        max_leaves=20)

    @FUZZ
    @given(st.dictionaries(st.sampled_from(sorted(M.TOP_KEYS | {"commands", "scripts", "x"})),
                           toml_value, max_size=6))
    def test_random_configs(self, raw):
        """Garbage configs give ConfigError, never another exception, and
        anything accepted encodes to writes the guard accepts."""
        try:
            s, _ = O.settings_from_raw(raw)
            writes = M.encode(s, 1)
        except M.ConfigError:
            return
        safety.check_writes(writes, 1)

    @FUZZ
    @given(st.dictionaries(st.text(max_size=12), toml_value, max_size=4))
    def test_random_macros(self, spec):
        try:
            rb, ev = M.parse_macro("m", spec)
        except M.ConfigError:
            return
        self.assertIsNone(safety.macro_problem(M.macro_bytes(ev)))

    @FUZZ
    @given(st.data())
    def test_random_backups(self, data):
        """Mutated backups are refused with OpsError or restore only inside the
        documented fields."""
        mem = factory_memory()
        regions = {0: bytes(mem[:0xA0]), 0x100: bytes(mem[0x100:0x300])}
        for i in range(16):
            regions[0x300 + 0x180 * i] = bytes(mem[0x300 + 0x180 * i:0x320 + 0x180 * i])
        b = {"format": "m913ctl-backup", "version": 2, "pid": "fa07", "bcd": "1000",
             "sensor": 1, "regions": {f"{a:#06x}": d.hex() for a, d in regions.items()}}
        for _ in range(data.draw(st.integers(1, 4))):
            what = data.draw(st.sampled_from(["key", "value", "top", "drop"]))
            if what == "key":
                k = data.draw(st.one_of(st.integers(0, 0x2FFFF).map(lambda a: f"{a:#06x}"),
                                        st.text(max_size=8)))
                b["regions"][k] = data.draw(st.binary(max_size=0x200)).hex()
            elif what == "value":
                k = data.draw(st.sampled_from(sorted(b["regions"])))
                b["regions"][k] = data.draw(st.one_of(st.binary(max_size=0x200).map(bytes.hex),
                                                      st.text(max_size=8)))
            elif what == "top":
                b[data.draw(st.sampled_from(["format", "version", "sensor", "bcd", "pid"]))] = \
                    data.draw(self.toml_value)
            elif b["regions"]:
                b["regions"].pop(data.draw(st.sampled_from(sorted(b["regions"]))))
        b["sha256"] = O._digest(b) if data.draw(st.booleans()) else "0" * 64
        try:
            backup = O.parse_backup(json.loads(json.dumps(b)))
        except O.OpsError:
            return
        for w in O.restore_writes(backup.regions):
            self.assertTrue(inside_protocol_fields(w.addr, len(w.data)), hex(w.addr))
        O.restore_check(backup, 1)


if __name__ == "__main__":
    unittest.main()
