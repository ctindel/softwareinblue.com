# Run in Resolve (run_script_unsafe) with FMT in 'V'/'H' and NAME. v3: six story cutaways (cutaway_plan_v2.md), hook card mid-frame, name tab, handle.
import json, math
D = "/private/tmp/claude-501/s/030431507006/scratchpad/viral/clipG/"
C1 = "/private/tmp/claude-501/s/030431507006/scratchpad/viral/c1/"
CUT = C1 + "cut/cut_%s_img.png"
FPS = 30
HOOK = ("A SALES TEAM", "INSIDE A PRISON")
HOOK_FR = (0, 228)
HOOK_ON = globals().get('HOOK_ON', True)
ZB = 1.04 if FMT == 'V' else 1.06
ZOOM = [(0, 1.0), (52, ZB), (162, 1.0), (204, ZB), (248, 1.0), (294, ZB), (374, 1.0), (518, ZB), (695, 1.0), (872, ZB), (910, 1.0), (1030, ZB), (1146, 1.0), (1217, ZB), (1330, 1.0), (1441, ZB), (1585, 1.0)]
SPK = [(0, 162, 'steve'), (162, 1802, 'jenny')]
FACEX = {'steve': 690, 'jenny': 730}
NAMES = {'steve': 'Steve Mayzak', 'jenny': 'Jenny White'}
F1PX = globals().get('F1PX', 1254)
CM = 0.8 if FMT == 'V' else 1.0
VRH = globals().get('VRH', 1350); VSCALE = globals().get('VSCALE', 2.222)
TABS = {k: json.load(open(D + "tab.json"))[v][FMT] for k, v in NAMES.items()}
BLUE = (0.3922, 0.5843, 0.9294); NAVY = (0.1176, 0.2275, 0.4314); YEL = (1.0, 0.8235, 0.2471); RED = (0.898, 0.2196, 0.2314); PAPER = (0.8627, 0.9098, 0.9843)
L = {
 'V': dict(W=1080, H=1920, rx=0, ry=270, rw=1080, rh=980, vry=270, vrh=VRH, vscale=VSCALE, handle_y=135, hook=(176, 195, 728, 300), hook_size=0.1453, vsh=0, hook_one=False, handle_size=0.064, tp=64),
 'H': dict(W=1920, H=1080, rx=200, ry=120, rw=1520, rh=855, vry=120, vrh=855, vscale=0.7917, handle_y=60, hook=(423, 124, 1074, 124), hook_size=0.0649, vsh=0, hook_one=True, handle_size=0.052, tp=64),
}[FMT]
W, H = L['W'], L['H']; rx, ry, rw, rh = L['rx'], L['ry'], L['rw'], L['rh']
vry, vrh = L['vry'], L['vrh']
vcx, vcy = rx + rw / 2.0, vry + vrh / 2.0
BBOX = json.load(open(C1 + 'cut/bbox.json'))
ART = (30, 330, 1020, 740) if FMT == 'V' else (230, 175, 1460, 545)   # x0, y0, w, h: free area between the video top margin and the caption box
OLD = 0.84 if FMT == 'V' else 0.99
SSF = rw / 1536.0 if FMT == 'H' else 860 / 1024.0   # V: scenes keep the 860 px height used in v2 (13% cropped each side, key content is inside the centre)
SSC = max(rw / 1536.0, rh / 1024.0)     # cover scale for opaque scenes
SS = SSF
YM = 860.0 / 980 if FMT == 'V' else 1.0
tl = project.GetCurrentTimeline()
it = tl.GetItemListInTrack("video", 1)[0]
comp = it.GetFusionCompByIndex(1)
for k, t in list(comp.GetToolList().items()):
    if t.GetAttrs()["TOOLS_RegID"] not in ("MediaIn", "MediaOut"): t.Delete()
mi = comp.FindTool("MediaIn1"); mo = comp.FindTool("MediaOut1")
def fy(ypx): return 1.0 - ypx / float(H)
def fx(xpx): return xpx / float(W)
def XT(x): return x
SS = 0.5; SCX = 0.0; SCY = 0.0; FSC = 1.0
def scene(name):
    global SS, SCX, SCY, FSC
    x0, y0, x1, y1 = BBOX[name]; bw, bh = x1 - x0, y1 - y0
    SS = min(ART[2] / float(bw), ART[3] / float(bh)) * 0.94   # contain fit with headroom for the 4-8% push-in
    ax, ay = ART[0] + ART[2] / 2.0, ART[1] + ART[3] / 2.0
    SCX = ax - ((x0 + x1) / 2.0 - 768) * SS; SCY = ay - ((y0 + y1) / 2.0 - 512) * SS
    FSC = SS / OLD
def PT(fxr, fyup):
    return [(SCX + (fxr - 0.5) * 1536 * SS) / W, 1.0 - (SCY + ((1 - fyup) - 0.5) * 1024 * SS) / H]   # scene fractions (u, v up) -> canvas fractions
def SZ(p): return p * FSC / (0.867 * W)
def kf(tool, inp, pts):
    tool.AddModifier(inp, "BezierSpline")
    if inp in ("Blend", "Size") and pts[0][1] == 0 and pts[0][0] > 40:   # hold 0 well before the first key: the auto-smoothed spline otherwise leaks 2-6% (ghost text/art) many frames early
        pts = [(0, 0), (pts[0][0] // 2, 0), (pts[0][0] - 20, 0), (pts[0][0] - 8, 0)] + list(pts)
    for f, v in pts: tool.SetInput(inp, v, f)
def xy(tool, inp, pts):
    tool.AddModifier(inp, "XYPath")
    for f, v in pts: tool.SetInput(inp, v, f)
def col(t, r, g, b, n=1):
    t.SetInput("Red%d" % n, r, 0); t.SetInput("Green%d" % n, g, 0); t.SetInput("Blue%d" % n, b, 0)
def text(s, cx, cy, size, font, style, rgb):
    t = comp.AddTool("TextPlus")
    t.SetInput("StyledText", s, 0); t.SetInput("Font", font, 0); t.SetInput("Style", style, 0)
    t.SetInput("Size", size, 0); t.SetInput("Center", [cx, cy], 0)
    t.SetInput("Width", W, 0); t.SetInput("Height", H, 0); t.SetInput("UseFrameFormatSettings", 1, 0)
    col(t, *rgb); return t
def merge(bgt, fgt):
    m = comp.AddTool("Merge"); m.ConnectInput("Background", bgt); m.ConnectInput("Foreground", fgt); return m
def rectbg(x, y, w, h, rgb, a=1.0, radius=0.0):
    b = comp.AddTool("Background")
    b.SetInput("Width", W, 0); b.SetInput("Height", H, 0); b.SetInput("UseFrameFormatSettings", 1, 0)
    b.SetInput("TopLeftRed", rgb[0], 0); b.SetInput("TopLeftGreen", rgb[1], 0); b.SetInput("TopLeftBlue", rgb[2], 0); b.SetInput("TopLeftAlpha", a, 0)
    m = comp.AddTool("RectangleMask")
    m.SetInput("MaskWidth", W, 0); m.SetInput("MaskHeight", H, 0); m.SetInput("UseFrameFormatSettings", 1, 0)
    m.SetInput("Center", [fx(x + w / 2.0), fy(y + h / 2.0)], 0)
    m.SetInput("Width", w / float(W), 0); m.SetInput("Height", h / float(H), 0)
    if radius: m.SetInput("CornerRadius", radius, 0)
    b.ConnectInput("EffectMask", m)
    return b, m
def wipe_bar(cur, fxr0, fxr1, fyup, hpx, f0, f1, rgb):
    hpx = int(hpx * FSC)
    """left-to-right draw-on bar inside the video rectangle (fractions of the rectangle), frames f0..f1"""
    b = comp.AddTool("Background")
    b.SetInput("Width", W, 0); b.SetInput("Height", H, 0); b.SetInput("UseFrameFormatSettings", 1, 0)
    b.SetInput("TopLeftRed", rgb[0], 0); b.SetInput("TopLeftGreen", rgb[1], 0); b.SetInput("TopLeftBlue", rgb[2], 0); b.SetInput("TopLeftAlpha", 1, 0)
    m = comp.AddTool("RectangleMask"); m.SetInput("MaskWidth", W, 0); m.SetInput("MaskHeight", H, 0); m.SetInput("UseFrameFormatSettings", 1, 0)
    m.SetInput("Height", hpx / float(H), 0)
    xa, xb = PT(fxr0, fyup)[0], PT(fxr1, fyup)[0]; yy = PT(0, fyup)[1]
    kf(m, "Width", [(f0 - 1, 0.0005), (f0, 0.0005), (f1, xb - xa)])
    xy(m, "Center", [(f0 - 1, [xa, yy]), (f0, [xa, yy]), (f1, [(xa + xb) / 2.0, yy])])
    b.ConnectInput("EffectMask", m)
    mb = merge(cur, b); kf(mb, "Blend", [(f0 - 2, 0), (f0 - 1, 0), (f0, 1)])
    return mb
def loader(name):
    comp.Lock(); ld = comp.AddTool("Loader"); comp.Unlock()
    ld.SetInput("Clip", CUT % name, 0); ld.SetInput("GlobalOut", 5000, 0); ld.SetInput("GlobalIn", 0, 0)
    return ld
def layer(cur, name, f0, f1, size0, size1, c0=None, c1=None, blend=None, blur=0, desat=False, mask=None, cen=None):
    ld = loader(name); src = ld
    if desat:
        cc = comp.AddTool("ColorCorrector"); cc.ConnectInput("Input", ld); cc.SetInput("Saturation", 0.0, 0); src = cc
    if blur:
        bl = comp.AddTool("Blur"); bl.ConnectInput("Input", src); bl.SetInput("XBlurSize", blur, 0); bl.SetInput("YBlurSize", blur, 0); src = bl
    m = merge(cur, src)
    ctr = cen if cen is not None else [SCX / W, 1.0 - SCY / H]
    m.SetInput("Center", ctr, 0)
    if c0 is not None:
        xy(m, "Center", [(f0, [ctr[0] + c0[0] / W, ctr[1] + c0[1] / H]), (f1, [ctr[0] + c1[0] / W, ctr[1] + c1[1] / H])])
    kf(m, "Size", [(f0, size0), (f1, size1)])
    if blend: kf(m, "Blend", blend)
    if mask is not None: m.ConnectInput("EffectMask", mask)
    return m
def boil(m, fa, fb, base=0.0):
    pts = [(f, base + 1.2 * math.sin((f // 4) * 2.4)) for f in range(fa, fb, 4)]
    kf(m, "Angle", pts)
def poptext(cur, s, fxr, fyup, fpop, fend, p, font, style, rgb, angle=0.0, box=None, ghost=None):
    """text (optional highlight box behind) popping 0 -> 1.12 -> 1.0 over 8 frames, boil, visible until fend; ghost: (frame, level) dims it"""
    c = PT(fxr, fyup)
    t = text(s, c[0], c[1], SZ(p), font, style, rgb)
    pe = p * FSC
    grp = t
    if box:
        bw, bh, brgb = box
        bw = max(bw * FSC, len(s) * pe * 0.64 + 30); bh = bh * FSC
        bx, _ = rectbg(c[0] * W - bw / 2.0, (1 - c[1]) * H - bh / 2.0, bw, bh, brgb)
        grp = merge(bx, t)
    m = merge(cur, grp)
    m.SetInput("Pivot", c, 0)
    kf(m, "Size", [(fpop - 1, 0.0), (fpop, 0.0), (fpop + 5, 1.12), (fpop + 8, 1.0)])
    blend = [(fpop - 1, 0), (fpop, 1)]
    if ghost: blend += [(ghost[0] - 1, 1), (ghost[0], ghost[1])]
    blend += [(fend - 1, blend[-1][1]), (fend, 0)]
    kf(m, "Blend", blend)
    kf(m, "Angle", [(f, angle + 1.2 * math.sin((f // 4) * 2.4)) for f in range(fpop, fend, 4)])
    return m
def dots(cur, pts, f0, f1, rgb, p=44):
    n = len(pts)
    for i, (px_, py_) in enumerate(pts):
        d = text("●", px_, py_, SZ(p), "Arial", "Bold", rgb)
        m = merge(cur, d)
        fa = int(round(f0 + (f1 - f0) * i / max(n - 1, 1)))
        kf(m, "Blend", [(fa - 1, 0), (fa, 1)])
        cur = m
    return cur
def bez(p0, p1, p2, p3, n):
    out = []
    for i in range(n):
        t = i / float(n - 1)
        out.append([(1 - t) ** 3 * p0[k] + 3 * (1 - t) ** 2 * t * p1[k] + 3 * (1 - t) * t * t * p2[k] + t ** 3 * p3[k] for k in (0, 1)])
    return out
def cutaway(cur, f0, f1, build):
    """backdrop in the video rectangle + content built by build(chain, f0, f1); hard cuts in and out"""
    bd, _ = rectbg(rx, vry, rw, vrh, PAPER)
    # content composited over the backdrop; clip to the rectangle
    inner = build(bd, f0, f1)
    mk = comp.AddTool("RectangleMask"); mk.SetInput("MaskWidth", W, 0); mk.SetInput("MaskHeight", H, 0); mk.SetInput("UseFrameFormatSettings", 1, 0)
    mk.SetInput("Center", [fx(vcx), fy(vcy)], 0); mk.SetInput("Width", rw / float(W), 0); mk.SetInput("Height", vrh / float(H), 0)
    m = comp.AddTool("Merge"); m.ConnectInput("Background", cur); m.ConnectInput("Foreground", inner)
    m.ConnectInput("EffectMask", mk)
    kf(m, "Blend", [(0, 0), (f0 - 1, 0), (f0, 1), (f1 - 1, 1), (f1, 0)])
    return m

# ---------------- base: background, speaker video (cropped, punch-in zoom, clipped), name tab, handle
bg = comp.AddTool("Background")
bg.SetInput("Width", W, 0); bg.SetInput("Height", H, 0); bg.SetInput("UseFrameFormatSettings", 1, 0)
bg.SetInput("TopLeftRed", BLUE[0], 0); bg.SetInput("TopLeftGreen", BLUE[1], 0); bg.SetInput("TopLeftBlue", BLUE[2], 0); bg.SetInput("TopLeftAlpha", 1, 0)
xf = comp.AddTool("Transform"); xf.ConnectInput("Input", mi)
K_ = L['vscale'] * 0.84375 if FMT == 'V' else 0.0
def spk_center(sp): return [fx(vcx - (FACEX[sp] - 640) * K_), fy(vcy + L["vsh"])]
xf.AddModifier("Center", "XYPath")
xf.SetInput("Center", spk_center('steve'), 0)
xf.SetInput("Center", spk_center('steve'), SPK[1][0] - 1)
xf.SetInput("Center", spk_center('jenny'), SPK[1][0])
xf.AddModifier("Size", "BezierSpline")
prev = None
for f, z in ZOOM:
    if prev is not None: xf.SetInput("Size", L['vscale'] * prev, f - 1)
    xf.SetInput("Size", L['vscale'] * z, f); prev = z
cur = merge(bg, xf)
vm = comp.AddTool("RectangleMask")
vm.SetInput("MaskWidth", W, 0); vm.SetInput("MaskHeight", H, 0); vm.SetInput("UseFrameFormatSettings", 1, 0)
vm.SetInput("Center", [fx(vcx), fy(vcy)], 0); vm.SetInput("Width", rw / float(W), 0); vm.SetInput("Height", vrh / float(H), 0)
cur.ConnectInput("EffectMask", vm)

# ---------------- C1 (static): the trailer call center, label pops in
def build_C1(c, f0, f1):
    scene('C1')
    c = layer(c, "C1", f0, f1, SS, SS * 1.06, (0, 0), (0, -8))
    c = poptext(c, "PHOENIX, AZ", 0.30, 0.86, f0 + 14, f1, L['tp'] * 1.1, "Marker Felt", "Wide", NAVY, box=(rw * 0.3, L['tp'] * 1.5, YEL))
    return c
# ---------------- C2 (animated): women fill the desks, counter 1..7
def build_C2(c, f0, f1):
    scene('C2')
    x0_, y0_, x1_, y1_ = BBOX['C2']; bw_, bh_ = x1_ - x0_, y1_ - y0_
    # grid of 8 slots (4 x 2); seven fill, popping 8 frames apart from 'six' on
    cols = 4; cellw = ART[2] / float(cols); R1, R2, RL = (0.20, 0.52, 0.86) if FMT == 'V' else (0.20, 0.55, 0.85)
    sc_ = min(cellw / bw_, (ART[3] * (0.34 if FMT == 'V' else 0.34)) / bh_) * 0.95
    for k in range(7):
        r_, c_ = divmod(k, cols)
        cx_ = ART[0] + cellw * (c_ + 0.5); cy_ = ART[1] + ART[3] * (R1 if r_ == 0 else R2)
        ld = loader("C2"); m = merge(c, ld)
        m.SetInput("Center", [(cx_ - ((x0_ + x1_) / 2.0 - 768) * sc_) / W, 1.0 - (cy_ - ((y0_ + y1_) / 2.0 - 512) * sc_) / H], 0)
        fa = f0 + 8 + k * 9
        kf(m, "Size", [(fa - 1, 0.0), (fa, 0.0), (fa + 5, sc_ * 1.12), (fa + 8, sc_)])
        kf(m, "Blend", [(fa - 1, 0), (fa, 1)])
        c = m
    # counter 1..7 in the middle band
    for k in range(7):
        fa = f0 + 8 + k * 9; fb = fa + 9 if k < 6 else f1
        t = text(str(k + 1), (ART[0] + cellw * 3.5) / W, 1.0 - (ART[1] + ART[3] * R2) / H, SZ(L['tp'] * 3.0), "Marker Felt", "Wide", NAVY)
        m = merge(c, t)
        kf(m, "Blend", [(fa - 1, 0), (fa, 1), (fb - 1, 1), (fb, 0 if k < 6 else 1)])
        c = m
    c = poptext(c, "WOMEN", 0.50, 0.5 - (ART[1] + ART[3] * RL - SCY) / (1024.0 * SS), f0 + 6, f1, L['tp'] * 1.2, "Marker Felt", "Wide", NAVY, box=(rw * 0.3, L['tp'] * 1.5, YEL))
    return c
# ---------------- C3 (animated): globe dots, counter 7 -> 700
def build_C3(c, f0, f1):
    scene('C3')
    c = layer(c, "C3", f0, f1, SS * 0.96, SS * 1.04)
    for k, (txt, fa) in enumerate((("7", 6), ("70", 12), ("300", 18), ("700", 24))):
        fb = [12, 18, 24, 999][k]
        t = text(txt, *PT(0.50, 0.50), SZ(L['tp'] * 2.6), "Marker Felt", "Wide", NAVY)
        m = merge(c, t)
        kf(m, "Blend", [(f0 + fa - 1, 0), (f0 + fa, 1), (min(f0 + fb - 1, f1), 1), (min(f0 + fb, f1 + 1), 0 if k < 3 else 1)])
        kf(m, "Size", [(f0 + fa - 1, 0.0), (f0 + fa, 0.0), (f0 + fa + 3, 1.1), (f0 + fa + 5, 1.0)])
        c = m
    c = poptext(c, "EMPLOYEES", 0.50, 0.29, f0 + 28, f1, L['tp'] * 1.2, "Marker Felt", "Wide", NAVY, box=(rw * 0.3, L['tp'] * 1.5, YEL))
    return c
# ---------------- C4 (static): Arizona and Indiana pins on a US map
def build_C4(c, f0, f1):
    scene('C4')
    c = layer(c, "C4", f0, f1, SS, SS * 1.05)
    for nm, u, v, fa in (("ARIZONA", MAP_AZ[0], MAP_AZ[1], 36), ("INDIANA", MAP_IN[0], MAP_IN[1], 54)):
        pin = text("\u25cf", *PT(u, v), SZ(L['tp'] * 1.6), "Arial", "Bold", RED)
        m = merge(c, pin); kf(m, "Size", [(f0 + fa - 1, 0.0), (f0 + fa, 0.0), (f0 + fa + 5, 1.2), (f0 + fa + 8, 1.0)]); kf(m, "Blend", [(f0 + fa - 1, 0), (f0 + fa, 1)])
        m.SetInput("Pivot", PT(u, v), 0); c = m
        c = poptext(c, nm, u + (-0.02 if nm == "ARIZONA" else 0.0), v - (0.17 if nm == "ARIZONA" else 0.13), f0 + fa + 3, f1, L['tp'], "Marker Felt", "Wide", NAVY, box=(rw * 0.17, L['tp'] * 1.5, PAPER))
    return c
MAP_AZ = globals().get('MAP_AZ', (0.335, 0.600)); MAP_IN = globals().get('MAP_IN', (0.655, 0.745))
for f0, f1, fn in ((733, 867, build_C1), (909, 1050, build_C2), (1464, 1545, build_C3), (1587, 1695, build_C4)):
    if fn.__name__[-2:] in AVAILABLE_CUTS:
        cur = cutaway(cur, f0, f1, fn)

# ---------------- name tab (box from measured text), handle, hook card
for sp, f0_, f1_ in ((x[2], x[0], x[1]) for x in SPK):
    TAB = TABS[sp]; tw_, th_ = TAB['w'], TAB['h']; tx = rx; ty = vry + vrh - th_
    bx, _ = rectbg(tx, ty, tw_, th_, BLUE)
    tt = text(NAMES[sp], fx(tx + tw_ / 2.0), fy(ty + th_ / 2.0 + TAB.get('dy', 0)), TAB['size'], "Futurama", "Bold", (1, 1, 1))
    grp = merge(bx, tt); mt = merge(cur, grp)
    kf(mt, "Blend", [(0, 1), (f1_ - 1, 1), (f1_, 0)] if f0_ == 0 else [(0, 0), (f0_ - 1, 0), (f0_, 1)])
    cur = mt
cur = merge(cur, text("@softwareinblue", 0.5, fy(L['handle_y']), L['handle_size'], "DIN Condensed", "Bold", (0, 0, 0)))
hx, hy, hw, hh = L['hook']
if HOOK_ON:
    card, _ = rectbg(hx, hy, hw, hh, (1, 1, 1), radius=0.18)
    if L['hook_one']:
        P_ = L['hook_size'] * 0.867 * W; tot = 9.5 * P_; x0_ = hx + hw / 2.0 - tot / 2.0
        h1 = text(HOOK[0], fx(x0_ + 2.0 * P_), fy(hy + hh / 2.0), L['hook_size'], "Avenir Next Condensed", "Heavy", (0.04, 0.04, 0.04))
        h2 = text(HOOK[1], fx(x0_ + 7.0 * P_), fy(hy + hh / 2.0), L['hook_size'], "Avenir Next Condensed", "Heavy", (0.91, 0.16, 0.043))
    else:
        h1 = text(HOOK[0], fx(hx + hw / 2.0), fy(hy + hh * 0.28), L['hook_size'], "Avenir Next Condensed", "Heavy", (0.04, 0.04, 0.04))
        h2 = text(HOOK[1], fx(hx + hw / 2.0), fy(hy + hh * 0.72), L['hook_size'], "Avenir Next Condensed", "Heavy", (0.91, 0.16, 0.043))
    hm = comp.AddTool("Merge"); hm.ConnectInput("Background", cur); grp = merge(merge(card, h1), h2); hm.ConnectInput("Foreground", grp)
    hc = [fx(hx + hw / 2.0), fy(hy + hh / 2.0)]
    hm.SetInput("Pivot", hc, 0)
    kf(hm, "Blend", [(0, 1), (HOOK_FR[1] - 7, 1), (HOOK_FR[1] - 1, 0), (HOOK_FR[1], 0)])
    kf(hm, "Size", [(0, 1.0), (HOOK_FR[1] - 7, 1.0), (HOOK_FR[1] - 1, 0.9)])
    mo.ConnectInput("Input", hm)
else:
    mo.ConnectInput("Input", cur)
build_result = {"tools": len(comp.GetToolList())}
