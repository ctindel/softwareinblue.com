"""Print every cutaway file path the clip timelines of one episode reference, as JSON for cutaway_check.

HOW TO RUN: copy this file, set the two constants below to the episode whose project is meant to be open (the invoking
agent edits them; see SKILL.md "Cutaway art is permanent"), then run the copy through the Resolve scripting MCP
(`run_script`; no argv exists there) or as `python3 copy.py` with Resolve running. The shipped values are
placeholders on purpose: an unedited script refuses to run.

It refuses (prints a message, exits non-zero, reads nothing) when a constant is unset, when no project is open, and when
the open project's name is not exactly EXPECTED_PROJECT. It never guesses the episode from the project name.

Read-only: only Resolve Get* methods are called. Enforced by tests/test_resolve_loader_paths.py
(test_only_getters_are_called_on_resolve, test_other_project_open_is_refused_before_reading_anything and the
placeholder / None-project tests).

Covers (a) Fusion Loader tools inside Fusion clips and Fusion compositions on timeline items, and (b) media-pool
still/video items placed on the timelines (their "File Path"). Timelines considered: names starting SIB_E<EPISODE>_clip.
Then: python3 -m scripts.podcast_lib.cutaway_check --episode N --loaders loaders.json
"""
import json
import sys

EXPECTED_PROJECT = "REPLACE_WITH_PROJECT_NAME"  # exact Resolve project name, e.g. "SIB_E49"
EPISODE = None  # episode number as an int, e.g. 49

_PLACEHOLDER = "REPLACE_WITH_PROJECT_NAME"
_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".exr")


class Refused(Exception):
    """The script will not read the open project. The message says why."""


def _check_constants(expected_project, episode):
    if not isinstance(expected_project, str) or not expected_project.strip() or expected_project == _PLACEHOLDER:
        raise Refused("EXPECTED_PROJECT is not set: edit the constant at the top of this script to the exact "
                      "project name (e.g. SIB_E49) before running it")
    if isinstance(episode, bool) or not isinstance(episode, int) or episode <= 0:
        raise Refused("EPISODE is not set: edit the constant at the top of this script to the episode number "
                      "(an int, e.g. 49) before running it")


def collect(project, expected_project, episode):
    """Loader and media-pool image paths of the SIB_E<episode>_clip* timelines of `project` (a Resolve Project)."""
    _check_constants(expected_project, episode)
    if project is None:
        raise Refused(f"no project is open in Resolve; open {expected_project} first")
    name = project.GetName()
    if name != expected_project:
        raise Refused(f"open project is {name!r}, not {expected_project!r}: refusing to read it")
    out = []
    prefix = f"SIB_E{episode}_clip"
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        tl_name = tl.GetName()
        if not tl_name.startswith(prefix):
            continue
        for t in range(1, tl.GetTrackCount("video") + 1):
            for item in tl.GetItemListInTrack("video", t) or []:
                mpi = item.GetMediaPoolItem()
                if mpi:
                    fp = mpi.GetClipProperty("File Path")
                    if fp and fp.lower().endswith(_IMAGE_EXT):
                        out.append({"timeline": tl_name, "path": fp})
                for c in range(1, (item.GetFusionCompCount() or 0) + 1):
                    comp = item.GetFusionCompByIndex(c)
                    for tool in (comp.GetToolList(False, "Loader") or {}).values():
                        fp = tool.GetInput("Clip")
                        if fp:
                            out.append({"timeline": tl_name, "path": str(fp)})
    return out


def render(project, expected_project, episode):
    return json.dumps(collect(project, expected_project, episode), indent=1)


def _run():
    try:
        app = resolve  # provided by run_script
    except NameError:
        import DaVinciResolveScript as dvr
        app = dvr.scriptapp("Resolve")
    try:
        print(render(app.GetProjectManager().GetCurrentProject(), EXPECTED_PROJECT, EPISODE))
    except Refused as e:
        sys.exit(f"REFUSED: {e}")


# Nothing runs at import (tests import this module); run_script defines `resolve`, a command line sets __main__.
if __name__ == "__main__" or "resolve" in globals():
    _run()
