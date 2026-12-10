import json, whisperx, sys
w=json.load(open('cut16_words.json'))
words=open('text_new.txt').read().split()
text=' '.join(words)
audio=whisperx.load_audio('cut16.wav')
model,meta=whisperx.load_align_model(language_code='en',device='cpu')
res=whisperx.align([{"text":text,"start":0.0,"end":len(audio)/16000}],model,meta,audio,'cpu',return_char_alignments=False)
out=[{"word":x['word'],"start":x.get('start'),"end":x.get('end'),"score":x.get('score')} for x in res['word_segments']]
json.dump(out,open('fa_words.json','w'),indent=0)
print(' '.join(f"{o['word']}@{o['start']}" for o in out))
