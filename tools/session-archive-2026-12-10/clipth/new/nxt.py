import json,os
d=json.load(open('upload_map.json'))
done={l.split()[0] for l in open('yt_upload.log') if ' OK' in l} if os.path.exists('yt_upload.log') else set()
p=[x for x in d if x['video_id'] and x['video_id'] not in done]
print(len(p),'pending')
for x in p[:2]: print(x['video_id'],f"{x['ep']}.{x['clip']}",x['orientation'][0].upper(),x['file'])
