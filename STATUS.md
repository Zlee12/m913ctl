# Status

Release work for 0.5.0 (safety audit, tests, packaging). Bugs are logged at
the bottom.

## Now

- 0.5.0 is merged and CI is green; it still needs a run on the real mouse
  before it is tagged (see "Hardware check" below).

## Next (owner)

- [ ] **Hardware check** on the wired M913: `m913ctl --dry-run apply`, then
      `m913ctl backup -o factory-0.5.json` and `m913ctl restore -n
      factory-0.5.json` (does a real backup pass the new restore checks?),
      then `m913ctl apply` with a config that changes DPI levels (DPI writes
      were never confirmed on hardware, and the level/count order changed).
- [ ] Tag `v0.5.0` and publish a GitHub release.
- [ ] AUR: after the tag, run `packaging/aur/update.sh` (fills in the sha256,
      regenerates `.SRCINFO`), check it with `namcap`, push to the AUR.
- [ ] GitHub settings: enable private vulnerability reporting (SECURITY.md
      points to it) and protect `main` with the CI checks.
- [ ] Decide: publish on PyPI or not (README installs with pipx from git).
- [ ] Decide: keep the application id `io.github.m913ctl` or move to the
      reverse-DNS form `io.github.Zlee12.m913ctl` before more people install
      it (it names the desktop entry's window class).
- [ ] Decide: add `SPDX-License-Identifier: GPL-3.0-or-later` headers to the
      source files (LICENSE, pyproject, PKGBUILD and README already agree on
      GPL-3.0-or-later; the files themselves carry no notice).
- [ ] Review branch `owner/macro-slots` (bug 18): changes which macro slots
      `apply` writes, so it waits for a hardware check.
- [ ] Test the wireless dongle.
- [ ] Security review 2026-12-28 (bugs 24-27): all four fixed and merged; left for you:
      - The udev rule gives the session user every hidraw node of the mouse or
        dongle (25a7:fa07 / fa08), not only the control interface. It reaches no
        other device. Narrowing it to one interface needs a second rule line and
        a check on the cable and the dongle (their interface numbers).
      - `main` has no branch protection and private vulnerability reporting is
        off (both already listed above); SECURITY.md's fallback covers it until then.

## Done (0.5.0)

- [x] 2026-12-28: bugs 26-29 fixed (wrong-typed config sections refused by the TUI and
      the GTK window; control characters from configs and backups shown escaped
      everywhere; two crashes found on the way). `setuptools` in `requirements-dev.txt`
      is 84.2.1 (was 80.9.0, CVE-2026-59890 and GHSA-xmj3-9gf7-h52w). The
      `[build-system]` floor stays `setuptools>=77`: it is a minimum, not a pin, and
      raising it would refuse distro builds (the AUR's `python -m build
      --no-isolation`) on a system setuptools older than 84.1.0; neither advisory
      touches a Linux build.

- [x] Packet guard and value guard against PROTOCOL.md, fail closed.
- [x] Verified, atomic, private, checksummed backups that are never
      overwritten; strict backup loading; guarded restore with a backup first.
- [x] `--dry-run` for every command; `--device` only accepts an M913 node.
- [x] GTK window refuses root; GUI restore uses the same checks.
- [x] Tests: PROTOCOL.md tables, strict fake mouse, full flows, unplug at every
      write, Hypothesis fuzzing; the packets match 0.4.0's.
- [x] Lint (ruff), types (mypy), shellcheck, desktop-file-validate clean.
- [x] Packaging: complete sdist, AUR recipe with verified tarball, pinned and
      hashed dev tools, GitHub Actions CI with SHA-pinned actions.
- [x] README for new users, CHANGELOG, SECURITY.md.

## Bugs

Severity: high = could write something unintended to the mouse or lose a
backup; medium = wrong result; low = crash or annoyance.

| # | What | Where | Severity | Status |
|---|---|---|---|---|
| 1 | Restore wrote a backup's regions at whatever addresses the file named; addresses above 0xffff wrapped round (e.g. 0x10054 hit the LED field) | `ops.restore_writes`, `protocol.packet` | high | fixed 0.5.0 |
| 2 | `-d/--device` accepted any hidraw node and sent M913 write packets to it | `ops.find_device` | high | fixed 0.5.0 |
| 3 | Backups were not verified, not atomic, world-readable under a usual umask (macros can hold typed text), and `backup -o` or a second backup in the same second overwrote an existing one | `ops.save_backup` | high | fixed 0.5.0 |
| 4 | `raw:` accepted any record type but 05/06, and `dump` printed `raw:` lines for unknown records that `apply` would write back | `model.parse_action`, `model.decode` | medium | fixed 0.5.0 |
| 5 | Restore had no sensor check (a PMW3325 backup on a PMW3335 mouse writes wrong DPI codes) and took no backup first | `ops.restore` | medium | fixed 0.5.0 |
| 6 | Restore wrote button records before the key/macro slots they point at | `ops.restore_writes` | medium | fixed 0.5.0 |
| 7 | DPI count written before the levels; an interrupted write could enable a level not yet written | `model.encode` | low | fixed 0.5.0 |
| 8 | `fire:2` silently became `fire:3:20` | `model.parse_action` | low | fixed 0.5.0 |
| 9 | `brightness = true` was taken as 1; a list as LED mode raised TypeError; non-ASCII macro names broke the TOML dump; DPI values were only checked with a mouse attached | `model.validate` | low | fixed 0.5.0 |
| 10 | Fuzz finds: `[commands]` with a non-table `[buttons]` raised ValueError; a backup with a list as sensor raised TypeError; an empty `type` made a macro with no events | `scripts.split`, `ops.parse_backup`, `model.parse_macro` | low | fixed 0.5.0 |
| 11 | The GUI worker passed on only some exception types; any other left the window busy for good | `gui.worker` | low | fixed 0.5.0 |
| 12 | Config save used a fixed `config.toml.tmp` name, replaced a symlinked config with a plain file, and crashed on a config TOML can't hold | `ops.save_raw` | low | fixed 0.5.0 |
| 13 | `dump` printed LED speeds outside 1-10, macros with media keys and repeat 0, which `apply` then refused | `model.decode`, `model.decode_macro` | low | fixed 0.5.0 |
| 14 | `find` crashed on a malformed `HID_ID` or `bcdDevice` in sysfs | `device.find` | low | fixed 0.5.0 |
| 15 | The sdist carried `tests/test_*.py` without `fakehid`, `ptyshot` or the fixtures, so its tests couldn't run | packaging | low | fixed 0.5.0 |
| 16 | GUI test `test_backup_restore_roundtrip` depended on timing (failed on the first run here); `test_sudo_note` only passed as root | tests | low | fixed 0.5.0 |
| 17 | Non-ASCII digits counted as typeable digits in `type` | `keys.type_text` | low | fixed 0.5.0 |
| 18 | `apply` gives macros slots 0, 1, 2… in config order, even when a button the config doesn't manage uses one of those slots; that button's macro is silently replaced | `model.encode` | medium | open, fix on branch `owner/macro-slots` |
| 19 | Trailing spaces after `type` are dropped (documented; `tap space` works) | `model.parse_macro` | low | open (by design for now) |
| 20 | A manual backup saves the used part of each macro slot only (header + events), not unused tails; restore puts back every byte the mouse uses | `ops.full_backup` | low | open (documented) |
| 21 | The mouse's answer checksum is not checked (0.4.0 design); checking it needs captures from the cable and the dongle first | `protocol.parse_response` | low | open (needs hardware) |
| 22 | A real factory backup holding values outside the PROTOCOL.md tables (say, a brightness byte between levels) needs `restore --force`; the GUI then points to the command line | `safety.check_image` | low | open (needs a real backup to know) |
| 23 | `namcap` not run (not available here) and CI has no Arch container job (couldn't pin an image digest from here) | packaging | low | open |
| 24 | A macro name from the config was shown as Pango markup in the GTK window's Macros list (a name like `<a href=…>` became a clickable link) | `gui.build_macros` | low | fixed 0.5.0 |
| 25 | A backup or config nested thousands of levels deep (under the 1 MiB limit) ended in a RecursionError traceback instead of a refusal | `ops.load_backup`, `ops.load_raw` | low | fixed 0.5.0 |
| 26 | The GTK window and the TUI stop with a traceback at start when a config section has the wrong type (`macros = 5`, `[buttons] button_1 = 5`, `led = "x"`, `events = 5`, `report_rate = "x"`); the command line reports the same files properly. Nothing is sent to the mouse | `gui.build_*`, `edit.describe`, `tui` | low | fixed 0.5.0 (`edit.shape_error`: both refuse at start, `m913ctl: <file>: <why>`, exit 1) |
| 27 | Error texts print some config keys as they are (`commands.<key>: …`), so a config from someone else can put terminal escape codes into an error line; most messages already use `{key!r}` | `scripts.split`, `model` | low | fixed 0.5.0 (`safetext`: C0, DEL and C1 shown as `\x1b` … in the CLI's errors and notes, every TUI line, the GTK window's labels, rows, toasts, banner and dialogs; the keys are escaped where the messages are made too) |
| 28 | "Read mouse" (TUI and GTK) raised IndexError when `[commands]` held a key that isn't `button_N` (`check` already reports such a key) | `edit.merge_from_mouse` | low | fixed 0.5.0 |
| 29 | The TUI's Lighting page crashed on `color = "#ff8800"` (a form `check` accepts) in a terminal that shows the colour swatch, and the GTK window showed it as `##ff8800` with no dot; the GTK DPI page raised ValueError for a `report_rate` number the mouse can't do (`999`) | `tui.draw_led`, `gui.colour_row`, `gui.build_dpi` | low | fixed 0.5.0 |
