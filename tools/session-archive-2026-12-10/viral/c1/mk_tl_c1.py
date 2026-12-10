# Run in Resolve (unsafe) with FMT. Builds timeline SIB_E46_clip1<FMT> from c1/edl.py: segments from Steve and Jenny local feeds,
# 1-frame Smooth Cut at cuts inside one feed, hard cut at the speaker switch, compound clip, clip-level Fusion comp.
import sys
sys.path.insert(0, '/private/tmp/claude-501/s/030431507006/scratchpad/viral/c1')
import importlib, edl; importlib.reload(edl)
SEGF = edl.SEGF
pool = project.GetMediaPool(); root = pool.GetRootFolder()
LOC = "/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/source/streamyard/local/"
def get_clip(fn):
    for c in root.GetClipList():
        if c.GetName() == fn: return c
    r = pool.ImportMedia([LOC + fn]); return r[0]
clips = {"steve": get_clip("SIB_E46_sy_local_steve_video.mp4"), "jenny": get_clip("SIB_E46_sy_local_jenny_video.mp4")}
TLN = "SIB_E46_clip1" + FMT
for i in range(project.GetTimelineCount(), 0, -1):
    t = project.GetTimelineByIndex(i)
    if t.GetName() == TLN: pool.DeleteTimelines([t])
tl = pool.CreateEmptyTimeline(TLN); project.SetCurrentTimeline(tl)
tl.SetSetting("useCustomSettings", "1")
tl.SetSetting("timelineResolutionWidth", "1080" if FMT == "V" else "1920"); tl.SetSetting("timelineResolutionHeight", "1920" if FMT == "V" else "1080")
pool.AppendToTimeline([{"mediaPoolItem": clips[f], "startFrame": a, "endFrame": b} for f, a, b, l in SEGF])
v = [i for i in tl.GetItemListInTrack("video", 1) if i.GetType() == "video"]
tr = []
for k in range(1, len(SEGF)):
    if SEGF[k][0] == SEGF[k - 1][0]:
        tr.append(bool(v[k].AddTransition({"type": "Smooth Cut", "category": "simple", "position": "start", "alignment": "center", "duration": 1})))
allv = tl.GetItemListInTrack("video", 1)
cc = tl.CreateCompoundClip(allv, {"name": "c1_cut_" + FMT})
it = tl.GetItemListInTrack("video", 1)[0]
c = it.AddFusionComp()
mk_result = {"transitions": tr, "cc": bool(cc), "comp": bool(c), "dur": tl.GetEndFrame(), "n": len(SEGF)}
