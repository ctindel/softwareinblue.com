import json, subprocess, os
V = '/private/tmp/claude-501/s/030431507006/scratchpad/viral/'
O = '/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/output/viral/'
E = '/Users/ctindel/Documents/Business/Software_in_Blue/IntroOutroTransitions/'
DL = os.path.expanduser('~/Downloads/')
def frames(p): return int(subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0","-count_packets","-show_entries","stream=nb_read_packets","-of","csv=p=0",p]).decode().strip().rstrip(','))
for clip, ver in (('13', {'V':'v10','H':'v11'}), ('1', {'V':'v3','H':'v3'})):
    for f in 'VH':
        raw = V + ('clipG/rend/raw13_%s.mov' if clip == '13' else 'c1/rend/raw1_%s.mov') % f
        env = dict(os.environ)
        if clip == '1':
            env.update(CAP_WORDS=V+'c1/fa_words_c1.json', CAP_AUDIO=V+f'c1/audio_{f}.wav', CAP_CUTW='[[733,867],[909,1050],[1464,1545],[1587,1695]]', CAP_OUTJSON=V+'c1/captions_{F}.json')
            if f == 'V': env['CAP_BOTOVR'] = '[[0,162,1290]]'
        out = O + f'SIB_E46_clip{clip}{f}.mp4'
        print(subprocess.check_output(['python3', V+'post4.py', f, raw, out, '0.75'], env=env).decode().strip())
        lp = V + (f'layout_{f}.json' if clip == '13' else f'layout_c1_{f}.json')
        l = json.load(open(lp)); n = frames(raw)
        l['duration_frames'] = n; l['end_card_start_frame'] = n; l.pop('end_card_boxes', None)
        l['end_card_png'] = E + ('SIB_EndCard_9x16_1080x1920.png' if f == 'V' else 'SIB_EndCard_16x9_1920x1080.png')
        json.dump(l, open(lp, 'w'), indent=1)
        r = subprocess.run(['python3', V+'qa_name_overlap.py', out, lp, '--raw', raw, '--csv', V+f'qa_name_overlap_clip{clip}_{f}_{ver[f]}.csv'], capture_output=True, text=True)
        print(r.stdout[-1400:], r.stderr[-600:])
        if r.returncode == 0:
            subprocess.run(['cp', '-n', out, DL + f'SIB_E46_clip{clip}{f}_{ver[f]}.mp4'])
