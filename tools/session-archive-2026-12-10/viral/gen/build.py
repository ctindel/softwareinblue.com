# generic clip comp. Globals needed: project, FMT, P (computed params dict from prep.py)
import json, math
V = "/private/tmp/claude-501/s/030431507006/scratchpad/viral/"
FPS = 30
C = P[FMT]
W, H = (1080, 1920) if FMT == 'V' else (1920, 1080)
BLUE = (0.3922, 0.5843, 0.9294); NAVY = (0.1176, 0.2275, 0.4314); YEL = (1.0, 0.8235, 0.2471); PAPER = (0.8627, 0.9098, 0.9843)
L = {'V': dict(rx=0, rw=1080, vry=270, vrh=1200, vscale=1.98, handle_y=135, handle_size=0.064, vsh=0, tp=64),
     'H': dict(rx=200, rw=1520, vry=120, vrh=855, vscale=0.7917, handle_y=60, handle_size=0.052, vsh=0, tp=64)}[FMT]
rx, rw, vry, vrh = L['rx'], L['rw'], L['vry'], L['vrh']; ry, rh = vry, vrh
vcx, vcy = rx + rw / 2.0, vry + vrh / 2.0
ART = (30, 330, 1020, 740) if FMT == 'V' else (230, 175, 1460, 545)
OLD = 0.84 if FMT == 'V' else 0.99
FACEX = P['facex']; ZOOM = [(f, (1.04 if FMT == 'V' else 1.06) if z else 1.0) for f, z in P['zoom']]
HOOK = P['hook']; HOOK_FR = (0, 228)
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
for a_, b_, sp_ in P['spk']:
    xf.SetInput("Center", spk_center(sp_), a_); xf.SetInput("Center", spk_center(sp_), b_ - 1)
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


# ---------------- cutaways: image in the upper art zone, words in their own row below it (never under the caption box)
def image_layer(cur, c, f0, f1, wipe):
    iw, ih = c['size']; x0, y0, x1, y1 = c['bbox']
    zx, zy, zw, zh = ART[0], ART[1], ART[2], ART[3] * (0.74 if c['seq'] else 1.0)
    s = min(zw / float(x1 - x0), zh / float(y1 - y0)) * 0.93
    comp.Lock(); ld = comp.AddTool("Loader"); comp.Unlock()
    ld.SetInput("Clip", c['path'], 0); ld.SetInput("GlobalOut", 5000, 0); ld.SetInput("GlobalIn", 0, 0)
    m = merge(cur, ld)
    m.SetInput("Center", [(zx + zw / 2.0 - ((x0 + x1) / 2.0 - iw / 2.0) * s) / W, 1.0 - (zy + zh / 2.0 - ((y0 + y1) / 2.0 - ih / 2.0) * s) / H], 0)
    kf(m, "Size", [(f0, s), (f1, s * 1.06)])
    if wipe:
        mk = comp.AddTool("RectangleMask"); mk.SetInput("MaskWidth", W, 0); mk.SetInput("MaskHeight", H, 0); mk.SetInput("UseFrameFormatSettings", 1, 0)
        yc = fy(zy + zh / 2.0); xa, xb = fx(zx), fx(zx + zw); fw = f0 + max(18, int((f1 - f0) * 0.45))
        mk.SetInput("Height", zh * 1.08 / H, 0); mk.SetInput("SoftEdge", 0.01, 0)
        kf(mk, "Width", [(f0, 0.002), (fw, (xb - xa) * 1.05)])
        xy(mk, "Center", [(f0, [xa, yc]), (fw, [(xa + xb) / 2.0, yc])])
        m.ConnectInput("EffectMask", mk)
    return m
def chip(cur, s, fpop, fend):
    p = L['tp'] * 1.15; cy = ART[1] + ART[3] * 0.875
    t = text(s, fx(W / 2.0), fy(cy), p / (0.867 * W), "Marker Felt", "Wide", NAVY)
    bw = len(s) * p * 0.56 + 60; bh = p * 1.45
    bx, _ = rectbg(W / 2.0 - bw / 2.0, cy - bh / 2.0, bw, bh, YEL)
    m = merge(cur, merge(bx, t)); m.SetInput("Pivot", [fx(W / 2.0), fy(cy)], 0)
    kf(m, "Size", [(fpop - 1, 0.0), (fpop, 0.0), (fpop + 4, 1.12), (fpop + 7, 1.0)])
    kf(m, "Blend", [(fpop - 1, 0), (fpop, 1), (fend - 1, 1), (fend, 0)])
    kf(m, "Angle", [(f, 1.0 * math.sin((f // 4) * 2.4)) for f in range(fpop, fend, 4)])
    return m
def make(c):
    def build(cur, f0, f1):
        cur = image_layer(cur, c, f0, f1, c['kind'] == 'reveal')
        seq = c['seq']
        if seq:
            start = f0 + (8 if c['kind'] != 'reveal' else max(14, int((f1 - f0) * 0.35)))
            step = 8
            for i, s in enumerate(seq):
                a_ = start + i * step; b_ = a_ + step if i < len(seq) - 1 else f1 + 1
                cur = chip(cur, s, a_, b_)
        return cur
    return build
for c in P['cuts']:
    cur = cutaway(cur, c['f0'], c['f1'], make(c))
# ---------------- name tab per speaker, handle, hook card
BLUE_ = BLUE
for f0_, f1_, sp in P['spk']:
    t_ = C['tabs'][sp]; tw_, th_ = t_['w'], t_['h']; tx = rx; ty = vry + vrh - th_
    bx, _ = rectbg(tx, ty, tw_, th_, BLUE)
    tt = text(t_['name'], fx(tx + tw_ / 2.0), fy(ty + th_ / 2.0 + t_['dy']), t_['size'], "Futurama", "Bold", (1, 1, 1))
    mt = merge(cur, merge(bx, tt))
    if len(P['spk']) > 1:
        kf(mt, "Blend", ([(0, 1)] if f0_ == 0 else [(0, 0), (f0_ - 1, 0), (f0_, 1)]) + ([(f1_ - 1, 1), (f1_, 0)] if f1_ < P['frames'] else []))
    cur = mt
cur = merge(cur, text("@softwareinblue", 0.5, fy(L['handle_y']), L['handle_size'], "DIN Condensed", "Bold", (0, 0, 0)))
h = C['hook']; hx, hy, hw, hh = h['box']; HOOK = h.get('text', HOOK)
card, _ = rectbg(hx, hy, hw, hh, (1, 1, 1), radius=0.18)
h1 = text(HOOK[0], fx(hx + hw / 2.0), fy(hy + hh * h['fr'][0]), h['size'], "Avenir Next Condensed", "Heavy", (0.04, 0.04, 0.04))
h2 = text(HOOK[1], fx(hx + hw / 2.0), fy(hy + hh * h['fr'][1]), h['size'], "Avenir Next Condensed", "Heavy", (0.91, 0.16, 0.043))
hm = comp.AddTool("Merge"); hm.ConnectInput("Background", cur); hm.ConnectInput("Foreground", merge(merge(card, h1), h2))
hm.SetInput("Pivot", [fx(hx + hw / 2.0), fy(hy + hh / 2.0)], 0)
kf(hm, "Blend", [(0, 1), (HOOK_FR[1] - 7, 1), (HOOK_FR[1] - 1, 0), (HOOK_FR[1], 0)])
kf(hm, "Size", [(0, 1.0), (HOOK_FR[1] - 7, 1.0), (HOOK_FR[1] - 1, 0.9)])
mo.ConnectInput("Input", hm)
build_result = {"tools": len(comp.GetToolList())}
