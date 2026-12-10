import sys
from PIL import Image
base = "/Users/ctindel/Documents/Business/Software_in_Blue/IntroOutroTransitions/Service_Logos/"
files = ["Official/yt_logo_rgb_dark.png", "Official/Spotify_Logo_RGB_Black.png"]
canvas = Image.new("RGB", (1000, 500), (255, 255, 255))
y = 20
for rel in files:
    im = Image.open(base + rel).convert("RGBA")
    im.thumbnail((900, 200), Image.LANCZOS)
    canvas.paste(im, (40, y), im)
    y += 240
canvas.save(sys.argv[1])
