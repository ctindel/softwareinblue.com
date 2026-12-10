import sys, glob
from PIL import Image
for n in sys.argv[1:]:
    fs = sorted(glob.glob(f'c{n}/img/*.png')); S = Image.new('RGB', (384 * len(fs), 256), (220, 232, 251))
    for i, f in enumerate(fs):
        im = Image.open(f).convert('RGBA'); bg = Image.new('RGBA', im.size, (220, 232, 251, 255)); bg.alpha_composite(im); S.paste(bg.convert('RGB').resize((384, 256)), (384 * i, 0))
    S.save(f'c{n}/images.png')
