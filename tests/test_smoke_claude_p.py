"""The smoke helper makes one real API call, so it must refuse to run without an
explicit opt-in, and it passes only when the answer is exactly NO TOOLS."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SMOKE = Path(__file__).resolve().parents[1] / "scripts" / "smoke_claude_p.py"


def _load():
    spec = importlib.util.spec_from_file_location("smoke_claude_p", SMOKE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def smoke(monkeypatch: pytest.MonkeyPatch):
    mod = _load()
    monkeypatch.delenv("SIB_SMOKE", raising=False)

    def no_call(*a, **k):
        raise AssertionError("the API must not be called without --run or SIB_SMOKE=1")

    monkeypatch.setattr(mod, "run_claude", no_call)
    return mod


def test_refuses_to_call_the_api_without_an_explicit_opt_in(smoke) -> None:
    assert smoke.main([]) == 2


def test_passes_only_when_the_answer_is_exactly_no_tools(smoke, monkeypatch) -> None:
    monkeypatch.setattr(smoke, "run_claude", lambda prompt, timeout_s=0: "NO TOOLS\n")
    assert smoke.main(["--run"]) == 0


@pytest.mark.parametrize("answer", ["NO TOOLS. I have Read and Bash.", "Read\nBash", "no tools"])
def test_any_other_answer_fails(smoke, monkeypatch, answer: str) -> None:
    monkeypatch.setattr(smoke, "run_claude", lambda prompt, timeout_s=0: answer)
    assert smoke.main(["--run"]) == 1


def test_sib_smoke_env_is_an_opt_in_too(smoke, monkeypatch) -> None:
    monkeypatch.setenv("SIB_SMOKE", "1")
    monkeypatch.setattr(smoke, "run_claude", lambda prompt, timeout_s=0: "NO TOOLS")
    assert smoke.main([]) == 0
