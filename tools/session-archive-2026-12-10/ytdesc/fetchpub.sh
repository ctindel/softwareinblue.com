#!/bin/bash
# usage: fetchpub.sh <outdir> ; reads ids.txt
out=$1; mkdir -p "$out"
while read ep id; do
  python3 -m yt_dlp -j --skip-download "https://www.youtube.com/watch?v=$id" 2>"$out/$ep.err" | python3 -c 'import json,sys;d=json.load(sys.stdin);sys.stdout.write(d["description"])' > "$out/$ep.txt" &
  while [ $(jobs -r | wc -l) -ge 6 ]; do sleep 0.5; done
done < ids.txt
wait
