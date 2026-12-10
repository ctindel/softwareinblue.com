# Run in Resolve (run_script_unsafe) with FMT in 'V'/'H', NAME (str). Builds the whole frame in ONE clip-level Fusion comp.
import json
D = "/private/tmp/claude-501/s/030431507006/scratchpad/viral/clipG/"
STK = D + "stk2/s_b%02d_img.png"
FPS = 30
# full-frame cutaways (n, start_s, end_s): illustration replaces the talking head, speaker audio continues; new timeline seconds
CUTAWAYS = [(2, 6.6, 9.4), (3, 11.0, 13.4), (4, 15.0, 18.4), (5, 21.5, 24.1), (6, 27.6, 30.0), (8, 33.0, 36.2), (9, 40.1, 43.4), (10, 46.6, 49.9)]
ZOOM = [(0, 1.0), (74, 1.06), (240, 1.0), (416, 1.06), (596, 1.0), (769, 1.06), (949, 1.0), (1124, 1.06), (1304, 1.0), (1424, 1.06)]
HOOK = ("SHE DAYDREAMED IT.", "THEN IT HAPPENED")
HOOK_FR = (30, 174)
TAB = json.load(open(D + "tab.json"))[NAME][FMT]
BLUE = (0.3922, 0.5843, 0.9294)
L = {
 'V': dict(W=1080, H=1920, rx=0, ry=440, rw=1080, rh=860, vscale=1.417, vdx=0, handle_y=220, hook=(65, 1340, 950, 190), hook_size=0.09, handle_size=0.064, stk=580, hs=1.0),
 'H': dict(W=1920, H=1080, rx=200, ry=120, rw=1520, rh=855, vscale=0.7917, vdx=0, handle_y=60, hook=(560, 640, 800, 160), hook_size=0.07, handle_size=0.052, stk=700, hs=1.0),
}[FMT]
W, H = L['W'], L['H']
rx, ry, rw, rh = L['rx'], L['ry'], L['rw'], L['rh']
vcx, vcy = rx + rw / 2.0, ry + rh / 2.0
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
def text(s, cx, cy, size, font, style, rgb):
    t = comp.AddTool("TextPlus")
    t.SetInput("StyledText", s, 0); t.SetInput("Font", font, 0); t.SetInput("Style", style, 0)
    t.SetInput("Size", size, 0); t.SetInput("Center", [fx(cx), fy(cy)], 0)
    t.SetInput("Width", W, 0); t.SetInput("Height", H, 0); t.SetInput("UseFrameFormatSettings", 1, 0)
    col(t, *rgb); return t
def merge(bgt, fgt):
    m = comp.AddTool("Merge"); m.ConnectInput("Background", bgt); m.ConnectInput("Foreground", fgt); return m
def rectbg(x, y, w, h, rgba):
    b = comp.AddTool("Background")
    b.SetInput("Width", W, 0); b.SetInput("Height", H, 0); b.SetInput("UseFrameFormatSettings", 1, 0)
    b.SetInput("TopLeftRed", rgba[0], 0); b.SetInput("TopLeftGreen", rgba[1], 0); b.SetInput("TopLeftBlue", rgba[2], 0); b.SetInput("TopLeftAlpha", rgba[3], 0)
    m = comp.AddTool("RectangleMask")
    m.SetInput("MaskWidth", W, 0); m.SetInput("MaskHeight", H, 0); m.SetInput("UseFrameFormatSettings", 1, 0)
    m.SetInput("Center", [fx(x + w / 2.0), fy(y + h / 2.0)], 0)
    m.SetInput("Width", w / float(W), 0); m.SetInput("Height", h / float(H), 0)
    b.ConnectInput("EffectMask", m)
    return b

bg = comp.AddTool("Background")
bg.SetInput("Width", W, 0); bg.SetInput("Height", H, 0); bg.SetInput("UseFrameFormatSettings", 1, 0)
bg.SetInput("TopLeftRed", BLUE[0], 0); bg.SetInput("TopLeftGreen", BLUE[1], 0); bg.SetInput("TopLeftBlue", BLUE[2], 0); bg.SetInput("TopLeftAlpha", 1, 0)
# speaker video: scaled to fill the rectangle (crop), centered, stepped punch-in zoom, clipped to the rectangle
xf = comp.AddTool("Transform"); xf.ConnectInput("Input", mi)
xf.SetInput("Center", [fx(vcx + L['vdx']), fy(vcy)], 0)
xf.AddModifier("Size", "BezierSpline")
prev = None
for f, z in ZOOM:
    if prev is not None: xf.SetInput("Size", L['vscale'] * prev, f - 1)
    xf.SetInput("Size", L['vscale'] * z, f); prev = z
cur = merge(bg, xf)
vm = comp.AddTool("RectangleMask")
vm.SetInput("MaskWidth", W, 0); vm.SetInput("MaskHeight", H, 0); vm.SetInput("UseFrameFormatSettings", 1, 0)
vm.SetInput("Center", [fx(vcx), fy(vcy)], 0); vm.SetInput("Width", rw / float(W), 0); vm.SetInput("Height", rh / float(H), 0)
cur.ConnectInput("EffectMask", vm)

# cutaways: branded light backdrop inside the video rectangle + sticker with pop-in and slow push-in
for n, s, e in CUTAWAYS:
    f0 = int(round(s * FPS)); f1 = int(round(e * FPS))
    bd = rectbg(rx, ry, rw, rh, (0.91, 0.945, 1.0, 1.0))
    comp.Lock(); ld = comp.AddTool("Loader"); comp.Unlock(); ld.SetInput("Clip", STK % n, 0)
    ld.SetInput("GlobalOut", 5000, 0); ld.SetInput("GlobalIn", 0, 0)
    base = L['stk'] / 900.0
    sm = comp.AddTool("Merge"); sm.ConnectInput("Background", bd); sm.ConnectInput("Foreground", ld)
    sm.SetInput("Center", [fx(vcx), fy(vcy)], 0)
    kf(sm, "Size", [(f0, base * 0.78), (f0 + 8, base), (f1, base * 1.07)])
    m = comp.AddTool("Merge"); m.ConnectInput("Background", cur); m.ConnectInput("Foreground", sm)
    kf(m, "Blend", [(0, 0), (max(f0 - 1, 0), 0), (f0, 1), (f1 - 1, 1), (f1, 0)])
    cur = m

# name tab: white outline + cornflower box with white Futurama text, inset in the video's lower-left corner
tw_, th_ = TAB['w'], TAB['h']; tx = rx + 12; ty = ry + rh - 12 - th_
o = rectbg(tx - 4, ty - 4, tw_ + 8, th_ + 8, (1, 1, 1, 1))
bx = rectbg(tx, ty, tw_, th_, (BLUE[0], BLUE[1], BLUE[2], 1))
tt = text(NAME, tx + tw_ / 2.0, ty + th_ / 2.0 + TAB.get('dy', 0), TAB['size'], "Futurama", "Bold", (1, 1, 1))
cur = merge(cur, merge(merge(o, bx), tt))

# handle: black, centered in the blue band above the video
cur = merge(cur, text("@softwareinblue", W / 2.0, L['handle_y'], L['handle_size'], "DIN Condensed", "Bold", (0, 0, 0)))

# hook card (frames HOOK_FR); never overlaps the tab
hx, hy, hw, hh = L['hook']
card = rectbg(hx, hy, hw, hh, (1, 1, 1, 1))
h1 = text(HOOK[0], hx + hw / 2.0, hy + hh * 0.30, L['hook_size'], "Avenir Next Condensed", "Heavy", (0.04, 0.04, 0.04))
h2 = text(HOOK[1], hx + hw / 2.0, hy + hh * 0.72, L['hook_size'], "Avenir Next Condensed", "Heavy", (0.91, 0.16, 0.043))
hm = comp.AddTool("Merge"); hm.ConnectInput("Background", cur); hm.ConnectInput("Foreground", merge(merge(card, h1), h2))
kf(hm, "Blend", [(0, 0), (HOOK_FR[0] - 1, 0), (HOOK_FR[0], 1), (HOOK_FR[1] - 1, 1), (HOOK_FR[1], 0)])
mo.ConnectInput("Input", hm)
build_result = {"tools": len(comp.GetToolList()), "tab": [tx, ty, tw_, th_]}
