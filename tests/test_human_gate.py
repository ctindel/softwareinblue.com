"""A promotion or review record is a human decision: refused when unattended or
when there is no terminal to ask at."""
from __future__ import annotations

import pytest

from scripts.podcast_lib import human_gate


def test_refused_when_sib_unattended_is_set_even_at_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIB_UNATTENDED", "1")
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: True)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: True)
    with pytest.raises(human_gate.HumanGateError, match="SIB_UNATTENDED"):
        human_gate.require_human("promoting pending text")


@pytest.mark.parametrize("stdin_tty,stdout_tty", [(False, True), (True, False), (False, False)])
def test_refused_without_both_terminals(monkeypatch: pytest.MonkeyPatch, stdin_tty: bool, stdout_tty: bool) -> None:
    monkeypatch.delenv("SIB_UNATTENDED", raising=False)
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: stdin_tty)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: stdout_tty)
    with pytest.raises(human_gate.HumanGateError, match="interactive terminal"):
        human_gate.require_human("promoting pending text")


def test_allowed_at_an_interactive_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIB_UNATTENDED", raising=False)
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: True)
    monkeypatch.setattr(human_gate, "_stdout_tty", lambda: True)
    human_gate.require_human("promoting pending text")  # no exception


def test_gate_error_says_it_only_stops_accidental_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIB_UNATTENDED", "1")
    with pytest.raises(human_gate.HumanGateError) as info:
        human_gate.require_human("recording a review")
    assert "accidental" in str(info.value)
    assert "normal terminal window" in str(info.value)


def test_gate_error_without_a_tty_also_says_to_use_a_normal_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(human_gate, "_stdin_tty", lambda: False)
    with pytest.raises(human_gate.HumanGateError) as info:
        human_gate.require_human("recording a review")
    assert "normal terminal window" in str(info.value)

