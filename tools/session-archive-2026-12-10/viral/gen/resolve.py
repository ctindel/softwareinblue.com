# Run in Resolve (unsafe). Needs CLIPS (list of ints). Builds V and H timelines in SIB_E46, renders raw_V/H.mov into gen/cNN/.
import json, time, os
G = '/private/tmp/claude-501/s/030431507006/scratchpad/viral/gen/'
LOC = "/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/source/streamyard/local/"
pm = resolve.GetProjectManager()
if pm.GetCurrentProject().GetName() != 'SIB_E46':
    pm.SaveProject(); pm.LoadProject('SIB_E46')
project = pm.GetCurrentProject(); pool = project.GetMediaPool(); root = pool.GetRootFolder()
def media(s):
    fn = f"SIB_E46_sy_local_{s}_video.mp4"
    for c in root.GetClipList():
        if c.GetName() == fn: return c
    return pool.ImportMedia([LOC + fn])[0]
RES = {}
for n in CLIPS:
    d = G + f'c{n:02d}/'; edl = json.load(open(d + 'edl.json')); P = json.load(open(d + 'params.json'))
    for FMT in ('V', 'H'):
        name = f'SIB_E46_clip{n}{FMT}'
        for i in range(project.GetTimelineCount(), 0, -1):
            t = project.GetTimelineByIndex(i)
            if t.GetName() == name: pool.DeleteTimelines([t])
        tl = pool.CreateEmptyTimeline(name); project.SetCurrentTimeline(tl)
        tl.SetSetting("useCustomSettings", "1")
        tl.SetSetting("timelineResolutionWidth", "1080" if FMT == "V" else "1920"); tl.SetSetting("timelineResolutionHeight", "1920" if FMT == "V" else "1080")
        clips = {s: media(s) for s in set(e[0] for e in edl)}
        pool.AppendToTimeline([{"mediaPoolItem": clips[s], "startFrame": a, "endFrame": b} for s, a, b, _ in edl])
        v = tl.GetItemListInTrack("video", 1)
        for k in range(1, len(edl)):
            if edl[k][0] == edl[k - 1][0] and edl[k][1] != edl[k - 1][2]:
                v[k].AddTransition({"type": "Smooth Cut", "category": "simple", "position": "start", "alignment": "center", "duration": 1})
        tl.CreateCompoundClip(tl.GetItemListInTrack("video", 1), {"name": f"c{n}_cut_{FMT}"})
        tl.GetItemListInTrack("video", 1)[0].AddFusionComp()
        g = {'project': project, 'FMT': FMT, 'P': P}
        exec(open(G + 'build.py', encoding='utf-8').read(), g)
        dur = tl.GetEndFrame() - tl.GetStartFrame()
        project.RenderWithQuickExport('H.264 Master', {'TargetDir': d, 'CustomName': 'raw_' + FMT})
        t0 = time.monotonic()
        while time.monotonic() - t0 < 270:
            s = project.GetRenderWithQuickExportStatus()
            if s.get('JobStatus') != 'Rendering': break
            time.sleep(2)
        RES[f'{n}{FMT}'] = [dur, P['frames'], s.get('JobStatus')]
        pm.SaveProject()
pm.SaveProject(); pm.LoadProject('SIB_E47')
RES['now'] = pm.GetCurrentProject().GetName()
