"""Text from a config file or a backup, made safe to print or show.

Keys and values in someone else's config (or a backup file) can hold control
characters: an ESC starts a terminal escape sequence that recolours the
terminal, moves the cursor or fakes a line of output. Everything m913ctl shows
from such a file goes through safe_text() first: the command line's errors,
the TUI's screen and the GTK window's labels.
"""

import re

# C0 (U+0000-U+001F), DEL (U+007F) and C1 (U+0080-U+009F)
CONTROL = re.compile("[\x00-\x1f\x7f-\x9f]")
_NAMED = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _escape(m):
    c = m.group(0)
    return _NAMED.get(c) or f"\\x{ord(c):02x}"


def safe_text(value) -> str:
    """str(value) with every control character written as a visible escape
    (ESC as \\x1b, a newline as \\n); everything else is left as it is."""
    return CONTROL.sub(_escape, str(value))


def safe_lines(value) -> str:
    """safe_text() for text m913ctl itself splits into lines: line breaks stay."""
    return "\n".join(safe_text(line) for line in str(value).split("\n"))
