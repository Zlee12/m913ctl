# Changelog

All notable changes to m913ctl are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/), and the project uses
[semantic versioning](https://semver.org/).

## 0.5.0

Safety and release hardening. The packets a valid config sends are the same
as in 0.4.0, except that DPI levels are now written before their count (the
order mouse_m908 uses).

### Safety
- Every packet is checked before it is sent: only the requests m913ctl uses,
  a valid frame and checksum, and memory writes only inside one field that
  PROTOCOL.md documents. Nothing can switch this off.
- Every value a config produces is checked against PROTOCOL.md: report rate,
  DPI codes for the sensor, LED mode, brightness and speed, button records,
  key actions and macros. If anything fails, nothing is written.
- `raw:` button actions only take records PROTOCOL.md documents. `dump` leaves
  records it doesn't understand out (with a note), so applying a dump never
  writes them back.
- `--dry-run` / `-n` before any command (or `M913CTL_DRY_RUN=1`) refuses memory
  writes at the transport, for the TUI and GUI too.
- `-d/--device` only accepts a node `m913ctl list` recognises as an M913.

### Backups and restore
- Backups carry a SHA-256 checksum (format version 2; version 1 files still
  restore), are checked before they are saved, written atomically, readable
  only by you, and never overwritten (also with `backup -o`). Two backups in
  the same second no longer replace each other.
- `restore` accepts only the regions m913ctl saves, at their exact addresses.
  It refuses a damaged or edited file, a backup from the other sensor and one
  with values it can't check; `--force` overrides the last two. It backs up
  the current state first and writes slots before the buttons that use them.
- The GTK Restore button follows the same rules.

### Other
- The GTK window refuses to run as root.
- The GTK window shows macro names as plain text: a name from a config file
  was read as Pango markup, so it could show a clickable link.
- A backup or config nested thousands of levels deep is refused with a normal
  error instead of a Python traceback (RecursionError).
- The TUI and the GTK window refuse a config whose sections have the wrong type
  (`macros = 5`, `button_1 = 5`, `led = "x"`, …) at start, with a message like
  `m913ctl check` gives, instead of a Python traceback.
- Control characters (C0, C1, DEL) from a config or a backup are shown escaped
  (`\x1b`) in error messages, the TUI and the GTK window, so a file from someone
  else can't send terminal escape sequences or fake a line of output.
- The TUI no longer crashes on a `#ff8800` style colour, "Read mouse" no longer
  fails on a `[commands]` key that isn't a button, and the GTK window opens a
  config with a report rate the mouse can't do (the banner says why).
- Development tools: setuptools 84.2.1 (CVE-2026-59890, GHSA-xmj3-9gf7-h52w).
- Configs are saved atomically; a symlinked config stays a symlink.
- Stricter config checks: booleans aren't numbers, DPI values neither sensor
  can do are caught by `check`, `fire:N` without a speed and duplicate combo
  keys are errors, macro names are ASCII.
- New `m913ctl udev-rule` prints the udev rule for pip installs.
- README rewritten for new users: supported devices, install, udev,
  uninstall, troubleshooting.
- Tests: protocol tables, a strict fake mouse, every command end to end,
  interrupted writes, Hypothesis fuzzing; CI on GitHub Actions.

## 0.4.0

- The GTK app now has a **Restore** button: roll the mouse back to any saved
  backup in one click, with the earliest one marked as the baseline.
- On first connect the app quietly saves a baseline backup of the mouse's
  current settings, so there is always something to restore to.

## 0.3.0

- Side-button commands are now stored entirely on the mouse as a typed macro
  (types the command and presses Enter), instead of sending F13–F24 for a
  Hyprland bind. Works on any Wayland or X11 desktop with nothing running.
- Config section renamed `[scripts]` → `[commands]` (`[scripts]` still accepted).
- Removed the background daemon, the systemd user service and the Hyprland
  bind generator.
- The config checker enforces the mouse's per-button macro limit (~31 typed
  characters) and reports a clear error for a command that won't fit.

## 0.2.0

- Added a terminal UI (`m913ctl tui`) and a GTK window (`m913ctl gui`) with a
  clickable drawing of the mouse.
- LED "rainbow" mode (formerly "neon"); working colour picker.

## 0.1.0

- First release: read, dump, backup, apply and restore the M913's onboard
  settings (buttons, key actions, combos, media keys, macros, DPI, report
  rate, lighting) over hidraw, with diff-only writes and read-back verify.
