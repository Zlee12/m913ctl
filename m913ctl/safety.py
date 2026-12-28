"""The last check before any byte reaches the mouse. Both layers fail closed.

1. `check_packet` runs on every packet the transport sends
   (`device.Mouse.send`). It allows only the request shapes m913ctl uses, a
   correct 17-byte frame and checksum, reads inside the mapped memory, and
   memory writes only inside one field PROTOCOL.md documents, never across a
   field's edge. Nothing can switch it off.
2. `check_writes` (every config write, from `model.encode`) and `check_image`
   (a backup before `restore`) check what the bytes mean: every DPI code, LED
   mode, brightness, speed, button record, key action and macro must be a value
   PROTOCOL.md lists, with a correct field checksum.

The address map and value tables come from `protocol`, `dpi` and `keys`, which
follow PROTOCOL.md.
"""

from dataclasses import dataclass

from . import dpi as dpimod
from . import keys as K
from . import protocol as P


class UnsafeWrite(ValueError):
    """A packet or value m913ctl refuses to send to the mouse."""


@dataclass(frozen=True)
class Region:
    name: str
    start: int
    size: int

    @property
    def end(self):
        return self.start + self.size


MACRO_END = P.ADDR_MACRO + P.MACRO_SIZE * P.N_MACROS   # 0x1b00, end of mapped memory

# Every field m913ctl may write (PROTOCOL.md "Fields"). Bytes outside these,
# such as the active DPI index at 0x04, are never written.
REGIONS = [
    Region("report rate", P.ADDR_RATE, 2),
    Region("dpi level count", P.ADDR_DPI_COUNT, 2),
    Region("dpi levels", P.ADDR_DPI, 4 * P.DPI_LEVELS),
    Region("dpi colours", P.ADDR_DPI_COLOR, 4 * P.DPI_LEVELS),
    Region("led", P.ADDR_LED, 8),
    Region("led speed", P.ADDR_LED_SPEED, 2),
    Region("buttons", P.ADDR_BUTTONS, 4 * P.N_BUTTONS),
] + [Region(f"key slot {i}", P.ADDR_KEYSLOT + P.KEYSLOT_SIZE * i, P.KEYSLOT_SIZE)
     for i in range(P.N_BUTTONS)] + [
    Region(f"macro slot {i}", P.ADDR_MACRO + P.MACRO_SIZE * i, P.MACRO_SIZE)
    for i in range(P.N_MACROS)]

# Macro slots hold at most this many events (PROTOCOL.md: 0x180 bytes -> 69).
MACRO_SLOT_EVENTS = (P.MACRO_SIZE - P.MACRO_HEADER - 4) // 5

KEY_EVENT_TYPES = set(K.DOWN_TO_UP) | set(K.DOWN_TO_UP.values())
MACRO_EVENT_TYPES = KEY_EVENT_TYPES - {K.EV_MEDIA_DOWN, K.EV_MEDIA_UP}
REPEATS = set(range(1, 254)) | {0xFE, 0xFF}


def region_of(addr: int, n: int) -> Region:
    """The one writable field that holds addr .. addr+n-1, else UnsafeWrite."""
    if n >= 1:
        for r in REGIONS:
            if r.start <= addr and addr + n <= r.end:
                return r
    raise UnsafeWrite(f"refusing to write {n} byte(s) at {addr:#06x}: not inside one "
                      "field of the M913's memory map (PROTOCOL.md)")


# -- layer 1: packets ---------------------------------------------------------------

_FIXED = {  # the only non-memory requests m913ctl sends: cmd -> allowed (len, data) shapes
    P.CMD_DRV_STATUS: {(1, b"\x00"), (1, b"\x01")},
    P.CMD_PREAMBLE: {(0, b"")},
    P.CMD_HANDSHAKE: {(4, bytes([0x34, 0x2E, 0x4C, 0x57]))},
    P.CMD_BATTERY: {(0, b"")},
}


def check_packet(pkt: bytes):
    """Raise UnsafeWrite unless pkt is a well-formed request m913ctl may send."""
    pkt = bytes(pkt)
    if len(pkt) != P.PACKET_LEN or pkt[0] != P.REPORT_ID:
        raise UnsafeWrite(f"malformed request {pkt.hex(' ')}")
    if P.chk(pkt[:16]) != pkt[16]:
        raise UnsafeWrite(f"bad checksum in request {pkt.hex(' ')}")
    cmd, status, addr, n = pkt[1], pkt[2], (pkt[3] << 8) | pkt[4], pkt[5]
    if status != 0 or n > P.MAX_CHUNK:
        raise UnsafeWrite(f"malformed request {pkt.hex(' ')}")
    data, pad = pkt[6:6 + n], pkt[6 + n:16]
    if any(pad):
        raise UnsafeWrite(f"stray bytes after the data in request {pkt.hex(' ')}")
    if cmd in _FIXED:
        if addr != 0 or (n, bytes(data)) not in _FIXED[cmd]:
            raise UnsafeWrite(f"unexpected request {pkt.hex(' ')}")
    elif cmd == P.CMD_READ:
        if n < 1 or addr + n > MACRO_END or any(data):
            raise UnsafeWrite(f"read outside the mapped memory: {pkt.hex(' ')}")
    elif cmd == P.CMD_WRITE:
        region_of(addr, n)
    else:
        raise UnsafeWrite(f"m913ctl never sends command {cmd:#04x}")


# -- layer 2: values ---------------------------------------------------------------

def _chk_ok(f) -> bool:
    return P.chk(f[:-1]) == f[-1]


def record_problem(t: int, b1: int, b2: int):
    """None if `t b1 b2` is a button record PROTOCOL.md documents, else why not."""
    ok = {
        0x00: b1 == 0 and b2 == 0,
        0x01: b1 in (0x01, 0x02, 0x04, 0x08, 0x10) and b2 == 0,
        0x02: b1 in (1, 2, 3) and b2 == 0,
        0x04: 3 <= b1 <= 255 and 0 <= b2 <= 3,          # fire: speed, times
        0x05: b1 < P.N_BUTTONS and b2 == 0,              # key action slot
        0x06: b1 < P.N_MACROS and b2 in REPEATS,         # macro slot, repeat
        0x07: b1 == 0 and b2 == 0,
        0x08: b1 == 0 and b2 == 0,
        0x09: b1 == 0 and b2 == 0,
    }.get(t)
    if ok:
        return None
    return f"button record {t:02x} {b1:02x} {b2:02x} is not one PROTOCOL.md documents"


def _event_problem(t, lo, hi, allowed):
    if t not in allowed:
        return f"event type {t:02x}"
    down = (t & 0x0F) | 0x80   # 0x40.. up -> 0x80.. down
    code = lo | hi << 8
    if down != K.EV_MEDIA_DOWN and hi:
        return f"event {t:02x} {lo:02x} {hi:02x}"
    if K.name_of(down, code) is None:
        return f"unknown key code {code:#x} in event {t:02x}"
    return None


def _balance_problem(events):
    held = set()
    for t, code in events:
        key = ((t & 0x0F) | 0x80, code)
        if t & 0x80:
            held.add(key)
        else:
            held.discard(key)
    if held:
        return "leaves " + ", ".join(K.name_of(t, c) or hex(c) for t, c in sorted(held)) \
            + " pressed"
    return None


def keyslot_problem(data, exact=True):
    """Key action bytes (PROTOCOL.md "Key actions") -> None or the problem."""
    if not data:
        return "empty key action"
    n = data[0]
    if not 1 <= n <= P.KEYSLOT_MAX_EVENTS:
        return f"key action with {n} events (1-{P.KEYSLOT_MAX_EVENTS})"
    size = 3 * n + 2
    if len(data) < size or (exact and len(data) != size):
        return f"key action of {len(data)} bytes, expected {size}"
    if not _chk_ok(data[:size]):
        return "key action checksum"
    ev = [tuple(data[1 + 3 * k:4 + 3 * k]) for k in range(n)]
    for t, lo, hi in ev:
        p = _event_problem(t, lo, hi, KEY_EVENT_TYPES)
        if p:
            return "key action: " + p
    p = _balance_problem([(t, lo | hi << 8) for t, lo, hi in ev])
    return "key action " + p if p else None


def macro_problem(data, exact=True, max_events=P.MACRO_MAX_EVENTS):
    """Macro slot bytes (PROTOCOL.md "Macros") -> None or the problem.

    exact: the slot as m913ctl writes it (no name, nothing after the checksum).
    Otherwise the slot as read from a mouse (a name allowed, opaque tail)."""
    if len(data) < P.MACRO_HEADER:
        return "macro shorter than its header"
    n = data[0x1F]
    if not 1 <= n <= max_events:
        return f"macro with {n} events (1-{max_events})"
    end = P.MACRO_HEADER + 5 * n
    if len(data) < end + 4 or (exact and len(data) != end + 4):
        return f"macro of {len(data)} bytes, expected {end + 4}"
    if exact:
        if any(data[:0x1F]) or any(data[end + 1:end + 4]):
            return "macro name area or tail not empty"
        if P.chk(data[:end]) != data[end]:
            return "macro checksum"
    else:
        if data[0] > 30:
            return f"macro name length {data[0]}"
        # PROTOCOL.md: the checksum is computed with the name area empty; accept
        # either reading of that for a slot the mouse already held.
        if data[end] not in (P.chk(data[:end]), P.chk(data[0x1F:end])):
            return "macro checksum"
    ev = []
    for k in range(n):
        t, code, zero, dhi, dlo = data[P.MACRO_HEADER + 5 * k:P.MACRO_HEADER + 5 * k + 5]
        p = _event_problem(t, code, 0, MACRO_EVENT_TYPES) or (
            f"event {k} byte 2 is {zero:02x}" if zero else None) or (
            f"event {k} delay {dhi << 8 | dlo} ms (minimum {P.MACRO_MIN_DELAY})"
            if (dhi << 8 | dlo) < P.MACRO_MIN_DELAY else None)
        if p:
            return "macro: " + p
        ev.append((t, code))
    p = _balance_problem(ev)
    return "macro " + p if p else None


def _dpi_level_problem(f, sensor):
    if not _chk_ok(f):
        return "checksum"
    x, y, flag = f[:3]
    if flag not in (0, 1):
        return f"high-range flag {flag}"
    if sensor is None:
        return "sensor unknown, so the DPI codes can't be checked"
    try:
        if dpimod.decode(sensor, x, flag) is None or dpimod.decode(sensor, y, flag) is None:
            return f"codes {x:02x} {y:02x} flag {flag} are not in the "\
                   f"{dpimod.SENSORS.get(sensor, sensor)} table"
    except dpimod.DpiError as e:
        return str(e)
    return None


def field_problems(addr, data, sensor, exact=True):
    """Problems with writing `data` at `addr` (one field region), [] if none."""
    data = bytes(data)
    r = region_of(addr, len(data))
    off, n = addr - r.start, len(data)
    out = []

    def need(cond, msg):
        if not cond:
            out.append(f"{r.name}: {msg}")
        return cond

    if r.name == "report rate":
        need(n == 2 and _chk_ok(data) and data[0] in P.RATE_CODES,
             f"{data.hex(' ')} is not a report rate code (1/2/4/8 + checksum)")
    elif r.name == "dpi level count":
        need(n == 2 and _chk_ok(data) and 1 <= data[0] <= P.DPI_LEVELS,
             f"{data.hex(' ')} is not 1-{P.DPI_LEVELS} levels + checksum")
    elif r.name in ("dpi levels", "dpi colours"):
        if need(off % 4 == 0 and n % 4 == 0, "write not aligned to whole levels"):
            for k in range(0, n, 4):
                f = data[k:k + 4]
                i = (off + k) // 4 + 1
                if r.name == "dpi levels":
                    p = _dpi_level_problem(f, sensor)
                    need(p is None, f"level {i} {f.hex(' ')}: {p}")
                else:
                    need(_chk_ok(f), f"level {i} colour {f.hex(' ')}: checksum")
    elif r.name == "led":
        if off == 4 and n == 2:      # 0x58: mode only (LED off)
            need(_chk_ok(data) and data[0] in P.LED_MODE_NAMES,
                 f"mode {data.hex(' ')} (0-3 + complement)")
        elif need(off == 0 and n == 8, "partial LED write"):
            mode, bright = data[4], data[6]
            need(_chk_ok(data[4:6]) and mode in P.LED_MODE_NAMES,
                 f"mode {data[4:6].hex(' ')} (0-3 + complement)")
            if mode:
                need(_chk_ok(data[0:4]), f"colour {data[0:4].hex(' ')}: checksum")
                need(_chk_ok(data[6:8]) and bright in P.BRIGHTNESS,
                     f"brightness {data[6:8].hex(' ')} (a PROTOCOL.md level + complement)")
    elif r.name == "led speed":
        need(n == 2 and _chk_ok(data) and 1 <= data[0] <= 10,
             f"{data.hex(' ')} is not a speed 1-10 + complement")
    elif r.name == "buttons":
        if need(off % 4 == 0 and n % 4 == 0, "write not aligned to whole records"):
            for k in range(0, n, 4):
                f = data[k:k + 4]
                b = P.BUTTONS[(off + k) // 4]
                if need(_chk_ok(f), f"{b} record {f.hex(' ')}: checksum"):
                    p = record_problem(*f[:3])
                    need(p is None, f"{b}: {p}")
    elif r.name.startswith("key slot"):
        if need(off == 0, "write does not start at the slot"):
            p = keyslot_problem(data, exact)
            need(p is None, str(p))
    else:  # macro slot
        if need(off == 0, "write does not start at the slot"):
            p = macro_problem(data, exact, P.MACRO_MAX_EVENTS if exact else MACRO_SLOT_EVENTS)
            need(p is None, str(p))
    return out


def check_writes(writes, sensor):
    """Raise UnsafeWrite unless every write (from a config) is a valid field.

    A button record that points at a key action or macro slot must come with a
    valid write of that slot in the same batch."""
    problems = []
    written = {}
    for w in writes:
        r = region_of(w.addr, len(w.data))
        problems += field_problems(w.addr, w.data, sensor, exact=True)
        written[r.name] = w
    for w in writes:
        r = region_of(w.addr, len(w.data))
        if r.name != "buttons":
            continue
        for k in range(0, len(w.data), 4):
            t, i = w.data[k], w.data[k + 1]
            want = {0x05: f"key slot {i}", 0x06: f"macro slot {i}"}.get(t)
            if want and want not in written:
                problems.append(f"{P.BUTTONS[(w.addr - r.start + k) // 4]} points at {want}, "
                                "which is not written with it")
    if problems:
        raise UnsafeWrite("; ".join(problems))


def check_image(mem, sensor):
    """Problems with the live settings in a memory image (a backup), [] if none.

    Live means what the mouse uses: the rate, the enabled DPI levels, the LED,
    all 16 button records and the key / macro slots they point at. Unused DPI
    levels and slots are not interpreted. Regions missing from `mem` are
    skipped."""
    out = []

    def get(addr, n):
        return mem.get(addr, n)

    def add(addr, data, exact=False):
        if data is not None:
            out.extend(field_problems(addr, data, sensor, exact=exact))

    add(P.ADDR_RATE, get(P.ADDR_RATE, 2))
    cnt = get(P.ADDR_DPI_COUNT, 2)
    add(P.ADDR_DPI_COUNT, cnt)
    if cnt is not None and not field_problems(P.ADDR_DPI_COUNT, cnt, sensor):
        add(P.ADDR_DPI, get(P.ADDR_DPI, 4 * cnt[0]))
        add(P.ADDR_DPI_COLOR, get(P.ADDR_DPI_COLOR, 4 * cnt[0]))
    led = get(P.ADDR_LED, 8)
    add(P.ADDR_LED, led)
    if led is not None and led[4] in (2, 3):
        add(P.ADDR_LED_SPEED, get(P.ADDR_LED_SPEED, 2))
    buttons = get(P.ADDR_BUTTONS, 4 * P.N_BUTTONS)
    add(P.ADDR_BUTTONS, buttons)
    for k in range(0, len(buttons or b""), 4):
        t, i = buttons[k], buttons[k + 1]
        if t == 0x05 and i < P.N_BUTTONS:
            add(P.ADDR_KEYSLOT + P.KEYSLOT_SIZE * i,
                get(P.ADDR_KEYSLOT + P.KEYSLOT_SIZE * i, P.KEYSLOT_SIZE))
        elif t == 0x06 and i < P.N_MACROS:
            base = P.ADDR_MACRO + P.MACRO_SIZE * i
            head = get(base, P.MACRO_HEADER)
            if head is None:
                continue
            n = head[0x1F]
            body = get(base, P.MACRO_HEADER + 5 * n + 4) if 1 <= n <= MACRO_SLOT_EVENTS \
                else head
            if body is None:
                out.append(f"macro slot {i}: incomplete")
            else:
                add(base, body)
    return out
