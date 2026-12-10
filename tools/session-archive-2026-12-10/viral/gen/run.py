# usage: run.py <n> <stage>   stage=post : captions/end card/layout/QA/copy for clip n (after Resolve render)
import json, subprocess, os, sys
V = '/private/tmp/claude-501/s/030431507006/scratchpad/viral/'; G = V + 'gen/'
O = '/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/output/viral/'
E = '/Users/ctindel/Documents/Business/Software_in_Blue/IntroOutroTransitions/'
n = int(sys.argv[1]); d = G + f'c{n:02d}/'; ver = sys.argv[2] if len(sys.argv) > 2 else 'v1'
P = json.load(open(d + 'params.json'))
for f in 'VH':
    raw = d + f'raw_{f}.mov'; out = O + f'SIB_E46_clip{n}{f}.mp4'
    cutw = [[c['f0'], c['f1']] for c in P['cuts']]
    ovr = [[a, b, 1290] for a, b, s in P['spk'] if s in ('steve', 'chad')] if f == 'V' else []
    env = dict(os.environ, CAP_WORDS=d + 'words.json', CAP_AUDIO=d + 'cut.wav', CAP_CUTW=json.dumps(cutw), CAP_BOTOVR=json.dumps(ovr), CAP_OUTJSON=d + 'captions_{F}.json')
    print(subprocess.check_output(['python3', V + 'post4.py', f, raw, out, '0.75'], env=env).decode().strip())
    C = P[f]; W, H = (1080, 1920) if f == 'V' else (1920, 1080); ty1 = 270 + 1200 if f == 'V' else 975; tx0 = 0 if f == 'V' else 200
    tabs = [dict(name=C['tabs'][s]['name'], frames=[a, b], bbox=[tx0, ty1 - C['tabs'][s]['h'], tx0 + C['tabs'][s]['w'], ty1]) for a, b, s in P['spk']]
    tabs[-1]['frames'][1] = 10 ** 6
    hx, hy, hw, hh = C['hook']['box']
    cap = dict(font="/System/Library/Fonts/Supplemental/Arial Black.ttf", pad_x=16, pad_y=10, words_json=d + 'words.json', cx=540 if f == 'V' else 960,
               bottom_talk=1070 if f == 'V' else 827, bottom_cut=1230 if f == 'V' else 827, maxw=664 if f == 'V' else 640, fs=64 if f == 'V' else 50, bottom_override=ovr)
    l = dict(fmt=f, W=W, H=H, fps=30, margin=24, duration_frames=P['frames'], end_card_start_frame=P['frames'], tab=tabs[-1]['bbox'], tabs=tabs, tab_fill=[100, 149, 237],
             caption=cap, hook=dict(bbox=[hx, hy, hx + hw, hy + hh], frames=[0, 228]), cutaway_windows=cutw,
             art_zone=[30, 330, 1050, 1070] if f == 'V' else [230, 175, 1690, 720], video_center_x=540 if f == 'V' else 960,
             end_card_png=E + ('SIB_EndCard_9x16_1080x1920.png' if f == 'V' else 'SIB_EndCard_16x9_1920x1080.png'))
    if f == 'V': l['caption_max_right'] = 888
    json.dump(l, open(d + f'layout_{f}.json', 'w'), indent=1)
    r = subprocess.run(['python3', V + 'qa_name_overlap.py', out, d + f'layout_{f}.json', '--raw', raw, '--csv', O + f'qa_name_overlap_clip{n}_{f}_{ver}.csv'], capture_output=True, text=True)
    print('\n'.join(x for x in r.stdout.split('\n') if 'FAIL' in x or 'fail   ' in x and not x.strip().endswith(' 0') or 'ALL' in x or x.startswith('  t=')), r.stderr[-800:])
    if r.returncode == 0:
        subprocess.run(['cp', out, f'/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/SIB_E46_clip{n}{f}.mp4'])   # final location, QA-passed renders only
