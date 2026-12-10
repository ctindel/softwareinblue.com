# Run in Resolve (run_script_unsafe) with FMT in 'V'/'H' and NAME. v3: six story cutaways (cutaway_plan_v2.md), hook card mid-frame, name tab, handle.
import json, math
D = "/private/tmp/claude-501/s/030431507006/scratchpad/viral/clipG/"
CUT = D + "cut/cut_%s_img.png"
FPS = 30
HOOK = ("DAYDREAMED IN PRISON.", "CAME BACK AS THE SPEAKER.")
HOOK_FR = (0, 228)
HOOK_ON = globals().get('HOOK_ON', True)
ZB = 1.04 if FMT == 'V' else 1.06
ZOOM = [(0, 1.0), (110, ZB), (253, 1.0), (429, ZB), (609, 1.0), (783, ZB), (963, 1.0), (1137, ZB), (1317, 1.0), (1437, ZB)]
F1PX = globals().get('F1PX', 1254)
CM = 0.8 if FMT == 'V' else 1.0
VRH = globals().get('VRH', 1350); VSCALE = globals().get('VSCALE', 2.222)
TAB = json.load(open(D + "tab.json"))[NAME][FMT]
BLUE = (0.3922, 0.5843, 0.9294); NAVY = (0.1176, 0.2275, 0.4314); YEL = (1.0, 0.8235, 0.2471); RED = (0.898, 0.2196, 0.2314); PAPER = (0.8627, 0.9098, 0.9843)
L = {
 'V': dict(W=1080, H=1920, rx=0, ry=270, rw=1080, rh=980, vry=270, vrh=VRH, vscale=VSCALE, handle_y=135, hook=(66, 195, 948, 270), hook_size=0.1153, vsh=0, hook_one=False, handle_size=0.064, tp=64),
 'H': dict(W=1920, H=1080, rx=200, ry=120, rw=1520, rh=855, vry=120, vrh=855, vscale=0.7917, handle_y=60, hook=(452, 93, 1016, 163), hook_size=0.0709, hook_fr=(0.264, 0.736), vsh=0, hook_one=False, handle_size=0.052, tp=64),
}[FMT]
W, H = L['W'], L['H']; rx, ry, rw, rh = L['rx'], L['ry'], L['rw'], L['rh']
vry, vrh = L['vry'], L['vrh']
vcx, vcy = rx + rw / 2.0, vry + vrh / 2.0
BBOX = json.load(open(D + 'cut/bbox.json'))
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
xf.SetInput("Center", [fx(vcx), fy(vcy + L["vsh"])], 0)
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

# ---------------- A. sketch becomes real (f303-375)
def build_A(c, f0, f1):
    scene('A1')
    # ghost sketch (desaturated, 0.35) fades in L0-L10, then the inked scene wipes in left to right L10-L46
    c = layer(c, "A1", f0, f1, SS, SS * 1.04, blend=[(f0 - 1, 0), (f0, 0), (f0 + 10, 0.35)], desat=True)
    wm = comp.AddTool("RectangleMask"); wm.SetInput("MaskWidth", W, 0); wm.SetInput("MaskHeight", H, 0); wm.SetInput("UseFrameFormatSettings", 1, 0)
    wm.SetInput("Height", vrh / float(H), 0); wm.SetInput("SoftEdge", 0.03, 0)
    xa = fx(rx); xb = fx(rx + rw)
    kf(wm, "Width", [(f0 + 9, 0.0005), (f0 + 10, 0.0005), (f0 + 46, xb - xa + 0.05)])
    xy(wm, "Center", [(f0 + 9, [xa, fy(vcy)]), (f0 + 10, [xa, fy(vcy)]), (f0 + 46, [(xa + xb) / 2.0 + 0.025, fy(vcy)])])
    c = layer(c, "A1", f0, f1, SS, SS * 1.04, mask=wm)
    c = wipe_bar(c, 0.26, 0.74, 0.40, L['tp'] * 1.5, f0 + 52, f0 + 60, YEL)
    c = poptext(c, "CAME TRUE", 0.50, 0.40, f0 + 47, f1, L['tp'] * 1.3, "Marker Felt", "Wide", NAVY)
    return c
# ---------------- B. the road out (f630-714)
def build_B(c, f0, f1):
    scene('B1')
    c = layer(c, "B1", f0, f1, SS, SS * 1.03)
    path = bez(PT(0.15, 0.40), PT(0.40, 0.40), PT(0.60, 0.58), PT(0.85, 0.70), 14)
    c = dots(c, path, f0, f0 + 55, YEL)
    # walker follows the path
    ld = loader("B2"); m = merge(c, ld)
    m.SetInput("Size", 0.30 * ART[3] / 558.0, 0)
    lift = 0.5 * 0.30 * ART[3] / H
    xy(m, "Center", [(f0 + k * 55 // 5, [path[min(13, k * 13 // 5)][0], path[min(13, k * 13 // 5)][1] + lift]) for k in range(6)])
    boil(m, f0, f1)
    c = m
    c = poptext(c, "THE PROGRAM", 0.22, 0.70, f0 + 2, f1, L['tp'] * CM, "Marker Felt", "Wide", NAVY, ghost=(f0 + 27, 0.6), box=(rw * 0.34, L['tp'] * 1.5, PAPER))
    c = poptext(c, "OUT FOR YEARS", 0.50, 0.85, f0 + 27, f1, L['tp'] * CM, "Marker Felt", "Wide", NAVY, ghost=(f0 + 55, 0.6), box=(rw * 0.36, L['tp'] * 1.5, PAPER))
    c = poptext(c, "SUPER SUCCESSFUL", 0.68, 1.00, f0 + 55, f1, L['tp'] * 1.1 * CM, "Marker Felt", "Wide", NAVY, box=(rw * 0.55, L['tp'] * 1.6, YEL))
    return c
# ---------------- C. the note to self (f795-873)
def build_C(c, f0, f1):
    scene('C1')
    c = layer(c, "C1", f0, f1, SS, SS * 1.02)
    t1 = text("I want to do that", *PT(0.50, 0.80), SZ(L['tp'] * 1.3 * CM), "Bradley Hand", "Bold", NAVY); c = merge(c, t1)
    t2 = text("SO BAD", *PT(0.50, 0.66), SZ(L['tp'] * 2.0 * CM), "Bradley Hand", "Bold", RED)
    kf(t2, "End", [(f0 - 1, 0.0), (f0, 0.0), (f0 + 20, 1.0)]); c = merge(c, t2)
    c = wipe_bar(c, 0.30, 0.70, 0.66 - 0.085, 10, f0 + 20, f0 + 25, RED)
    c = wipe_bar(c, 0.32, 0.72, 0.66 - 0.100, 10, f0 + 25, f0 + 30, RED)
    t3 = text("I want to come back in here.", *PT(0.50, 0.50), SZ(L['tp'] * 1.3 * CM), "Bradley Hand", "Bold", NAVY)
    kf(t3, "End", [(f0 + 33, 0.0), (f0 + 34, 0.0), (f0 + 56, 1.0)]); c = merge(c, t3)
    ar = bez(PT(0.66, 0.50), PT(0.78, 0.48), PT(0.81, 0.64), PT(0.76, 0.72), 10)
    c = dots(c, ar, f0 + 54, f0 + 70, NAVY, p=36)
    return c
# ---------------- D. same room, other side: 3-layer parallax (f990-1062)
def build_D(c, f0, f1):
    scene('D1')
    c = layer(c, "D1", f0, f1, SS, SS * 1.04, (0, 0), (-12, 0))
    pm_ = comp.AddTool("RectangleMask"); pm_.SetInput("MaskWidth", W, 0); pm_.SetInput("MaskHeight", H, 0); pm_.SetInput("UseFrameFormatSettings", 1, 0)
    pm_.SetInput("Center", [SCX / W, 1.0 - SCY / H], 0); pm_.SetInput("Width", 1536 * SS / W, 0); pm_.SetInput("Height", 1024 * SS / H, 0)
    c = layer(c, "D2", f0, f1, SS * 1.02, SS * 1.06, mask=pm_)
    c = layer(c, "D3", f0, f1, SS * 1.04, SS * 1.10, (0, 0), (30, 0), blur=3, mask=pm_)
    return c
# ---------------- E. what their eyes hold: kinetic typography (f1227-1317)
def build_E(c, f0, f1):
    scene('E1')
    c = layer(c, "E1", f0, f1, SS * 0.96, SS * 1.04)
    for fxr, fyup, lf in ((0.31, 0.56, 33), (0.69, 0.52, 53), (0.50, 0.80, 72)):
        ld = loader("E2"); m = merge(c, ld); ctr = PT(fxr, fyup)
        m.SetInput("Center", ctr, 0); m.SetInput("Pivot", ctr, 0) if False else None
        kf(m, "Size", [(f0 + lf - 3, 0.0), (f0 + lf - 2, 0.0), (f0 + lf + 3, 0.22 * ART[2] / 1020.0), (f0 + lf + 6, 0.20 * ART[2] / 1020.0)])
        kf(m, "Blend", [(f0 + lf - 3, 0), (f0 + lf - 2, 1), (f0 + lf + 14, 1), (f0 + lf + 15, 0)])
        c = m
    c = poptext(c, "WONDER", 0.31, 0.56, f0 + 33, f1, L['tp'], "Marker Felt", "Wide", (1, 1, 1), angle=-6, box=(rw * 0.30, L['tp'] * 1.5, NAVY))
    c = poptext(c, "HOPE", 0.69, 0.52, f0 + 53, f1, L['tp'], "Marker Felt", "Wide", NAVY, angle=5, box=(rw * 0.2, L['tp'] * 1.5, PAPER))
    c = poptext(c, "DREAMS", 0.50, 0.80, f0 + 72, f1, L['tp'] * 1.3, "Marker Felt", "Wide", NAVY, box=(rw * 0.38, L['tp'] * 1.9, YEL))
    return c
# ---------------- F. the dream multiplies: static Ken Burns (f1422-1482)
def build_F(c, f0, f1):
    scene('F1')
    return layer(c, "F1", f0, f1, SS, SS * 1.06, (0, 0), (0, -10))
for f0, f1, fn in ((316, 388, build_A), (643, 727, build_B), (808, 886, build_C), (1003, 1075, build_D), (1240, 1330, build_E), (1435, 1495, build_F)):
    if fn.__name__[-1] in AVAILABLE_CUTS:
        cur = cutaway(cur, f0, f1, fn)

# ---------------- name tab (box from measured text), handle, hook card
tw_, th_ = TAB['w'], TAB['h']; tx = rx; ty = vry + vrh - th_
bx, _ = rectbg(tx, ty, tw_, th_, BLUE)
tt = text(NAME, fx(tx + tw_ / 2.0), fy(ty + th_ / 2.0 + TAB.get('dy', 0)), TAB['size'], "Futurama", "Bold", (1, 1, 1))
cur = merge(cur, merge(bx, tt))
cur = merge(cur, text("@softwareinblue", 0.5, fy(L['handle_y']), L['handle_size'], "DIN Condensed", "Bold", (0, 0, 0)))
hx, hy, hw, hh = L['hook']
if HOOK_ON:
    card, _ = rectbg(hx, hy, hw, hh, (1, 1, 1), radius=0.18)
    if L['hook_one']:
        P_ = L['hook_size'] * 0.867 * W; w1_ = 0.3333 * len(HOOK[0]) * P_; w2_ = 0.3333 * len(HOOK[1]) * P_; tot = w1_ + 0.5 * P_ + w2_; x0_ = hx + hw / 2.0 - tot / 2.0
        h1 = text(HOOK[0], fx(x0_ + w1_ / 2.0), fy(hy + hh / 2.0), L['hook_size'], "Avenir Next Condensed", "Heavy", (0.04, 0.04, 0.04))
        h2 = text(HOOK[1], fx(x0_ + w1_ + 0.5 * P_ + w2_ / 2.0), fy(hy + hh / 2.0), L['hook_size'], "Avenir Next Condensed", "Heavy", (0.91, 0.16, 0.043))
    else:
        h1 = text(HOOK[0], fx(hx + hw / 2.0), fy(hy + hh * L.get('hook_fr', (0.28, 0.72))[0]), L['hook_size'], "Avenir Next Condensed", "Heavy", (0.04, 0.04, 0.04))
        h2 = text(HOOK[1], fx(hx + hw / 2.0), fy(hy + hh * L.get('hook_fr', (0.28, 0.72))[1]), L['hook_size'], "Avenir Next Condensed", "Heavy", (0.91, 0.16, 0.043))
    hm = comp.AddTool("Merge"); hm.ConnectInput("Background", cur); grp = merge(merge(card, h1), h2); hm.ConnectInput("Foreground", grp)
    hc = [fx(hx + hw / 2.0), fy(hy + hh / 2.0)]
    hm.SetInput("Pivot", hc, 0)
    kf(hm, "Blend", [(0, 1), (HOOK_FR[1] - 7, 1), (HOOK_FR[1] - 1, 0), (HOOK_FR[1], 0)])
    kf(hm, "Size", [(0, 1.0), (HOOK_FR[1] - 7, 1.0), (HOOK_FR[1] - 1, 0.9)])
    mo.ConnectInput("Input", hm)
else:
    mo.ConnectInput("Input", cur)
build_result = {"tools": len(comp.GetToolList())}
