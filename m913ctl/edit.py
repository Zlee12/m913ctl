"""Config editing helpers shared by the TUI and the GTK window."""

from . import model as M
from . import ops as O
from . import protocol as P
from . import scripts as S
from .safetext import safe_text

# physical-ish order for the list
BUTTON_ORDER = ["left", "right", "middle", "fire"] + [f"button_{i}" for i in range(1, 13)]
SIMPLE_CHOICES = ["left", "right", "middle", "back", "forward", "none", "dpi_loop", "dpi_up",
                  "dpi_down", "double_click", "triple_click", "rate_switch", "led_toggle",
                  "profile_switch"]
KINDS = [
    ("mouse", "Mouse / DPI / special action"),
    ("command", "Type a command (into the focused window)"),
    ("key", "Single key"),
    ("combo", "Key combination"),
    ("media", "Media key"),
    ("macro", "Macro"),
    ("fire", "Rapid fire"),
    ("keep", "Not managed (leave the mouse as it is)"),
]
COLORS = ["ff0000", "ff8000", "ffff00", "00ff00", "00ffff", "0000ff", "8000ff", "ff00ff",
          "ffffff"]


def describe(raw, b):
    """(kind, text) for a button in the config dict."""
    cmds = raw.get("commands", {})
    if b in cmds:
        cmd = cmds[b]
        if cmd.startswith("preset:"):
            name = cmd[7:]
            return "command", f"{name} — {S.PRESETS.get(name, ('?',))[0]}"
        return "command", cmd
    a = raw.get("buttons", {}).get(b)
    if a is None:
        return "keep", "(not managed)"
    kind = a.split(":", 1)[0] if ":" in a else "mouse"
    return kind, a


def set_button(raw, b, kind, value):
    raw.setdefault("buttons", {})
    raw.setdefault("commands", {})
    raw["buttons"].pop(b, None)
    raw["commands"].pop(b, None)
    if kind == "command":
        raw["commands"][b] = value
    elif kind == "mouse":
        raw["buttons"][b] = value
    elif kind != "keep":
        raw["buttons"][b] = f"{kind}:{value}"
    for t in ("buttons", "commands"):
        if not raw[t]:
            del raw[t]


def _number(v):
    return isinstance(v, (int, float))


def _dpi_entry(x):
    return isinstance(x, int) or (isinstance(x, list) and len(x) == 2
                                  and all(isinstance(i, int) for i in x))


def shape_error(raw):
    """Why the TUI and the GTK window can't show this config, or None.

    They draw each section as the type the config format gives it ([buttons] a
    table of strings, a macro's events a list of strings, ...). A file with a
    section or entry of another type (`macros = 5`, `button_1 = 5`, `led = "x"`)
    is refused when they start, as the command line refuses it, instead of
    ending in a traceback. Values of the right type that the mouse can't take
    are left to check(): the editors show those and let you fix them."""
    if not isinstance(raw, dict):
        return "a config is a TOML table"
    for key in ("buttons", "commands", "scripts"):
        t = raw.get(key)
        if t is None:
            continue
        if not isinstance(t, dict):
            return f"[{key}] must be a table"
        for k, v in t.items():
            if not isinstance(v, str):
                return f"{key}.{safe_text(k)} must be a " + (
                    "string" if key == "buttons" else "non-empty command string")
    macros = raw.get("macros")
    if macros is not None:
        if not isinstance(macros, dict):
            return "[macros.<name>] tables expected"
        for name, spec in macros.items():
            where = f"macros.{safe_text(name)}"
            if not isinstance(spec, dict):
                return f"{where} must be a table"
            ev = spec.get("events", [])
            if not isinstance(ev, list) or not all(isinstance(e, str) for e in ev):
                return f"{where}.events must be a list of strings"
            if not isinstance(spec.get("repeat", 1), (int, str)):
                return f'{where}.repeat must be 1-253, "hold" or "until_key"'
            if not _number(spec.get("delay", 20)):
                return f"{where}.delay must be {P.MACRO_MIN_DELAY}-65535 ms"
    led = raw.get("led")
    if led is not None:
        if not isinstance(led, dict):
            return "[led] takes mode, color, brightness, speed"
        if not isinstance(led.get("mode", ""), str):
            return f"led.mode must be one of {list(P.LED_MODES)}"
        if not isinstance(led.get("color", ""), str):
            return 'led.color: colours are hex strings like "ff8800"'
        for k in ("brightness", "speed"):
            if not isinstance(led.get(k, 1), int):
                return f"led.{k} is 1-10"
    dpi = raw.get("dpi")
    if dpi is not None:
        if not isinstance(dpi, dict):
            return "[dpi] takes levels = [...] and optional colors = [...]"
        levels = dpi.get("levels", [])
        if not isinstance(levels, list) or not all(_dpi_entry(x) for x in levels):
            return "dpi.levels entries are 1600 or [1600, 800] (x, y)"
        colors = dpi.get("colors", [])
        if not isinstance(colors, list) or not all(isinstance(c, str) for c in colors):
            return 'dpi.colors: colours are hex strings like "ff8800"'
    if "report_rate" in raw and not isinstance(raw["report_rate"], int):
        return f"report_rate must be one of {sorted(P.RATES)}"
    return None


def refusal(path, raw):
    """The line the TUI and the GTK window stop with for a config they can't
    show (shape_error), else None. It names the file, as the command line does."""
    err = shape_error(raw)
    return f"{safe_text(path)}: {err}" if err else None


def check(raw, sensor):
    """None if the config is fine, else the error text."""
    try:
        s, _ = O.settings_from_raw(raw)
        M.encode(s, sensor if sensor is not None else 1)
    except M.ConfigError as e:
        return str(e)
    return None


def macro_to_text(name, spec):
    lines = [f"# macro {name}",
             "# repeat = 1..253 | hold | until_key ;  delay = default ms after each event",
             "# events, one per line: down <key> | up <key> | tap <key> | combo a+b |",
             "#   type <text> | delay <ms>     (`m913ctl keys` lists key names)",
             f"repeat = {spec.get('repeat', 1)}",
             f"delay = {spec.get('delay', 20)}", ""]
    lines += spec.get("events", [])
    return "\n".join(lines) + "\n"


def text_to_macro(name, text):
    spec, events = {}, []
    for ln in text.splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        key, eq, val = s.partition("=")
        if eq and key.strip() in ("repeat", "delay") and " " not in key.strip():
            v = val.strip().strip('"')
            spec[key.strip()] = int(v) if v.isdigit() else v
        else:
            events.append(s)
    spec["events"] = events
    M.parse_macro(name, spec)  # raises ConfigError
    return spec


def merge_from_mouse(raw, cfg):
    """Mouse settings replace the config's, but [commands] entries are kept for
    buttons whose macro on the mouse still matches the command's typed macro."""
    new = {k: v for k, v in cfg.items()}
    cmds = {}
    for b, cmd in raw.get("commands", {}).items():
        if b in S.COMMAND_BUTTONS and new.get("buttons", {}).get(b) == f"macro:{S.macro_name(b)}":
            cmds[b] = cmd
            del new["buttons"][b]
            new.get("macros", {}).pop(S.macro_name(b), None)
    if cmds:
        new["commands"] = cmds
    if new.get("macros") == {}:
        new.pop("macros")
    return new
