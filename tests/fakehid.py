"""A fake Redragon M913 on a fake hidraw node, for running every flow with no
mouse attached.

`FakeM913` answers HID feature reports the way the mouse does (PROTOCOL.md):
requests are 17-byte feature reports with ID 8; answers come back as input
report 9 on the same node, with the data filled in. It is deliberately strict:
any packet that is not a well-formed request, any memory write outside the
fields PROTOCOL.md documents (its own copy of that map, so the safety module is
not tested against itself) and any write that crosses a field edge is recorded
in `violations`. Tests assert that list stays empty.

Faults can be injected: the mouse going away after N writes, not answering,
rejecting a write, or reading back something else than was written.

`fake_mouse(hw)` patches os.open / fcntl.ioctl / device.find so that
`/dev/hidraw9` is this fake; `fake_sysfs(...)` builds a /sys/class/hidraw tree.
"""

import contextlib
import errno
import os
import socket
from pathlib import Path
from unittest import mock

from m913ctl import device as D

NODE = "/dev/hidraw9"

# PROTOCOL.md "Fields": (start, size) of every writable field, typed in again
# from the table rather than imported.
PROTOCOL_FIELDS = (
    [(0x00, 2), (0x02, 2), (0x0C, 20), (0x2C, 20), (0x54, 8), (0x5C, 2), (0x60, 64)]
    + [(0x100 + 0x20 * i, 0x20) for i in range(16)]
    + [(0x300 + 0x180 * i, 0x180) for i in range(16)]
)
MEMORY = 0x2000


def chk(data):
    return (0x55 - sum(data)) & 0xFF


def fld(*b):
    return bytes(b) + bytes([chk(b)])


def hidiocsfeature(n):
    return (3 << 30) | (n << 16) | (ord("H") << 8) | 0x06


def factory_memory():
    """A plausible out-of-the-box M913 (PMW3335): every live field valid."""
    mem = bytearray(b"\xff" * MEMORY)
    mem[0x00:0x02] = fld(1)                      # 1000 Hz
    mem[0x02:0x04] = fld(5)                      # 5 DPI levels
    mem[0x04:0x06] = fld(1)                      # active level 2
    mem[0x06:0x0C] = bytes(6)
    codes = [9, 18, 38, 76, 153]                 # 800 1600 3200 6400 12800 (PMW3335)
    mem[0x0C:0x20] = b"".join(fld(c, c, 0) for c in codes)
    mem[0x20:0x2C] = bytes(12)
    cols = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 0, 255)]
    mem[0x2C:0x40] = b"".join(fld(*c) for c in cols)
    mem[0x40:0x54] = bytes(20)
    mem[0x54:0x5C] = fld(255, 0, 0) + fld(1) + fld(255)   # static red, brightest
    mem[0x5C:0x5E] = fld(3)
    mem[0x5E:0x60] = bytes(2)
    recs = {"left": (1, 1, 0), "right": (1, 2, 0), "middle": (1, 4, 0),
            "button_1": (1, 8, 0), "button_2": (1, 0x10, 0), "fire": (2, 1, 0)}
    order = ["button_1", "button_2", "button_3", "button_4", "button_5", "button_6",
             "right", "left", "button_7", "button_8", "middle", "fire",
             "button_9", "button_10", "button_11", "button_12"]
    for i, b in enumerate(order):
        mem[0x60 + 4 * i:0x64 + 4 * i] = fld(*recs.get(b, (0, 0, 0)))
    mem[0xA0:0x100] = bytes(0x60)
    mem[0x100:0x300] = bytes(0x200)
    return mem


class FakeM913:
    def __init__(self, ack_writes=True, mem=None, answer_id=0x09):
        self.mem = bytearray(factory_memory() if mem is None else mem)
        self.ack = ack_writes
        self.answer_id = answer_id
        self.ours, self.theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.ours.setblocking(False)
        self.sent = []          # every packet, as bytes
        self.violations = []    # what a strict mouse would have choked on
        self.writes_left = None  # unplug after this many memory writes
        self.silent = False     # mouse asleep: no answers at all
        self.nack = set()       # write addresses answered with status 1
        self.corrupt = {}       # addr -> byte value that address reads back as
        self.gone = False

    # -- helpers for tests --
    def writes(self):
        return [p for p in self.sent if p[1] == 0x07]

    def violate(self, why, p):
        self.violations.append(f"{why}: {bytes(p).hex(' ')}")

    def close(self):
        for s in (self.ours, self.theirs):
            try:
                s.close()
            except OSError:
                pass

    # -- the ioctl the driver sends --
    def ioctl(self, fd, req, buf):
        if self.gone:
            raise OSError(errno.ENODEV, "No such device")
        p = bytes(buf)
        self.sent.append(p)
        if req != hidiocsfeature(len(p)):
            self.violate("not HIDIOCSFEATURE", p)
        if len(p) != 17 or p[0] != 0x08:
            self.violate("not a 17-byte report 8", p)
            return 0
        if chk(p[:16]) != p[16]:
            self.violate("bad checksum", p)
            return 0
        cmd, status, addr, n = p[1], p[2], (p[3] << 8) | p[4], p[5]
        if status or n > 10 or cmd not in (0x01, 0x02, 0x03, 0x04, 0x07, 0x08):
            self.violate("malformed request", p)
            return 0
        resp = bytearray(p)
        resp[0] = self.answer_id
        if cmd == 0x07:
            if self.writes_left is not None:
                if self.writes_left <= 0:
                    self.gone = True
                    raise OSError(errno.ENODEV, "No such device")
                self.writes_left -= 1
            fit = [s for s, size in PROTOCOL_FIELDS if s <= addr and addr + n <= s + size]
            if n < 1 or not fit:
                self.violate("write outside the PROTOCOL.md fields", p)
            if addr in self.nack:
                resp[2] = 0x01
            else:
                self.mem[addr:addr + n] = p[6:6 + n]
            if not self.ack and addr not in self.nack:
                return 0
        elif cmd == 0x08:
            if n < 1 or addr + n > MEMORY:
                self.violate("read outside memory", p)
            data = bytearray(self.mem[addr:addr + n])
            for a, v in self.corrupt.items():
                if addr <= a < addr + n:
                    data[a - addr] = v
            resp[6:6 + n] = data
        elif cmd == 0x04:
            resp[6] = 7
        if self.silent:
            return 0
        resp[16] = chk(resp[:16])
        self.theirs.send(bytes(resp))
        return 0


@contextlib.contextmanager
def fake_mouse(hw, pid=0xFA07, bcd=0x1000, node=NODE):
    """Make `node` the fake mouse for device.Mouse and device.find."""
    real_open = os.open

    def fake_open(path, flags, *a, **kw):
        if path == node:
            if hw.gone:
                raise FileNotFoundError(errno.ENOENT, "No such file", path)
            return os.dup(hw.ours.fileno())
        return real_open(path, flags, *a, **kw)

    dev = {"node": node, "pid": pid, "iface": "1", "bcd": bcd}
    with mock.patch.object(D.os, "open", fake_open), \
            mock.patch.object(D.fcntl, "ioctl", hw.ioctl), \
            mock.patch.object(D, "find", lambda *a: [dev] if not hw.gone else []):
        try:
            yield dev
        finally:
            hw.close()


def fake_sysfs(root, devices):
    """Build root/class/hidraw* like the kernel does.

    devices: [(n, vid, pid, iface, report_descriptor, bcd)]; returns the class dir."""
    for n, vid, pid, iface, desc, bcd in devices:
        usb = Path(root, "devices", f"usb{n}")
        hid = usb / f"1-{n}:1.{iface}" / f"0003:{vid:04X}:{pid:04X}.000{n}"
        hid.mkdir(parents=True)
        if bcd is not None:
            (usb / "bcdDevice").write_text(f"{bcd}\n")
        (hid / "uevent").write_text(f"HID_ID=0003:0000{vid:04X}:0000{pid:04X}\n")
        (hid / "report_descriptor").write_bytes(desc)
        cls = Path(root, "class", f"hidraw{n}")
        cls.mkdir(parents=True)
        os.symlink(hid, cls / "device")
    return os.path.join(root, "class")
