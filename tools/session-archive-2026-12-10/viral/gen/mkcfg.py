# parse briefs/clipNN.md keep-segments (+ optional filler cuts) into gen/cNN/cfg.json; hooks, cutaways, image concepts given here
import re, json, os
B = '../briefs/'
def sec(t):
    p = [float(x) for x in t.split(':')]; return sum(v * 60 ** i for i, v in enumerate(reversed(p)))
def segs(n):
    s = open(B + f'clip{n:02d}.md').read(); out = []
    blocks = re.split(r'^### ', s, flags=re.M)[1:]
    for b in blocks:
        head = b.split('\n')[0]
        m = re.search(r'(\d\d:\d\d(?::\d\d)?\.\d+) - (\d\d:\d\d(?::\d\d)?\.\d+)', head)
        if not m: continue
        a, z = sec(m.group(1)), sec(m.group(2))
        spk = 'chad' if 'Chad' in head.split('|')[0] and 'or Steve' not in head else 'steve' if 'Steve' in head.split('|')[0] and 'or Steve' not in head else 'jenny'
        if 'Chad or Steve' in head: spk = 'auto'
        if n < 8:
            spk = 'chad' if 'Chad (host)' in head else 'steve' if 'Steve (host)' in head else 'jenny'
        w = re.search(r'^- (?:Words|Text): "?(.*?)"?\s*$', b, flags=re.M).group(1).strip()
        cuts = re.search(r'Optional filler cuts[^:]*: (.*)$', b, flags=re.M)
        holes = [(sec(x), sec(y)) for x, y in re.findall(r'(\d\d:\d\d\.\d+)-(\d\d:\d\d\.\d+)', cuts.group(1))] if cuts else []
        cur = a; first = True
        for x, y in holes:
            out.append([spk, round(cur, 3), round(x, 3), w if first else '']); first = False; cur = y
        out.append([spk, round(cur, 3), round(z, 3), w if first else ''])
    return out
A, R, C = 'art', 'reveal', 'count'
def cut(at, dur, kind, img, *seq): return dict(at=at, dur=dur, kind=kind, img=img, seq=list(seq))
W = "a woman with her hair in a bun, navy blazer and yellow scarf"
CL = {
3: (["TELEVERDE GRADUATES RECIDIVISM RATE IS 6%", "COMPARED TO 40-45% NATIONWIDE"], [
  cut("highest paying job", 2.8, A, 'envelope', 'HIGHEST PAYING JOB'), cut("put money away", 3.5, R, 'jar', 'FOR RELEASE'),
  cut("two hundred fifty", 2.4, C, 'check', '$50', '$100', '$250'), cut("Televerde graduates have", 3.2, R, 'bars', 'UNDER 6%')],
  {'envelope': "A pay envelope with a yellow ribbon and a few yellow coins beside it", 'jar': "Coins dropping one by one into a glass jar that has a small padlock on it", 'check': "A blank paper bank check and a blank ID card with a simple face silhouette lying side by side on a small table", 'bars': "A simple bar chart with one very tall blue bar and one very short yellow bar, no axis labels"}),
4: (["YOU WERE WEARING", "ORANGE"], [
  cut("share their career", 2.0, A, 'classroom', ''), cut("sat here you", 2.0, R, 'shirt', 'ORANGE'), cut("executive leadership team", 2.4, R, 'stones', 'EXECUTIVE TEAM'), cut("daydreams that you're", 3.8, R, 'clouds', 'DAYDREAMS')],
  {'classroom': "A woman standing at the front of a small classroom with a few seated people, a dotted path rising behind her", 'shirt': "An empty chair with a bright orange sweatshirt draped over it (use orange for the sweatshirt only)", 'stones': "A path of stepping stones leading from a small classroom chair up to a boardroom table with chairs", 'clouds': "A seated woman looking up at several thought clouds containing a house, rings, a car and a heart"}),
5: (["SHE SMASHES HER QUOTA", "EVERY TIME"], [
  cut("who's now the head", 2.0, A, 'twodesks', ''), cut("did this to", 2.0, A, 'headset', ''), cut("seems effortless for", 1.8, R, 'plane', 'EFFORTLESS'), cut("sales conversations and", 2.5, R, 'boat', ''), cut("solve problems", 1.8, R, 'puzzle', 'SOLVE PROBLEMS')],
  {'twodesks': "Two women with headsets sitting side by side at small desks with a small globe between them", 'headset': "A friendly woman handing a headset to " + W, 'plane': "A paper plane flying a smooth looping dotted line across the sky", 'boat': "A woman steering a small boat along a winding river path with blank speech bubbles above it", 'puzzle': "Two hands clicking together large puzzle pieces, one blue and one yellow"}),
6: (["HER PROGRAM MANAGER", "IS INCARCERATED."], [
  cut("dinner we were", 2.0, R, 'table', ''), cut("no clue that", 2.2, A, 'emptychair', '?'), cut("She's incarcerated", 1.4, R, 'plate', '?!'), cut("mic drop moment", 2.6, R, 'mic', 'MIC DROP')],
  {'table': "A set dinner table seen from slightly above with three chairs, two with friendly seated people and one empty chair", 'emptychair': "One empty dining chair with a yellow outline at a set dinner table", 'plate': "A dinner plate with a fork and knife, a few small surprise lines around it", 'mic': "A handheld microphone falling and bouncing off the floor with small motion lines"}),
7: (["SALES TRAINING", "BEHIND BARS"], [
  cut("massive restrictions", 3.1, A, 'laptop', 'RESTRICTED'), cut("internet is blacklisted", 1.8, R, 'globex', 'BLOCKED'), cut("whitelist their entire", 3.1, R, 'checks', 'APPROVED'), cut("books about business", 3.3, R, 'books', 'BOOKS')],
  {'laptop': "A laptop wrapped in a loose chain with a padlock", 'globex': "A simple globe of the Earth with a big red X drawn across it (use red for the X only)", 'checks': "Several blank web page cards in a queue, each with a big yellow check mark, and a small gate opening", 'books': "A tall stack of books next to " + W + " reading one"}),
8: (["PRISON IS A", "FOR-PROFIT BUSINESS"], [
  cut("their recidivism rate", 2.3, R, 'door', ''), cut("continue to make", 2.3, R, 'coinjar', 'FOR PROFIT'), cut("data showing that", 2.0, R, 'magnify', 'DATA'), cut("less than six", 2.0, C, 'grid', '50%', '25%', '10%', 'UNDER 6%')],
  {'door': "A revolving door in a plain wall with the same simple figure walking out and coming straight back in, a curved arrow looping", 'coinjar': "Coins dropping into a jar shaped like a small building with barred windows", 'magnify': "A big magnifying glass over a paper chart with a rising line", 'grid': "A grid of many tiny simple blue people with just a few of them yellow"}),
9: (["WHY NOT A PROGRAM", "FOR MEN?"], [
  cut("Men's prisons are", 2.6, R, 'buildings', ''), cut("locked down for", 2.1, R, 'padlock', 'LOCKDOWN'), cut("tremendous amount of", 4.8, R, 'tools', 'TRADES'), cut("don't really have", 1.6, A, 'toolbox', ''), cut("continuing to grow", 2.4, A, 'tree', '')],
  {'buildings': "Two simple buildings side by side with a tangle of scribbled lines above the left one", 'padlock': "A big padlock snapping shut on a door with a desk telephone beside it", 'tools': "A fan of trade tools: a hammer, an electric plug, a wrench and a hard hat", 'toolbox': "A nearly empty open toolbox with one small item and " + W + " looking into it", 'tree': "A small sprout growing into a young tree with tiny desks sitting on its branches"}),
10: (["HUMAN SDR QUALITY", "WITH AI PRICES"], [
  cut("sold to by", 2.8, R, 'robotflyer', 'NO BOTS'), cut("complex B to", 3.0, R, 'knot', 'COMPLEX'), cut("all day long", 3.0, R, 'phone', 'REJECTION'), cut("let a bot", 1.6, A, 'robotchair', ''), cut("qualified meetings that", 2.6, R, 'stars', 'MEETINGS'), cut("leads at AI", 2.5, R, 'seesaw', 'AI PRICES')],
  {'robotflyer': "A friendly robot holding out a blank flyer and a human hand raised to stop it", 'knot': "Two office people connected by a big knotted ball of lines, a small robot tugging at the knot", 'phone': "A desk telephone with a long queue of speech bubbles, each crossed with an X", 'robotchair': "A small friendly robot sitting in an office chair wearing a headset at an empty desk", 'stars': "A wall calendar with yellow stars falling off it one by one", 'seesaw': "A seesaw with a tiny price tag on one end and a huge gold star on the other"}),
11: (["STEVE STUMPS", "AN AI SDR"], [
  cut("six months after", 1.8, A, 'cal6', ''), cut("sell me this", 1.8, R, 'poster', 'AI SDR'), cut("why am I", 3.8, R, 'point', 'WHY NOT?'), cut("trying to sell me the automation", 3.3, R, 'crank', ''), cut("came from his bot", 1.9, R, 'botsend', 'BOT?')],
  {'cal6': "A desk calendar with several pages flipping and a speech bubble with a small spark", 'poster': "A salesman unrolling a poster that shows a smiling robot", 'point': "A salesman pointing at a small robot beside an empty office chair, a big curved arrow from the chair back to the salesman", 'crank': "A salesman turning a hand crank on a big clunky machine", 'botsend': "A small robot secretly pressing a button while an envelope flies away"}),
12: (["TOP SELLER. MISSED HER AWARD.", "IN PRISON."], [
  cut("killing it I mean", 3.5, R, 'chart', 'KILLING IT'), cut("plaque and an award", 2.2, R, 'plaque', 'AWARD'), cut("she can't go", 1.8, A, 'chairaward', ''), cut("was like wait", 1.8, R, 'surprised', 'WAIT, WHAT?'), cut("chip on our", 1.9, R, 'wings', '')],
  {'chart': "A hand-drawn sales chart line shooting upward past the frame next to " + W + " wearing a headset", 'plaque': "A blank award plaque popping out with a burst of sparkles", 'chairaward': "A gold trophy standing on an empty chair at a banquet table", 'surprised': "A surprised man in a suit with question marks around his head", 'wings': W + " with a small pair of wings growing from the shoulders"}),
}
for n, (hook, cuts, imgs) in CL.items():
    d = f'c{n:02d}'; os.makedirs(d + '/img', exist_ok=True)
    for c in cuts: c['seq'] = [x for x in c['seq'] if x]
    json.dump({'n': n, 'hook': hook, 'segs': segs(n), 'cutaways': cuts, 'images': imgs}, open(d + '/cfg.json', 'w'), indent=1)
    sg = segs(n); print(n, len(sg), 'segs %.1f s' % sum(x[2] - x[1] for x in sg), [x[0][0] for x in sg])
c2 = json.load(open('c02/cfg.json'))
