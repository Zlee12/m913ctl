# m913ctl

**Configure a Redragon M913 gaming mouse on Linux — buttons, macros, DPI and
lighting — without the Windows software.**

![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![Platform: Linux](https://img.shields.io/badge/platform-Linux-informational.svg)

> [!IMPORTANT]
> Unofficial project. It is **not affiliated with, authorised by or endorsed
> by Redragon**, and is not supported by them in any way. It contains no
> vendor code or files.

> [!CAUTION]
> This writes directly to your mouse's onboard memory. A bad or interrupted
> write can misconfigure the mouse or, in the worst case, leave it unusable.
> There is **no warranty, especially against damage to the hardware** — use it
> at your own risk. Make a backup first (see [Backup and
> restore](#backup-and-restore)) and keep it safe.

The M913 is a 16-button mouse whose buttons, macros, DPI and RGB can only be
set from a Windows app. m913ctl does it from Linux instead. It writes your
settings into the mouse's own memory, so they stick on any computer — no
driver, no background process.

- One config file, three ways to edit it: the command line, a terminal UI
  (`m913ctl tui`) and a GTK app (`m913ctl gui`).
- Bind buttons to clicks, keys, combos, media keys, macros or DPI steps. A
  side button can also type a shell command for you — that lives on the mouse
  too, so it needs nothing running and works on any desktop.
- Cable or 2.4 GHz dongle.
- Careful by default: it backs up before writing, only changes the fields you
  set, refuses any value it can't check against the protocol notes, and reads
  everything back to confirm. `restore` undoes a bad write.
- Pure-Python core, standard library only, no root.

<p align="center">
  <img src="docs/screenshots/gui-buttons.png" width="49%" alt="GTK window: click a button on the drawing of the mouse">
  <img src="docs/screenshots/gui-buttons-dark.png" width="49%" alt="The same window in dark mode">
</p>
<p align="center">
  <img src="docs/screenshots/gui-edit.png" width="32%" alt="Setting a side button to run a command">
  <img src="docs/screenshots/gui-lighting.png" width="32%" alt="Lighting page">
  <img src="docs/screenshots/gui-macro.png" width="32%" alt="Editing a macro">
</p>
<p align="center">
  <img src="docs/screenshots/tui-buttons.png" width="80%" alt="Terminal UI">
</p>

Protocol notes are in [PROTOCOL.md](PROTOCOL.md), which also lists what
[mouse_m908](https://github.com/dokutan/mouse_m908) gets wrong for this mouse.

## Supported devices

| | |
|---|---|
| Mouse | Redragon **M913**, and nothing else |
| USB IDs | `25a7:fa08` cable, `25a7:fa07` 2.4 GHz dongle |
| Sensors | PMW3335 (bcdDevice `1xxx`) and PMW3325 (`0xxx`), detected automatically |
| Tested | a wired M913 with a PMW3335 (bcdDevice `1333`). The wireless dongle is **untested** |
| System | Linux, Python 3.11 or newer; the udev rule needs systemd-logind or elogind |

m913ctl only ever talks to a device with those IDs that has the M913's
control interface; it refuses any other `/dev/hidraw` node. Other Redragon
mice use different protocols and are not supported.

## Install

### Arch Linux

```sh
git clone https://github.com/Zlee12/m913ctl && cd m913ctl
makepkg -si
```

That builds the package from the checkout (running the tests) and installs
it with the udev rule. Then re-plug the cable or dongle (or run
`sudo udevadm control --reload && sudo udevadm trigger`). For the GTK window
also install `python-gobject gtk4 libadwaita python-cairo` (pacman lists them
as optional dependencies).

### Any distribution (pipx or pip)

```sh
pipx install git+https://github.com/Zlee12/m913ctl
# for the GTK window, let it see your distribution's GTK bindings:
#   pipx install --system-site-packages git+https://github.com/Zlee12/m913ctl
```

Then install the udev rule (next section). The GTK window needs your
distribution's PyGObject, GTK 4, libadwaita and pycairo packages.

### Without installing

From a checkout: `python -m m913ctl …`. You still need the udev rule.

## udev rule (access without root)

The rule gives the user logged in at the computer access to the M913, and
only to it:

```
KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="25a7", ATTRS{idProduct}=="fa07|fa08", TAG+="uaccess"
```

`uaccess` grants an ACL to the user of the active local session only, so
other users and SSH-only logins get nothing, and no file is made
world-writable. The
Arch package installs it to `/usr/lib/udev/rules.d/`. For any other install:

```sh
m913ctl udev-rule | sudo tee /etc/udev/rules.d/70-m913ctl.rules >/dev/null
sudo udevadm control --reload && sudo udevadm trigger
```

then re-plug the mouse. `m913ctl list` should now show it, and
`getfacl /dev/hidrawN` should list your user. Never run m913ctl with sudo
instead: the GTK window refuses to start as root.

## First steps

```sh
m913ctl list                     # find the mouse
m913ctl backup -o factory.json   # keep this file: your mouse as it came
m913ctl dump -o ~/.config/m913ctl/config.toml   # start from what it holds now
$EDITOR ~/.config/m913ctl/config.toml
m913ctl check                    # validate, no mouse needed
m913ctl apply -n                 # show what would change
m913ctl apply                    # back up, write, read back
```

Or open `m913ctl gui` / `m913ctl tui` and click through the same steps.

## Use

The config lives in `~/.config/m913ctl/config.toml` unless you name another
file.

```sh
m913ctl tui                      # terminal UI
m913ctl gui                      # GTK window
m913ctl list                     # find the mouse
m913ctl info                     # sensor, rate, DPI level, battery
m913ctl dump -o mine.toml        # current active profile as a config
m913ctl check config.toml        # validate, no mouse needed
m913ctl apply -n config.toml     # show what would change
m913ctl apply config.toml        # back up, write, verify
m913ctl restore ~/.local/state/m913ctl/backup-….json
m913ctl actions | keys | presets | dpi-values | udev-rule
m913ctl --dry-run <command>      # never write to the mouse, whatever the command
```

Writes go to the profile currently selected with the button on the mouse.

## Backup and restore

Every `apply` saves a backup of the mouse's current state **before** it writes
anything, as a timestamped JSON file under `~/.local/state/m913ctl/`:

```
~/.local/state/m913ctl/backup-20261106-130500.json
```

A backup holds every field m913ctl manages — every button, key action,
macro, DPI level, report rate and the lighting — exactly as the mouse held it
at that moment. You can also make one by hand at any time:

```sh
m913ctl backup                   # -> ~/.local/state/m913ctl/backup-<time>.json
m913ctl backup -o original.json  # ...or wherever you want it
```

Backups are checked before they are saved, written atomically and readable
only by you (0600), carry a SHA-256 checksum, and are never overwritten.

To put a saved state back on the mouse:

```sh
m913ctl restore ~/.local/state/m913ctl/backup-20261106-130500.json
m913ctl restore -n original.json   # dry run: show what would change first
```

`restore` backs up the current state first, writes the backup's fields, then
reads them back to confirm. It refuses a file whose checksum doesn't match, a
backup from a mouse with the other sensor (its DPI codes mean something
else), and one holding values m913ctl can't check against PROTOCOL.md; it
lists the reasons, and `--force` restores the last two kinds anyway. The GTK
app has a **Restore** button for the same thing, and saves a baseline backup
automatically the first time it talks to the mouse.

**Keep your very first backup.** Before you change anything, run `m913ctl
backup -o factory.json` and store it somewhere safe. That file is your mouse's
original, out-of-the-box state; `m913ctl restore factory.json` returns the
mouse to it whenever you want. (m913ctl can't reset the mouse to Redragon's
defaults on its own — it can only restore a backup you made, so make that one
early.)

## Config

See [examples/config.toml](examples/config.toml). In short:

```toml
report_rate = 1000

[dpi]
levels = [800, 1600, 3200]
colors = ["ff0000", "00ff00", "0000ff"]

[led]
mode = "breathing"   # off static breathing rainbow
color = "ff00ff"
brightness = 6       # 1-10

[buttons]
button_1 = "back"
button_3 = "combo:ctrl+c"
button_7 = "media:play_pause"
button_10 = "macro:greeting"

[macros.greeting]
delay = 15
events = ["type Hello,", "tap space", "type world!", "delay 100", "tap enter"]
```

Only what you list is written; everything else on the mouse stays as it is.

Buttons: `left right middle fire button_1 … button_12`. Actions:
`left right middle back forward none dpi_loop dpi_up dpi_down double_click
triple_click fire:<times>:<speed> rate_switch led_toggle profile_switch
key:<key> combo:<a>+<b> media:<name> macro:<name>`. `raw:<3 bytes>` takes
only records PROTOCOL.md documents. `m913ctl actions` and `m913ctl keys` list
everything.

### Typed commands

The mouse can only send input, so it can't run a program by itself. A
`[commands]` entry stores, on the mouse, a macro that **types** the command
and presses Enter. Press the button with a terminal focused and it types the
command for you:

```toml
[commands]
button_12 = "preset:system_update"   # types: sudo pacman -Syu <Enter>
button_6  = "systemctl suspend"
```

Because it's just a stored macro, this works on GNOME, KDE, Hyprland, Sway,
niri or X11 with nothing running. `m913ctl presets` lists the built-in ones.
m913ctl itself never runs the command; the mouse only types it.

**What to know about typed commands:**

- They type into **whatever window has focus** — open a terminal first. The
  mouse has no idea what's on screen; it just types.
- One button holds about **31 plain characters**, fewer with capitals or
  symbols (each needs an extra Shift press). The mouse stores a macro of at
  most 64 key events per slot. m913ctl works out the length and **refuses a
  command that won't fit**, with a clear error — so a short `sudo pacman -Syu`
  is fine, but `wpctl set-mute @DEFAULT_AUDIO_SOURCE@ toggle` is too long.
- The mouse has **16 macro slots total**, shared between typed commands and
  ordinary `[macros]`.
- The macro uses a US keyboard layout. On another layout the mouse still sends
  the same key positions, so symbols may come out differently.

For anything longer, for launching GUI apps, or for a shell alias, put the
long command behind a short one — e.g. make a shell function `up` and type
`up` — or bind a key/macro to the button and set the shortcut up in your
desktop.

### Macros

Macro events: `down`, `up`, `tap`, `combo`, `type` (US layout) and `delay`.
Use `repeat = 3`, `"hold"` or `"until_key"` to repeat a macro. A macro holds
up to **64 key events** (≈31 typed characters), and the mouse has **16 macro
slots**. The checker refuses a macro that leaves a key held down. It also
refuses a config that would leave no button doing left click, unless you pass
`--force`. Trailing spaces after `type` are dropped; use `tap space`.

## What m913ctl refuses to send

Before anything reaches the mouse, every packet is checked: only the requests
m913ctl uses, a correct frame and checksum, and memory writes only inside one
field that [PROTOCOL.md](PROTOCOL.md) documents. Every value a config
produces is checked too: report rates, DPI codes for your sensor, LED modes,
brightness levels and speeds, button records, key actions and macros. If a
check fails, nothing is written. `--dry-run` (or `M913CTL_DRY_RUN=1`) blocks
memory writes at the lowest level, for every command including the TUI and
GUI.

## Uninstall

1. Optional: put the mouse back the way it came with `m913ctl restore
   factory.json`. Its settings live on the mouse and stay there otherwise.
2. Remove the program: `sudo pacman -R m913ctl` (Arch package) or
   `pipx uninstall m913ctl`.
3. If you installed the udev rule by hand:
   `sudo rm /etc/udev/rules.d/70-m913ctl.rules && sudo udevadm control --reload`.
4. Your config is in `~/.config/m913ctl/` and your backups in
   `~/.local/state/m913ctl/`. Keep the backups if you might want to restore
   later.

## Troubleshooting

| Message | What to do |
|---|---|
| `no permission to open /dev/hidrawN` | Install the udev rule and re-plug the mouse. `uaccess` only covers a local login session: it does nothing over SSH. Check with `getfacl /dev/hidrawN`. |
| `no Redragon M913 found` | `lsusb \| grep 25a7` should show `fa07` or `fa08`. Try the cable. Other Redragon models are not supported. |
| `the mouse didn't answer` | A wireless M913 sleeps after a while: move it or click, or plug in the cable. |
| `verify FAILED` | Something didn't read back as written. Run `m913ctl restore` with the backup it printed, then report it with `--debug` output. |
| `not restoring this backup` | The reasons are listed. `m913ctl restore -n FILE` shows the differences; `--force` restores anyway if you're sure the file is right for this mouse. |
| `sensor unknown` | Pass `--sensor 3335` or `--sensor 3325` (see `m913ctl list`). |
| `… is not a Redragon M913 control interface` | `-d/--device` only takes a node `m913ctl list` shows. |
| `refusing to write` | A value isn't one the protocol notes document; the message says which. Please report it if you think it should be allowed. |
| the GTK window doesn't start | Install PyGObject, GTK 4, libadwaita and pycairo; don't use sudo. |

`m913ctl --debug …` prints every packet. It contains your settings (and the
keys of any macro), nothing else from your computer.

## Not done yet

- Writing to the inactive profiles. Switch profiles on the mouse and apply
  again.
- Macro names. Slots are written without a name, which the mouse never shows.
- The wireless dongle is untested. If something fails, run with `--debug`,
  which prints every packet; `restore` puts a backup back.

## Development

```sh
python -m pip install --require-hashes -r requirements-dev.txt  # pinned test tools
python -m unittest discover -s tests -t .
ruff check . && mypy
```

The tests need no mouse: `tests/fakehid.py` is a strict fake M913 that
rejects any packet the real one wouldn't take. They check every encoder and
decoder against PROTOCOL.md (and byte for byte against packets mouse_m908
produced, where it is correct for this mouse, via `tests/golden_harness/`),
run every command end to end, cut the cable after every possible write and
restore, and fuzz the parsers with Hypothesis (`M913_FUZZ_EXAMPLES=5000` for a
longer run). With `pyte` installed the TUI is driven in a pseudo-terminal. The
GTK tests run with `M913_GUI_TESTS=1` and a display, e.g. under
`gtk4-broadwayd :5` with `GDK_BACKEND=broadway BROADWAY_DISPLAY=:5`.

## Contributing

Bug reports, test results from other M913 variants (especially the wireless
dongle) and pull requests are welcome via the issue tracker. Please run the
test suite before opening a PR. Security issues: see [SECURITY.md](SECURITY.md).

## Support

If m913ctl is useful to you, you can support its development here:

<a href="https://buymeacoffee.com/zlee12"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?style=flat&logo=buymeacoffee&logoColor=black"></a>

## License

GPL-3.0-or-later. See [LICENSE](LICENSE). Thanks to
[mouse_m908](https://github.com/dokutan/mouse_m908) for the groundwork.

## Trademarks and legal

This is an independent, unofficial project. It is **not affiliated with,
authorised, sponsored or endorsed by Redragon** (Shenzhen Guanghui Technology)
or any of its affiliates. "Redragon" and "M913" are trademarks of their
respective owners and are used here only nominatively, to state which mouse
this software is compatible with. No Redragon logos or artwork are used.

m913ctl is an independently written program. It talks to the mouse over the
standard Linux HID interface to provide interoperability; it contains no code,
firmware or assets from any vendor. It is provided "as is", without warranty
of any kind (see the LICENSE). Use it at your own risk; `restore` puts a saved
backup back if a write goes wrong.
