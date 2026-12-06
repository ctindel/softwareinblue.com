"""Refuse steps that record a human decision unless a person is at a terminal.

Used by `podcast posts` for recording reviews and promoting pending text, and by
the thumbnail commands for `--yes-new`. The release engine has its own go-gate;
this helper follows the same rule and is kept separate so the clips pipeline does
not import release code.

What this gate protects against: an accidental unattended run, such as a cron job,
a script, or an agent shell with no terminal (SIB_UNATTENDED=1 also refuses). It is
NOT a security boundary. A pseudo-terminal wrapper (`script`, `expect`) passes it,
and so does editing the metadata YAML directly, which records no review at all.
Digests in the YAML only bind a review to the exact text that was shown.

Run review commands in a normal terminal window. A Claude Code `!` command usually
has piped stdio, so the gate refuses it.
"""
from __future__ import annotations

import os
import sys


class HumanGateError(RuntimeError):
    """The step needs a person at a terminal, and there is none."""


def _stdin_tty() -> bool:  # replaced in tests
    return sys.stdin.isatty()


def _stdout_tty() -> bool:  # replaced in tests
    return sys.stdout.isatty()


def is_human() -> bool:
    """True when a person can answer: SIB_UNATTENDED is not 1 and stdin and stdout are terminals."""
    return os.environ.get("SIB_UNATTENDED") != "1" and _stdin_tty() and _stdout_tty()


_NOT_A_SECURITY_BOUNDARY = (
    "This gate only stops accidental unattended runs; a pty wrapper or a direct YAML edit gets past it. "
    "Run this command in a normal terminal window, not a Claude Code `!` command (its stdio is piped).")


def require_human(action: str) -> None:
    """Raise HumanGateError unless a person can answer: not SIB_UNATTENDED=1,
    and both stdin and stdout are terminals. See the module docstring for what
    this does and does not protect against."""
    if os.environ.get("SIB_UNATTENDED") == "1":
        raise HumanGateError(f"{action} needs a person at the terminal; SIB_UNATTENDED=1 is set. "
                             + _NOT_A_SECURITY_BOUNDARY)
    if not (_stdin_tty() and _stdout_tty()):
        raise HumanGateError(f"{action} needs an interactive terminal (stdin and stdout must be TTYs). "
                             + _NOT_A_SECURITY_BOUNDARY)
