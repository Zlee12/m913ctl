# Security

## Reporting a problem

Please report security problems privately, through GitHub's **Report a
vulnerability** button on the repository's Security tab. If that button is
missing, open an issue that only asks for a private contact, without details.
Only the latest release gets fixes.

## What counts

- Anything that makes m913ctl send the mouse a packet or value outside what
  [PROTOCOL.md](PROTOCOL.md) documents, write outside the documented memory
  fields, or talk to a device that is not an M913.
- A config, macro or backup file that makes m913ctl run a program, read or
  write files it shouldn't, or crash in a way that leaves the mouse
  half-written.
- The udev rule granting access to anyone but the local session's user, or to
  any other device.

## How m913ctl is built to stay safe

- **No privileges.** It runs as your user; the udev rule grants access with
  `uaccess` to the user of the active local session, for `25a7:fa07` and
  `25a7:fa08` only. The GTK window refuses to start as root.
- **Fail closed.** Every packet passes `m913ctl/safety.py` before it is sent:
  known request shapes only, and memory writes only inside one documented
  field. Every config value is checked against the protocol tables before
  anything is written. `--dry-run` blocks writes at the transport.
- **No execution.** Macros and `[commands]` become key events stored on the
  mouse; m913ctl never runs them. The only program it starts is your
  `$EDITOR`, from the terminal UI, on a private temporary file.
- **Files.** Backups are verified before saving, written atomically with mode
  0600, carry a SHA-256 checksum and are never overwritten. Loading accepts
  regular files under 1 MiB, and a backup's regions only at the addresses
  m913ctl saves.
