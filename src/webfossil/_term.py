"""Zero-dependency TTY-aware ANSI styling helpers (honors NO_COLOR & non-TTY pipes)."""

from __future__ import annotations

import os
import sys
from typing import TextIO


def supports_color(stream: TextIO | None = None) -> bool:
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("FORCE_COLOR") in ("1", "true", "yes"):
        return True
    target = stream or sys.stdout
    return hasattr(target, "isatty") and target.isatty()


class Style:
    def __init__(self, enabled: bool | None = None) -> None:
        self.enabled = supports_color() if enabled is None else enabled

    def _wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def bold_green(self, text: str) -> str:
        return self._wrap("1;32", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)

    def bold_cyan(self, text: str) -> str:
        return self._wrap("1;36", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def bold_yellow(self, text: str) -> str:
        return self._wrap("1;33", text)

    def magenta(self, text: str) -> str:
        return self._wrap("35", text)

    def red(self, text: str) -> str:
        return self._wrap("1;31", text)

    def badge(self, label: str, tone: str = "green") -> str:
        if not self.enabled:
            return f"[{label}]"
        codes = {
            "green": "1;32",
            "cyan": "1;36",
            "yellow": "1;33",
            "magenta": "1;35",
            "red": "1;31",
        }
        return self._wrap(codes.get(tone, "1;36"), f"[{label}]")
