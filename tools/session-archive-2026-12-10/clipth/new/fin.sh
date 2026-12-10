# usage: fin.sh <id>  -> verifies, logs, prefetches next pre image, prints next
cd /private/tmp/claude-501/s/030431507006/scratchpad/clipth/new
python3 - "$1" <<'P'
import sys,json,subprocess,time
vid=sys.argv[1]
d={x['video_id']:x for x in json.load(open('upload_map.json'))}
x=d[vid]
time.sleep(3)
out=subprocess.run(['python3','verify.py',vid,x['file']],capture_output=True,text=True).stdout.strip().splitlines()
ok=out and out[-1].endswith('PASS')
od=[l for l in out if l.startswith('old_diff')]
line=f"{vid} {x['ep']}.{x['clip']} {x['orientation'][0].upper()} {'OK' if ok else 'FAIL'} {' '.join(out[-1:])} {od[0] if od else ''}"
open('yt_upload.log','a').write(line+'\n'); print(line)
P
python3 nxt.py | head -3 > /tmp/nxt.txt; cat /tmp/nxt.txt
id=$(sed -n 2p /tmp/nxt.txt | cut -d' ' -f1); sh pre.sh $id
