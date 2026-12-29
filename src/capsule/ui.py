"""Terminal output and prompts: colours, step/warning lines, confirmation questions."""

from __future__ import annotations

import sys

from capsule.errors import die

TTY = sys.stdout.isatty()


def style(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if TTY else s


def bold(s: str) -> str:
    return style("1", s)


def green(s: str) -> str:
    return style("32", s)


def step(msg: str) -> None:
    print(f"{bold('==>')} {msg}")


def warn(msg: str) -> None:
    print(f"WARNING: {msg}", file=sys.stderr)


def confirm(question: str, default: bool = False, yes: bool = False, flag: str = "") -> bool:
    """Ask a yes/no question. Without a terminal nothing is asked: it is an error naming the flag that answers yes."""
    if yes:
        return True
    if not sys.stdin.isatty():
        die(
            f"confirmation needed: {question}",
            f"run it in a terminal, or pass {flag}" if flag else "run it in a terminal",
        )
    a = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not a else a.startswith("y")
