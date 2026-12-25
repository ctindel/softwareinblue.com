"""Print every cutaway file path the clip timelines of one episode reference, as JSON for cutaway_check.

Run through the Resolve scripting MCP (`run_script`) with the target project open, or as
`python3 resolve_loader_paths.py SIB_E46 46 > loaders.json` (Resolve running, scripting enabled). Read-only.
Covers (a) Fusion Loader tools inside Fusion clips and Fusion compositions on timeline items, and (b) media-pool
still/video items placed on the timelines (their "File Path"). Timelines considered: names starting SIB_E<N>_clip.
Then: python3 -m scripts.podcast_lib.cutaway_check --episode N --loaders loaders.json
"""
import json
import sys

try:
    resolve  # provided by run_script
except NameError:
    import DaVinciResolveScript as dvr
    resolve = dvr.scriptapp("Resolve")


def loader_paths(project, episode):
    out = []
    prefix = f"SIB_E{episode}_clip"
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        name = tl.GetName()
        if not name.startswith(prefix):
            continue
        for t in range(1, tl.GetTrackCount("video") + 1):
            for item in tl.GetItemListInTrack("video", t) or []:
                mpi = item.GetMediaPoolItem()
                if mpi:
                    fp = mpi.GetClipProperty("File Path")
                    if fp and fp.lower().endswith((".png", ".jpg", ".jpeg", ".tif", ".tiff", ".exr")):
                        out.append({"timeline": name, "path": fp})
                for c in range(1, (item.GetFusionCompCount() or 0) + 1):
                    comp = item.GetFusionCompByIndex(c)
                    for tool in (comp.GetToolList(False, "Loader") or {}).values():
                        fp = tool.GetInput("Clip")
                        if fp:
                            out.append({"timeline": name, "path": str(fp)})
    return out


# Script body (not a module): runs when executed.
proj = resolve.GetProjectManager().GetCurrentProject()
if len(sys.argv) > 2 and proj.GetName() != sys.argv[1]:
    sys.exit(f"open project is {proj.GetName()}, not {sys.argv[1]}")
ep = int(sys.argv[2]) if len(sys.argv) > 2 else int("".join(ch for ch in proj.GetName() if ch.isdigit()))
print(json.dumps(loader_paths(proj, ep), indent=1))
