"""Operations shared by the command line, the TUI and the GTK window."""

import hashlib
import json
import os
import re
import stat
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import device as D
from . import dpi as dpimod
from . import model as M
from . import protocol as P
from . import safety
from . import scripts as S

LEFT_CLICK = P.field(*M.SIMPLE["left"])
MAX_FILE = 1 << 20  # configs and backups are a few KB; refuse anything over 1 MiB


class OpsError(RuntimeError):
    pass


def state_dir():
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "m913ctl")


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "m913ctl" / "config.toml"


def ensure_state_dir():
    """Create the backup directory private to the user (0700), or refuse one
    that belongs to someone else."""
    d = state_dir()
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        st = os.stat(d)
    except OSError as e:
        raise OpsError(f"{d}: {e.strerror}")
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
        raise OpsError(f"{d} is not a directory of yours; refusing to keep backups there")
    if st.st_mode & 0o077:
        os.chmod(d, 0o700)
    return d


# -- files -----------------------------------------------------------------------

def read_small(path, binary=False):
    """Read a regular file of at most MAX_FILE bytes (no FIFOs or devices)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise
    except OSError as e:
        raise OpsError(f"{path}: {e.strerror}")
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise OpsError(f"{path}: not a regular file")
        if st.st_size > MAX_FILE:
            raise OpsError(f"{path}: too large for an m913ctl file ({st.st_size} bytes)")
        data = f.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise OpsError(f"{path}: too large for an m913ctl file")
    return data if binary else data.decode("utf-8")


def write_file(path, text: str, overwrite: bool):
    """Write text atomically: a private temp file in the same directory,
    fsync, read back and compare, then move it into place.

    overwrite=False never replaces an existing file (backups). overwrite=True
    replaces it, keeping its permissions; a symlink is followed, so a config
    kept in a dotfiles repo stays a symlink. New files are 0600."""
    path = os.fspath(path)
    target = os.path.realpath(path) if overwrite else os.path.abspath(path)
    d = os.path.dirname(target)
    try:
        os.makedirs(d, exist_ok=True)
        mode = 0o600
        if overwrite:
            try:
                mode = stat.S_IMODE(os.stat(target).st_mode)
            except FileNotFoundError:
                pass
        elif os.path.lexists(target):
            raise OpsError(f"{path} already exists; not overwriting it")
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".m913ctl-", suffix=".tmp")
    except OSError as e:
        raise OpsError(f"{path}: {e.strerror}")
    try:
        data = text.encode("utf-8")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if read_small(tmp, binary=True) != data:
            raise OpsError(f"{path}: the file did not read back as written")
        os.chmod(tmp, mode)
        if overwrite:
            os.replace(tmp, target)
        else:
            try:
                os.link(tmp, target)  # atomic, and fails if target exists
            except FileExistsError:
                raise OpsError(f"{path} already exists; not overwriting it")
            except OSError:  # no hard links on this filesystem
                if os.path.lexists(target):
                    raise OpsError(f"{path} already exists; not overwriting it")
                os.rename(tmp, target)
        try:
            dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
    except OSError as e:
        raise OpsError(f"{path}: {e.strerror}")
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    return path


# -- config files ----------------------------------------------------------------

def load_raw(path):
    try:
        text = read_small(path)
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError:
        raise OpsError(f"{path}: not UTF-8 text")
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise OpsError(f"{path}: {e}")


def save_raw(path, raw: dict):
    """Write a config dict back as TOML (comments are not kept)."""
    text = "# managed by m913ctl; `m913ctl actions` lists what goes where\n\n" + M.to_toml(raw)
    try:
        same = tomllib.loads(text) == raw  # never write something that reads back differently
    except tomllib.TOMLDecodeError:
        same = False
    if not same:
        raise OpsError(f"{path}: the config can't be written as TOML faithfully")
    write_file(path, text, overwrite=True)


def settings_from_raw(raw: dict):
    """Config dict -> (validated mouse settings, {button: command})."""
    mouse_raw, scripts = S.split(raw)
    return M.validate(mouse_raw), scripts


# -- device ------------------------------------------------------------------------

def find_device(node=None, sensor=None):
    """-> (dev dict, sensor id or None). sensor overrides detection.

    A node given by hand must be one `find` recognises as an M913 control
    interface: m913ctl never sends its packets to another device."""
    devs = D.find()
    if node:
        real = os.path.realpath(node)
        hit = [d for d in devs if os.path.realpath(d["node"]) == real]
        if not hit:
            raise OpsError(f"{node} is not a Redragon M913 control interface "
                           "(25a7:fa07 / 25a7:fa08, report 8); see `m913ctl list`")
        dev = hit[0]
    else:
        if not devs:
            raise OpsError("no Redragon M913 found (25a7:fa07 / 25a7:fa08). "
                           "Is the dongle or cable plugged in?")
        dev = devs[0]
    if sensor is None and dev.get("bcd") is not None:
        s = D.sensor_from_bcd(dev["bcd"])
        sensor = s if s in (0, 1) else None
    return dev, sensor


def sensor_id(name):
    return dpimod.SENSOR_IDS[name.lower()] if name else None


# -- memory ------------------------------------------------------------------------

def read_settings(m):
    mem = M.Mem()
    for addr, n in M.regions_for_decode():
        mem.put(addr, m.read(addr, n))
    return mem


def read_macro_slot(m, slot, whole=False):
    base = P.ADDR_MACRO + P.MACRO_SIZE * slot
    if whole:
        return m.read(base, P.MACRO_SIZE)
    head = m.read(base, P.MACRO_HEADER)
    n = head[0x1F]
    if not 1 <= n <= 69:
        return head
    return head + m.read(base + P.MACRO_HEADER, 5 * n + 4)


def read_config(m, sensor):
    """What the mouse holds, as a config dict -> (cfg, notes)."""
    mem = read_settings(m)
    macros = {s: read_macro_slot(m, s) for s in M.macro_slots_used(mem)}
    return M.decode(mem, sensor, macros)


BACKUP_FORMAT = "m913ctl-backup"
BACKUP_VERSION = 2   # 2 adds "sha256"; version 1 files (m913ctl <= 0.4) still load
# The regions a backup holds: (address, allowed lengths). Nothing else loads.
_SETTINGS_REGIONS = {0x0000: 0xA0, P.ADDR_KEYSLOT: P.KEYSLOT_SIZE * P.N_BUTTONS}
_MACRO_BASES = [P.ADDR_MACRO + P.MACRO_SIZE * i for i in range(P.N_MACROS)]


@dataclass
class Backup:
    regions: list                # [(addr, bytes)]
    sensor: int | None = None
    bcd: int | None = None
    pid: int | None = None
    version: int = BACKUP_VERSION
    notes: list = field(default_factory=list)


def _digest(b: dict) -> str:
    body = {k: v for k, v in b.items() if k != "sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"))
                          .encode()).hexdigest()


def _macro_len_ok(data):
    if len(data) == P.MACRO_SIZE:
        return True
    if len(data) < P.MACRO_HEADER:
        return False
    n = data[0x1F]
    if 1 <= n <= 69:
        return len(data) == P.MACRO_HEADER + 5 * n + 4
    return len(data) == P.MACRO_HEADER


def parse_backup(b) -> Backup:
    """Check a backup's structure and checksum -> Backup. Raises OpsError.

    Only the regions m913ctl itself saves, at their exact addresses and sizes,
    are accepted, so a damaged or edited file can't aim a restore anywhere else."""
    if not isinstance(b, dict) or b.get("format") != BACKUP_FORMAT:
        raise OpsError("not an m913ctl backup")
    version = b.get("version")
    if version not in (1, 2) or isinstance(version, bool):
        raise OpsError(f"backup format version {version!r} is not supported")
    notes = []
    if version >= 2:
        if b.get("sha256") != _digest(b):
            raise OpsError("the backup's checksum does not match: the file is damaged "
                           "or was edited, so m913ctl won't restore it")
    else:
        notes.append("backup from m913ctl 0.4 or older: no checksum to verify")
    regs = b.get("regions")
    if not isinstance(regs, dict):
        raise OpsError("backup has no regions")
    want = set(_SETTINGS_REGIONS) | set(_MACRO_BASES)
    regions = []
    for key, h in regs.items():
        if not isinstance(key, str) or not re.fullmatch(r"0x[0-9a-f]{4}", key) \
                or not isinstance(h, str) or not re.fullmatch(r"(?:[0-9a-f]{2})*", h):
            raise OpsError(f"backup region {key!r} is malformed")
        addr, data = int(key, 16), bytes.fromhex(h)
        if addr not in want:
            raise OpsError(f"backup has a region at {key}, which m913ctl never saves")
        if addr in _SETTINGS_REGIONS:
            ok = len(data) == _SETTINGS_REGIONS[addr]
        else:
            ok = _macro_len_ok(data)
        if not ok:
            raise OpsError(f"backup region {key} has the wrong size ({len(data)} bytes)")
        regions.append((addr, data))
        want.discard(addr)
    if want:
        raise OpsError("backup is incomplete: missing " +
                       ", ".join(f"{a:#06x}" for a in sorted(want)))

    def hexnum(k, digits):
        v = b.get(k)
        if v is None:
            return None
        if not isinstance(v, str) or not re.fullmatch(f"[0-9a-f]{{{digits}}}", v):
            raise OpsError(f"backup field {k!r} is malformed")
        return int(v, 16)

    sensor = b.get("sensor")
    if sensor is not None and (type(sensor) is not int or sensor not in dpimod.SENSORS):
        raise OpsError("backup field 'sensor' is malformed")
    return Backup(regions=sorted(regions), sensor=sensor, bcd=hexnum("bcd", 4),
                  pid=hexnum("pid", 4), version=version, notes=notes)


def full_backup(m, dev, sensor, whole_slots=()):
    """Settings, key slots and macros. Macro slots in `whole_slots` (the ones
    about to be overwritten) are saved in full so a restore is byte-exact."""
    regions = {}
    for addr, n in M.regions_for_decode():
        regions[addr] = m.read(addr, n)
    for slot in range(P.N_MACROS):
        regions[P.ADDR_MACRO + P.MACRO_SIZE * slot] = read_macro_slot(
            m, slot, slot in whole_slots)
    b = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "pid": f"{dev['pid']:04x}" if dev.get("pid") else None,
        "bcd": f"{dev['bcd']:04x}" if dev.get("bcd") is not None else None,
        "sensor": sensor,
        "regions": {f"{a:#06x}": d.hex() for a, d in sorted(regions.items())},
    }
    b["sha256"] = _digest(b)
    return b


_BACKUP_NAME = re.compile(r"backup-(\d{8}-\d{6})(?:-(\d+))?\.json")


def save_backup(b, path=None):
    """Verify a backup, then write it atomically and privately (0600). Never
    overwrites a file. Without a path it goes to state_dir() under a new name."""
    parsed = parse_backup(b)  # never save something restore would refuse
    text = json.dumps(b, indent=1) + "\n"
    if parse_backup(json.loads(text)).regions != parsed.regions:
        raise OpsError("backup did not survive a round trip through JSON")
    if path is not None:
        return write_file(path, text, overwrite=False)
    d = ensure_state_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for k in range(1, 1000):
        name = f"backup-{stamp}.json" if k == 1 else f"backup-{stamp}-{k}.json"
        p = os.path.join(d, name)
        if os.path.lexists(p):
            continue
        try:
            return write_file(p, text, overwrite=False)
        except OpsError:
            if not os.path.lexists(p):
                raise
    raise OpsError(f"{d}: too many backups in one second")


def list_backups():
    """Saved backups, oldest first (so [0] is the baseline / earliest)."""
    d = state_dir()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    out = []
    for n in names:
        m = _BACKUP_NAME.fullmatch(n)
        p = os.path.join(d, n)
        if not m:
            continue
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
        out.append(((m.group(1), int(m.group(2) or 1)), {"path": p, "name": n, "when": when}))
    return [b for _, b in sorted(out, key=lambda x: x[0])]


def make_backup(m, dev, sensor, path=None):
    """Read a full backup off the mouse and save it. Returns the file path."""
    return save_backup(full_backup(m, dev, sensor), path)


def restore_check(backup: Backup, sensor):
    """What would make restoring this backup unsafe -> [problem]. Empty = fine.

    The sensor must match (DPI codes differ between sensors), and the live
    settings in the backup must all be values PROTOCOL.md documents."""
    problems = []
    if backup.sensor is not None and sensor is not None and backup.sensor != sensor:
        problems.append(
            f"the backup is from a {dpimod.SENSORS.get(backup.sensor)} mouse, this one has a "
            f"{dpimod.SENSORS.get(sensor)}: its DPI codes would mean something else")
    s = backup.sensor if backup.sensor is not None else sensor
    problems += safety.check_image(M.Mem(dict(backup.regions)), s)
    return problems


def restore_plan(m, backup: Backup, sensor):
    """-> ([(Write, current)] that differ, [problem])"""
    return diff(m, restore_writes(backup.regions)), restore_check(backup, sensor)


def restore(m, backup, sensor=None, dev=None, force=False, todo=None):
    """Write a backup back to the mouse, safely.

    Refuses (OpsError) when restore_check finds a problem, unless force. Saves
    a backup of the mouse's current state first, then writes and reads back.
    -> (changed, failures, path of the backup taken first or None)."""
    if not isinstance(backup, Backup):
        backup = Backup(regions=list(backup))
    problems = restore_check(backup, sensor)
    if problems and not force:
        raise OpsError("not restoring this backup: " + "; ".join(problems) +
                       ". Check it with `m913ctl restore -n`; `--force` restores it anyway")
    if todo is None:
        todo = diff(m, restore_writes(backup.regions))
    if not todo:
        return 0, [], None
    if getattr(m, "dry_run", False):
        raise OpsError(f"dry run: {len(todo)} block(s) differ; nothing was written")
    pre = None
    if dev is not None:
        slots = {(w.addr - P.ADDR_MACRO) // P.MACRO_SIZE for w, _ in todo
                 if w.addr >= P.ADDR_MACRO}
        pre = save_backup(full_backup(m, dev, sensor, slots))
    bad = write_and_verify(m, [w for w, _ in todo])
    return len(todo), bad, pre


def diff(m, writes):
    """Keep only the writes whose bytes differ from what the mouse holds."""
    todo = []
    for w in writes:
        cur = m.read(w.addr, len(w.data))
        if cur != w.data:
            todo.append((w, cur))
    return todo


def button_matrix_after(m, writes):
    mat = bytearray(m.read(P.ADDR_BUTTONS, 4 * P.N_BUTTONS))
    for w in writes:
        for i, v in enumerate(w.data):
            a = w.addr + i - P.ADDR_BUTTONS
            if 0 <= a < len(mat):
                mat[a] = v
    return bytes(mat)


def left_click_survives(m, writes):
    mat = button_matrix_after(m, writes)
    return any(mat[i:i + 4] == LEFT_CLICK for i in range(0, len(mat), 4))


def coalesce_buttons(m, todo):
    """Send button records as 8-byte packets
    aligned on 0x60, filling the neighbour record with what the mouse has."""
    end = P.ADDR_BUTTONS + 4 * P.N_BUTTONS
    btn = [w for w, _ in todo if P.ADDR_BUTTONS <= w.addr < end]
    if not btn:
        return todo
    out = [(w, c) for w, c in todo if not P.ADDR_BUTTONS <= w.addr < end]
    before = m.read(P.ADDR_BUTTONS, 4 * P.N_BUTTONS)
    after = button_matrix_after(m, btn)
    for k in range(0, len(after), 8):
        if after[k:k + 8] != before[k:k + 8]:
            names = [w.label for w in btn if k <= w.addr - P.ADDR_BUTTONS < k + 8]
            out.append((M.Write(" + ".join(names), P.ADDR_BUTTONS + k, after[k:k + 8], 8),
                        before[k:k + 8]))
    return out


def reserved_macro_slots(m, settings):
    """Macro slots used by buttons the config leaves alone: apply must not
    overwrite them, or those buttons would silently play another macro."""
    managed = set(settings.get("buttons", {}))
    mat = m.read(P.ADDR_BUTTONS, 4 * P.N_BUTTONS)
    used = set()
    for i, b in enumerate(P.BUTTONS):
        rec = mat[4 * i:4 * i + 4]
        if b not in managed and M._ok(rec) and rec[0] == 0x06 and rec[1] < P.N_MACROS:
            used.add(rec[1])
    return used


def plan(m, settings, sensor):
    """Settings -> [(Write, current bytes)] that actually need writing."""
    writes = M.encode(settings, sensor, reserved_macro_slots(m, settings))
    return coalesce_buttons(m, diff(m, writes))


def write_and_verify(m, writes):
    for w in writes:
        m.write(w.addr, w.data, w.chunk)
    bad = []
    for w in writes:
        got = m.read(w.addr, len(w.data))
        if got != w.data:
            bad.append((w, got))
    return bad


def execute(m, dev, sensor, todo, backup=True):
    """Back up, write, verify. -> (backup path or None, [(Write, got)] failures).

    The backup is verified and on disk before the first write; if it can't be
    saved, nothing is written."""
    if getattr(m, "dry_run", False):
        raise OpsError(f"dry run: {len(todo)} field(s) differ; nothing was written")
    path = None
    if backup:
        slots = {(w.addr - P.ADDR_MACRO) // P.MACRO_SIZE for w, _ in todo
                 if w.addr >= P.ADDR_MACRO}
        path = save_backup(full_backup(m, dev, sensor, slots))
    return path, write_and_verify(m, [w for w, _ in todo])


# Fields restore puts back, written in the same packet layout as apply.
# Bytes m913ctl never writes (e.g. the active DPI index) are left alone.
SETTINGS_FIELDS = [
    ("report rate", P.ADDR_RATE, 2, P.MAX_CHUNK),
    ("dpi levels", P.ADDR_DPI, 4 * P.DPI_LEVELS, 8),
    ("dpi level count", P.ADDR_DPI_COUNT, 2, P.MAX_CHUNK),   # after the levels
    ("dpi colours", P.ADDR_DPI_COLOR, 4 * P.DPI_LEVELS, 8),
    ("led", P.ADDR_LED, 8, 8),
    ("led speed", P.ADDR_LED_SPEED, 2, P.MAX_CHUNK),
] + [(f"buttons {P.ADDR_BUTTONS + k:#06x}", P.ADDR_BUTTONS + k, 8, 8)
     for k in range(0, 4 * P.N_BUTTONS, 8)]


def restore_writes(regions):
    """Backup regions -> writes. Key and macro slots go first and the button
    records last (as `apply` does), so an interrupted restore never leaves a
    button pointing at a slot that hasn't been written yet."""
    mem = M.Mem(dict(regions))
    slots, settings = [], []
    for addr, data in regions:
        if P.ADDR_KEYSLOT <= addr < P.ADDR_MACRO:
            for off in range(0, len(data), P.KEYSLOT_SIZE):
                a = addr + off
                slots.append(M.Write(f"key slot {(a - P.ADDR_KEYSLOT) // P.KEYSLOT_SIZE}",
                                     a, data[off:off + P.KEYSLOT_SIZE]))
        elif addr >= P.ADDR_MACRO:
            slots.append(M.Write(f"macro slot {(addr - P.ADDR_MACRO) // P.MACRO_SIZE}",
                                 addr, data))
    for label, addr, n, chunk in SETTINGS_FIELDS:
        data = mem.get(addr, n)
        if data is not None:
            settings.append(M.Write(label, addr, data, chunk))
    for w in slots + settings:  # structure only; restore_check judges the values
        try:
            safety.region_of(w.addr, len(w.data))
        except safety.UnsafeWrite as e:
            raise OpsError(f"not restoring: {e}") from None
    return slots + settings


def load_backup(path) -> Backup:
    try:
        b = json.loads(read_small(path))
    except FileNotFoundError:
        raise OpsError(f"{path}: no such file")
    except (UnicodeDecodeError, ValueError) as e:
        raise OpsError(f"{path}: not a backup ({e})")
    try:
        return parse_backup(b)
    except OpsError as e:
        raise OpsError(f"{path}: {e}")
