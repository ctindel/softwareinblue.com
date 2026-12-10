import sys, subprocess, numpy as np
from crisperwhisper import CrisperWhisperModel
m = CrisperWhisperModel("large", backend="transformers", device="mps")
S = "/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/editor/source/streamyard/local/SIB_E46_sy_local_jenny_audio.wav"
def run(src, a, b):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(a), "-t", str(b - a), "-i", src, "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True).stdout
    return m.transcribe(np.frombuffer(raw, np.float32).copy(), sr=16000, language="en").text
F = "/Users/ctindel/Documents/Business/Software_in_Blue/Episode46/SIB_E46_Final.mp4"
print('T final c04 start', run(F, 773.07, 779))
print('T local off87.253', run(S, 860.32, 866.3))
print('T local off88.486', run(S, 861.56, 867.5))
print('T final c10 a', run(F, 1804.37, 1809.5)); print('T final c10 b', run(F, 1861, 1866.5))
