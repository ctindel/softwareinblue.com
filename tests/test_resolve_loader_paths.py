"""resolve_loader_paths.py reads Loader paths out of the open Resolve project for cutaway_check. These tests pin its
two promises: it refuses to read any project but the one the invoking agent named (the owner may have another episode
open), and it is read-only (only Get* calls reach Resolve). It is exercised with a fake Resolve object; Resolve itself
is never opened."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / ".claude/skills/sib-viral-clips/scripts/resolve_loader_paths.py"


def _load():
    spec = importlib.util.spec_from_file_location("resolve_loader_paths_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Fake:
    """Records every method called on it; answers from `answers`, otherwise returns a child Fake or None."""

    def __init__(self, log, name, answers=None):
        self._log, self._name, self._answers = log, name, answers or {}

    def __getattr__(self, attr):
        def call(*a, **k):
            self._log.append(attr)
            v = self._answers.get(attr)
            return v(*a, **k) if callable(v) else v
        return call


def _project(log, name="SIB_E49", paths=("/a/c1/x.png",), loader="/a/c1/y.png"):
    tool = Fake(log, "tool", {"GetInput": loader})
    comp = Fake(log, "comp", {"GetToolList": {1: tool}})
    mpi = Fake(log, "mpi", {"GetClipProperty": paths[0]})
    item = Fake(log, "item", {"GetMediaPoolItem": mpi, "GetFusionCompCount": 1, "GetFusionCompByIndex": comp})
    tl = Fake(log, "tl", {"GetName": "SIB_E49_clip1V", "GetTrackCount": 1, "GetItemListInTrack": [item]})
    other = Fake(log, "other", {"GetName": "SIB_E49_Final"})
    tls = {1: tl, 2: other}
    return Fake(log, "proj", {"GetName": name, "GetTimelineCount": 2, "GetTimelineByIndex": lambda i: tls[i]})


def test_import_does_nothing():
    mod = _load()
    assert callable(mod.collect)


def test_matching_project_returns_loader_and_media_pool_paths():
    mod, log = _load(), []
    out = mod.collect(_project(log), "SIB_E49", 49)
    assert out == [{"timeline": "SIB_E49_clip1V", "path": "/a/c1/x.png"},
                   {"timeline": "SIB_E49_clip1V", "path": "/a/c1/y.png"}]


def test_other_project_open_is_refused_before_reading_anything():
    mod, log = _load(), []
    with pytest.raises(mod.Refused, match="SIB_E49.*SIB_E48|SIB_E48.*SIB_E49"):
        mod.collect(_project(log, name="SIB_E48"), "SIB_E49", 49)
    assert log == ["GetName"]


@pytest.mark.parametrize("open_name", ["SIB_E49b2", "sib_e49", "SIB_E49 ", "SIB_49"])
def test_name_must_match_exactly_and_the_episode_is_never_guessed_from_digits(open_name):
    mod, log = _load(), []
    with pytest.raises(mod.Refused):
        mod.collect(_project(log, name=open_name), "SIB_E49", 49)


def test_no_open_project_is_a_clear_refusal():
    mod = _load()
    with pytest.raises(mod.Refused, match="no project is open"):
        mod.collect(None, "SIB_E49", 49)


@pytest.mark.parametrize("name", ["", None, "REPLACE_WITH_PROJECT_NAME", "  "])
def test_unset_or_placeholder_project_constant_is_refused(name):
    mod, log = _load(), []
    with pytest.raises(mod.Refused, match="EXPECTED_PROJECT"):
        mod.collect(_project(log), name, 49)
    assert log == []


@pytest.mark.parametrize("ep", [None, 0, "49", True])
def test_unset_episode_constant_is_refused(ep):
    mod, log = _load(), []
    with pytest.raises(mod.Refused, match="EPISODE"):
        mod.collect(_project(log), "SIB_E49", ep)
    assert log == []


def test_shipped_constants_are_placeholders_so_an_unedited_script_refuses():
    mod = _load()
    with pytest.raises(mod.Refused):
        mod.collect(_project([]), mod.EXPECTED_PROJECT, mod.EPISODE)


def test_only_getters_are_called_on_resolve():
    mod, log = _load(), []
    mod.collect(_project(log), "SIB_E49", 49)
    assert log and all(c.startswith("Get") for c in log), sorted(set(log))


def test_output_is_json_for_cutaway_check():
    mod, log = _load(), []
    assert json.loads(mod.render(_project(log), "SIB_E49", 49))[0]["timeline"] == "SIB_E49_clip1V"


# ---- run_script contract: the sandbox has no `sys`/`os`, the script hands its answer back by setting `result`
# (print is captured too), and a refusal must be a returned value, never sys.exit ----

def _run_like_run_script(project_name_open, expected="SIB_E49", episode="49"):
    """exec the script source the way run_script does: a namespace holding only `resolve`, constants edited in."""
    src = SCRIPT.read_text().replace('"REPLACE_WITH_PROJECT_NAME"  # exact', f'"{expected}"  # exact', 1)
    src = src.replace("EPISODE = None", f"EPISODE = {episode}", 1)
    log = []
    proj = _project(log, name=project_name_open)
    resolve = Fake(log, "resolve", {"GetProjectManager": Fake(log, "pm", {"GetCurrentProject": proj})})
    ns = {"resolve": resolve}
    exec(compile(src, str(SCRIPT), "exec"), ns)
    return ns


def test_script_does_not_import_sys_or_os_which_the_run_script_sandbox_blocks():
    import ast
    names = {a.name for n in ast.walk(ast.parse(SCRIPT.read_text())) if isinstance(n, ast.Import) for a in n.names}
    assert not names & {"sys", "os", "pathlib", "shutil", "subprocess"}, names


def test_success_is_returned_in_result_as_the_loader_list():
    ns = _run_like_run_script("SIB_E49")
    assert ns["result"] == [{"timeline": "SIB_E49_clip1V", "path": "/a/c1/x.png"},
                            {"timeline": "SIB_E49_clip1V", "path": "/a/c1/y.png"}]


def test_refusal_is_a_returned_error_value_not_sys_exit(capsys):
    ns = _run_like_run_script("SIB_E48")
    assert isinstance(ns["result"], dict) and ns["result"]["error"].startswith("REFUSED:")
    assert "REFUSED" in capsys.readouterr().out


def test_unedited_constants_refuse_through_result():
    src = SCRIPT.read_text()
    ns = {"resolve": Fake([], "resolve")}
    exec(compile(src, str(SCRIPT), "exec"), ns)
    assert "EXPECTED_PROJECT" in ns["result"]["error"]
