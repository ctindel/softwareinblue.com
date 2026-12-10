# usage: audio.py <clipdir>  -> cut.wav (processed, -14 LUFS), cut_raw16.wav (mono 16k for ASR/FA), words.json (forced alignment)
import json, sys, subprocess, os
d = sys.argv[1]; edl = json.load(open(d + '/edl.json')); cfg = json.load(open(d + '/cfg.json'))
S = "/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/source/streamyard/local/"
spk = sorted(set(e[0] for e in edl)); x = 0.02
def graph(post):
    f = []
    for i, (s, a, b, _) in enumerate(edl):
        f.append(f"[{spk.index(s)}:a]atrim={a / 30 - (x if i else 0):.4f}:{b / 30:.4f},asetpts=PTS-STARTPTS[s{i}]")
    c = "[s0]"
    for i in range(1, len(edl)):
        f.append(f"{c}[s{i}]acrossfade=d={x}:c1=tri:c2=tri[x{i}]"); c = f"[x{i}]"
    f.append(c + post + "[o]"); return ';'.join(f)
inp = []
for s in spk: inp += ["-i", S + f"SIB_E46_sy_local_{s}_audio.wav"]
for out, post, extra in ((d + '/cut_raw16.wav', "pan=mono|c0=0.5*c0+0.5*c1", ["-ac", "1", "-ar", "16000"]),
                         (d + '/cut.wav', "pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1,highpass=f=70,acompressor=threshold=-26dB:ratio=3:attack=10:release=150:makeup=4,loudnorm=I=-14:TP=-1.5:LRA=7", ["-ar", "48000"])):
    subprocess.run(["ffmpeg", "-v", "error", "-y"] + inp + ["-filter_complex", graph(post), "-map", "[o]"] + extra + [out], check=True)
import whisperx
text = ' '.join(s[3] for s in cfg['segs'])
au = whisperx.load_audio(d + '/cut_raw16.wav')
m, meta = whisperx.load_align_model(language_code='en', device='cpu')
r = whisperx.align([{"text": text, "start": 0, "end": len(au) / 16000}], m, meta, au, 'cpu')
w = [{"word": k['word'], "start": k.get('start'), "end": k.get('end')} for k in r['word_segments']]
for i, k in enumerate(w):   # words the aligner cannot time (digits) are interpolated between neighbours
    if k['start'] is None:
        k['start'] = (w[i - 1]['end'] if i else 0.0); k['end'] = k['start'] + 0.3
nfr = sum(e[2] - e[1] for e in edl)
for k in w: k['start'], k['end'] = float(k['start']), float(min(k['end'], nfr / 30))
for k in w:
    core = ''.join(ch for ch in k['word'].lower() if ch.isalpha())
    if core in cfg.get('bleep', []):   # mute the word, 1 kHz tone, masked caption
        t0, t1 = k['start'] - 0.01, k['end'] + 0.03
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", d + '/cut.wav', "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000", "-filter_complex",
            f"[0:a]volume=0:enable='between(t,{t0:.3f},{t1:.3f})'[a];[1:a]atrim=0:{t1 - t0:.3f},volume=0.5,adelay={int(t0 * 1000)}|{int(t0 * 1000)},aformat=channel_layouts=stereo[b];[a][b]amix=inputs=2:duration=first:normalize=0[o]",
            "-map", "[o]", d + '/cut_b.wav'], check=True)
        os.replace(d + '/cut_b.wav', d + '/cut.wav')
        k['word'] = k['word'].replace(core, core[0] + '***') if core in k['word'] else core[0] + '***'
        print('bleeped', core, round(t0, 2), round(t1, 2))
json.dump(w, open(d + '/words.json', 'w'))
low = [(k['word'], round(k['start'], 2), round(k['end'] - k['start'], 2)) for k in w if k['end'] - k['start'] > 1.2]
print('words', len(w), 'frames', nfr, 'last end %.2f' % w[-1]['end'], 'suspicious long words', low)
