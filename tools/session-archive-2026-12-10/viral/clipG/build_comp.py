# Run inside Resolve (run_script_unsafe) with FMT = 'V' or 'H' and BEATS defined by caller context.
# Builds the whole brand frame in ONE Fusion comp on the compound clip of the current timeline.
STK = "/private/tmp/claude-501/s/030431507006/scratchpad/viral/clipG/stk/s_b%02d_img.png"
FPS = 30
BEATS = [  # (n, start_s, end_s, slotV, slotH)   new cut-timeline seconds (1558 frames, 4 filler cuts)
    (1, 0.2, 4.8, "BR", "R1"), (2, 7.2, 10.4, "BL", "L1"), (3, 10.6, 13.467, "BR", "R2"),
    (4, 14.067, 18.667, "BL", "L2"), (5, 20.667, 24.067, "BR", "R1"), (6, 24.667, 29.233, "BL", "L1"),
    (7, 30.033, 33.267, "BR", "R2"), (8, 33.467, 38.867, "BL", "L2"), (9, 40.267, 44.867, "BR", "R1"),
    (10, 46.267, 51.867, "BL", "L1"),
]
AVAILABLE = AVAILABLE  # provided by caller: list of beat numbers with image files
ZOOM = [(0, 1.0), (74, 1.06), (240, 1.0), (416, 1.06), (596, 1.0), (769, 1.06), (949, 1.0), (1124, 1.06), (1304, 1.0), (1424, 1.06)]
HOOK = ("SHE DAYDREAMED IT.", "THEN IT HAPPENED")
HOOK_FR = (30, 174)
NAME = "Jenny White"
L = {
 'V': dict(W=1080, H=1920, vcx=540, vcy=960, vscale=1.0, handle_y=328, tab=(0, 1124, 410, 140), hook=(65, 400, 950, 220),
           slots=dict(BL=(270, 1600, 360), BR=(810, 1600, 360)), hook_size=0.09, handle_size=0.064, tab_size=0.083),
 'H': dict(W=1920, H=1080, vcx=960, vcy=537, vscale=1420 / 1920.0, handle_y=69, tab=(250, 812, 370, 125), hook=(491, 636, 938, 162),
           slots=dict(L1=(125, 380, 220), R1=(1795, 380, 220), L2=(125, 700, 220), R2=(1795, 700, 220)), hook_size=0.07, handle_size=0.064, tab_size=0.045),
}[FMT]
W, H = L['W'], L['H']
tl = project.GetCurrentTimeline()
it = tl.GetItemListInTrack("video", 1)[0]
comp = it.GetFusionCompByIndex(1)
for k, t in list(comp.GetToolList().items()):
    if t.GetAttrs()["TOOLS_RegID"] not in ("MediaIn", "MediaOut"):
        t.Delete()
mi = comp.FindTool("MediaIn1"); mo = comp.FindTool("MediaOut1")

def fy(ypx): return 1.0 - ypx / float(H)
def fx(xpx): return xpx / float(W)
def kf(tool, inp, pts):
    tool.AddModifier(inp, "BezierSpline")
    for f, v in pts: tool.SetInput(inp, v, f)
def col(t, r, g, b, n=1):
    t.SetInput("Red%d" % n, r, 0); t.SetInput("Green%d" % n, g, 0); t.SetInput("Blue%d" % n, b, 0)
def text(s, cx, cy, size, font, style, rgb, left=None):
    t = comp.AddTool("TextPlus")
    t.SetInput("StyledText", s, 0); t.SetInput("Font", font, 0); t.SetInput("Style", style, 0)
    t.SetInput("Size", size, 0); t.SetInput("Center", [fx(cx), fy(cy)], 0)
    t.SetInput("Width", W, 0); t.SetInput("Height", H, 0); t.SetInput("UseFrameFormatSettings", 1, 0)
    col(t, *rgb)
    if left: t.SetInput("HorizontalLeftCenterRight", 0, 0)
    return t
def merge(bgt, fgt):
    m = comp.AddTool("Merge"); m.ConnectInput("Background", bgt); m.ConnectInput("Foreground", fgt); return m
def rectbg(x, y, w, h, rgba, radius=0.0):
    b = comp.AddTool("Background")
    b.SetInput("Width", W, 0); b.SetInput("Height", H, 0); b.SetInput("UseFrameFormatSettings", 1, 0)
    b.SetInput("TopLeftRed", rgba[0], 0); b.SetInput("TopLeftGreen", rgba[1], 0); b.SetInput("TopLeftBlue", rgba[2], 0); b.SetInput("TopLeftAlpha", rgba[3], 0)
    m = comp.AddTool("RectangleMask")
    m.SetInput("MaskWidth", W, 0); m.SetInput("MaskHeight", H, 0); m.SetInput("UseFrameFormatSettings", 1, 0)
    m.SetInput("Center", [fx(x + w / 2.0), fy(y + h / 2.0)], 0)
    m.SetInput("Width", w / float(W), 0); m.SetInput("Height", h / float(H), 0)
    if radius: m.SetInput("CornerRadius", radius, 0)
    b.ConnectInput("EffectMask", m)
    return b

# background + video
bg = comp.AddTool("Background")
bg.SetInput("Width", W, 0); bg.SetInput("Height", H, 0); bg.SetInput("UseFrameFormatSettings", 1, 0)
bg.SetInput("TopLeftRed", 0.3922, 0); bg.SetInput("TopLeftGreen", 0.5843, 0); bg.SetInput("TopLeftBlue", 0.9294, 0); bg.SetInput("TopLeftAlpha", 1, 0)
xf = comp.AddTool("Transform"); xf.ConnectInput("Input", mi)
xf.SetInput("Center", [fx(L['vcx']), fy(L['vcy'])], 0)
# punch-in: stepped scale changes (hard jump, covers the filler cut), one frame apart
xf.AddModifier("Size", "BezierSpline")
prev = None
for f, z in ZOOM:
    if prev is not None: xf.SetInput("Size", L['vscale'] * prev, f - 1)
    xf.SetInput("Size", L['vscale'] * z, f); prev = z
cur = merge(bg, xf)
vw = W if FMT == 'V' else 1420; vh = 607 if FMT == 'V' else 799
vm = comp.AddTool("RectangleMask")
vm.SetInput("MaskWidth", W, 0); vm.SetInput("MaskHeight", H, 0); vm.SetInput("UseFrameFormatSettings", 1, 0)
vm.SetInput("Center", [fx(L['vcx']), fy(L['vcy'])], 0)
vm.SetInput("Width", vw / float(W), 0); vm.SetInput("Height", vh / float(H), 0)
cur.ConnectInput("EffectMask", vm)

# name tab
tx, ty, tw, th = L['tab']
tab = rectbg(tx, ty, tw, th, (0.3922, 0.5843, 0.9294, 1))
tname = text(NAME, tx + tw / 2.0, ty + th / 2.0, L['tab_size'], "Futurama", "Bold", (1, 1, 1))
cur = merge(cur, merge(tab, tname))

# handle
hd = text("@softwareinblue", W / 2.0, L['handle_y'], L['handle_size'], "DIN Condensed", "Bold", (1, 1, 1))
cur = merge(cur, hd)

# hook card, frames HOOK_FR
hx, hy, hw, hh = L['hook']
card = rectbg(hx, hy, hw, hh, (1, 1, 1, 1))
h1 = text(HOOK[0], hx + hw / 2.0, hy + hh * 0.30, L['hook_size'], "Avenir Next Condensed", "Heavy", (0.04, 0.04, 0.04))
h2 = text(HOOK[1], hx + hw / 2.0, hy + hh * 0.72, L['hook_size'], "Avenir Next Condensed", "Heavy", (0.91, 0.16, 0.043))
hookm = merge(merge(card, h1), h2)
m = comp.AddTool("Merge"); m.ConnectInput("Background", cur); m.ConnectInput("Foreground", hookm)
kf(m, "Blend", [(0, 0), (HOOK_FR[0] - 1, 0), (HOOK_FR[0], 1), (HOOK_FR[1] - 1, 1), (HOOK_FR[1], 0)])
cur = m

# illustrations: pop-in 8 frames (80% -> 100%, ease-out), slow 100 -> 106% during hold, 4-frame fade out
for n, s, e, sv, sh in BEATS:
    if n not in AVAILABLE: continue
    sx, sy, sz = L['slots'][sv if FMT == 'V' else sh]
    comp.Lock(); ld = comp.AddTool("Loader"); comp.Unlock(); ld.SetInput("Clip", STK % n, 0)
    ld.SetInput("GlobalOut", 5000, 0); ld.SetInput("GlobalIn", 0, 0)
    ld.SetInput("ClipTimeEnd", 0, 0) if False else None
    base = sz / 640.0
    f0 = max(0, int(round(s * FPS))); f1 = int(round(e * FPS))
    mm = comp.AddTool("Merge"); mm.ConnectInput("Background", cur); mm.ConnectInput("Foreground", ld)
    mm.SetInput("Center", [fx(sx), fy(sy)], 0)
    kf(mm, "Size", [(f0, base * 0.8), (f0 + 8, base), (f1, base * 1.06)])
    kf(mm, "Blend", [(0, 0), (max(f0 - 1, 0), 0), (f0, 1), (f1 - 4, 1), (f1, 0)])
    cur = mm
mo.ConnectInput("Input", cur)
result = {"tools": len(comp.GetToolList())}
