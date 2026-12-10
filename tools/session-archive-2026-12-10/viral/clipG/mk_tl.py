# run in Resolve (unsafe): needs FMT, project; creates timeline SIB_E46_clip1<FMT> with 5 segments + Smooth Cut (1 frame) + compound + Fusion comp
pool = project.GetMediaPool(); root = pool.GetRootFolder()
clip = [c for c in root.GetClipList() if c.GetName()=="SIB_E46_sy_local_jenny_video.mp4"][0]
NAME = "SIB_E46_clip1" + FMT
for i in range(project.GetTimelineCount(),0,-1):
    t = project.GetTimelineByIndex(i)
    if t.GetName() == NAME: pool.DeleteTimelines([t])
SEG = [(98580,98930),(98934,99342),(99348,99591),(99597,100167)]
tl = pool.CreateEmptyTimeline(NAME); project.SetCurrentTimeline(tl)
tl.SetSetting("useCustomSettings","1")
tl.SetSetting("timelineResolutionWidth", "1080" if FMT=="V" else "1920"); tl.SetSetting("timelineResolutionHeight", "1920" if FMT=="V" else "1080")
pool.AppendToTimeline([{"mediaPoolItem":clip,"startFrame":a,"endFrame":b} for a,b in SEG])
v = [i for i in tl.GetItemListInTrack("video",1) if i.GetType()=="video"]
tr = [bool(v[k].AddTransition({"type":"Smooth Cut","category":"simple","position":"start","alignment":"center","duration":1})) for k in range(1,len(SEG))]
allv = tl.GetItemListInTrack("video",1)
cc = tl.CreateCompoundClip(allv, {"name": "clip1_cut_"+FMT})
after = [(i.GetName()[:14], i.GetType(), i.GetStart(), i.GetEnd()) for i in tl.GetItemListInTrack("video",1)]
it = tl.GetItemListInTrack("video",1)[0]
c = it.AddFusionComp()
mk_result = {"transitions": tr, "cc": bool(cc), "after": after, "comp": bool(c), "dur": tl.GetEndFrame(), "audio": len(tl.GetItemListInTrack("audio",1))}
