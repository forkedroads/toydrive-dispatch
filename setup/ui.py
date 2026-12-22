"""Terminal UI helpers for the setup wizard.

Uses Rich for a polished, colourised experience when stdout is a TTY and Rich
is installed; otherwise falls back to clean plain-text output (also forced by
``--plain`` or ``NO_COLOR``). Prompts always use plain ``input()`` / ``getpass``
so they work in every terminal and in scripted PTY tests.
"""

from __future__ import annotations

import getpass
import os
import sys
from contextlib import contextmanager
from typing import Iterator, Sequence

try:  # Rich is a declared dependency, but keep the wizard usable without it.
    from rich.console import Console
    from rich.markup import escape as _escape
    from rich.panel import Panel
    from rich.rule import Rule
    from rich.table import Table
    from rich.text import Text

    _HAS_RICH = True
except Exception:  # pragma: no cover - exercised only when Rich is absent
    _HAS_RICH = False

    def _escape(value: object) -> str:  # type: ignore[misc]
        return str(value)


CRIMSON = "#b91c1c"
PINE = "#15803d"
AMBER = "#b45309"
SLATE = "#64748b"
CREAM = "#f5e6c8"


class UI:
    """Small presentation layer shared by the wizard and scripts."""

    def __init__(self, *, plain: bool = False) -> None:
        no_color = bool(os.environ.get("NO_COLOR"))
        self.use_rich = _HAS_RICH and not plain and not no_color and sys.stdout.isatty()
        self.console = Console(highlight=False, soft_wrap=False) if self.use_rich else None

    # ------------------------------------------------------------------ #
    # Static output
    # ------------------------------------------------------------------ #
    def line(self, text: str = "") -> None:
        if self.console:
            self.console.print(text)
        else:
            print(_strip_markup(text))

    def banner(self) -> None:
        title = "ToyDrive Dispatch — Setup"
        subtitle = (
            "A local holiday-giving agent: finds toy drives, food pantries, and "
            "volunteer shifts near you.\nThis wizard writes your config, personality, "
            "and optional integrations. Press Enter to accept a default; Ctrl-C cancels."
        )
        if self.console:
            body = Text()
            body.append("🎁 ", style=f"bold {CRIMSON}")
            body.append(title, style=f"bold {CRIMSON}")
            body.append("\n\n")
            body.append(subtitle, style=SLATE)
            self.console.print(
                Panel(body, border_style=CRIMSON, padding=(1, 2), expand=False)
            )
        else:
            print("=" * 64)
            print(f"  🎁  {title}")
            print("=" * 64)
            print(subtitle)
            print()

    def step(self, number: int, total: int, title: str) -> None:
        label = f"Step {number}/{total} · {title}"
        if self.console:
            self.console.print()
            self.console.print(Rule(f"[bold {CRIMSON}]{label}[/]", style="#d9c9a8"))
        else:
            print(f"\n-- {label} " + "-" * max(2, 58 - len(label)))

    def info(self, message: str) -> None:
        if self.console:
            self.console.print(Text(message))
        else:
            print(message)

    def success(self, message: str) -> None:
        if self.console:
            self.console.print(Text(f"✓ {message}", style=f"bold {PINE}"))
        else:
            print(f"[ok] {message}")

    def warn(self, message: str) -> None:
        if self.console:
            self.console.print(Text(f"! {message}", style=f"bold {AMBER}"))
        else:
            print(f"[warn] {message}")

    def error(self, message: str) -> None:
        if self.console:
            self.console.print(Text(f"✗ {message}", style=f"bold {CRIMSON}"))
        else:
            print(f"[error] {message}", file=sys.stderr)

    def panel(self, title: str, lines: Sequence[str], *, accent: str = PINE) -> None:
        if self.console:
            body = Text("\n".join(str(item) for item in lines))
            self.console.print(
                Panel(body, title=f"[bold {accent}]{_escape(title)}[/]", border_style=accent, padding=(1, 2))
            )
        else:
            width = max(60, max((len(str(item)) for item in lines), default=0) + 4)
            print()
            print("+" + "-" * (width - 2) + "+")
            print(f"| {title}")
            print("+" + "-" * (width - 2) + "+")
            for item in lines:
                print(f"| {item}")
            print("+" + "-" * (width - 2) + "+")

    def table(self, rows: Sequence[tuple[str, str]]) -> None:
        if self.console:
            table = Table(show_header=False, box=None, padding=(0, 2), expand=False)
            table.add_column(style=SLATE, no_wrap=True)
            table.add_column(style="bold")
            for key, value in rows:
                table.add_row(Text(str(key)), Text(str(value)))
            self.console.print(table)
        else:
            width = max((len(str(k)) for k, _ in rows), default=0)
            for key, value in rows:
                print(f"  {str(key).ljust(width)}  {value}")

    @contextmanager
    def status(self, message: str) -> Iterator[None]:
        if self.console:
            with self.console.status(Text(message, style=SLATE), spinner="dots"):
                yield
        else:
            yield

    # ------------------------------------------------------------------ #
    # Prompts
    # ------------------------------------------------------------------ #
    def ask(self, prompt: str, default: str = "", *, secret: bool = False) -> str:
        if secret:
            label = f"{prompt} (hidden, blank to skip): "
            value = (getpass.getpass(label) or "").strip()
            return value or default
        label = f"{prompt} [{default}]: " if default else f"{prompt}: "
        value = (input(label) or "").strip()
        return value or default

    def confirm(self, prompt: str, default: bool = True) -> bool:
        suffix = "[Y/n]" if default else "[y/N]"
        while True:
            raw = (input(f"{prompt} {suffix}: ") or "").strip().lower()
            if not raw:
                return default
            if raw in ("y", "yes"):
                return True
            if raw in ("n", "no"):
                return False
            self.error("Please answer 'y' or 'n'.")

    def choose(
        self,
        prompt: str,
        options: Sequence[tuple[str, str, str]],
        default: str,
    ) -> str:
        """Show numbered options; accept a number or the option value."""
        for index, (value, label, description) in enumerate(options, start=1):
            marker = " (default)" if value == default else ""
            self.line(f"  {index}. {label}{marker} — {description}")
        valid = [value for value, _, _ in options]
        by_number = {str(i): value for i, (value, _, _) in enumerate(options, start=1)}
        default_label = next((label for value, label, _ in options if value == default), default)
        while True:
            raw = (input(f"{prompt} [{default_label}]: ") or "").strip().lower()
            if not raw:
                return default
            if raw in by_number:
                return by_number[raw]
            if raw in valid:
                return raw
            self.error(f"Choose one of: {', '.join(valid)} (or a number 1-{len(options)}).")


def _strip_markup(text: str) -> str:
    """Best-effort removal of Rich markup for plain output."""
    if _HAS_RICH:
        try:
            return Text.from_markup(text).plain
        except Exception:
            return text
    import re

    return re.sub(r"\[/?[^\]]+\]", "", text)
