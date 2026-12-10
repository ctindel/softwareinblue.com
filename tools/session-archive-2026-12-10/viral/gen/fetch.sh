cd /private/tmp/claude-501/s/030431507006/scratchpad/viral/gen
for f in ~/Downloads/g[01][0-9]_*.png; do [ -e "$f" ] || continue; b=$(basename "$f" .png); n=${b:1:2}; k=${b:4}; mv "$f" c$n/img/$k.png; done
for n in 02 03 04 05 06 07 08 09 10 11 12; do echo -n "c$n:$(ls c$n/img | wc -l | tr -d ' ')/$(python3 -c "import json;print(len(json.load(open('c$n/cfg.json'))['cutaways']))") "; done; echo
