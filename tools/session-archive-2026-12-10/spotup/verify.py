import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as up
from scripts.podcast_lib.spotify_profile_lock import profile_lock
ID="25LoMVTGSoy8eWxHSrtSo2"
with profile_lock(up.LOCK_PATH), up.open_profile(True) as page:
    page.goto(f"{up.SHOW_PREFIX}/episode/{ID}/details"); page.wait_for_timeout(9000)
    print("url", page.url)
    r = page.evaluate("""()=>{const q=s=>document.querySelector(s);const d=q('[name=description]');const imgs=[...document.querySelectorAll('img')].map(i=>i.currentSrc||i.src).filter(s=>s&&!s.startsWith('data:')).slice(0,3);
     return {title:q('#title-input')?.value, desc: d? d.innerText.slice(0,120):null, descHasLink: d? /televerde\\.com/.test(d.innerHTML):null, descLen:d?d.innerText.length:null,
      ep:q('#episode-number')?.value, season:q('#season-number')?.value, now:q('#publish-date-now')?.checked, sched:q('#publish-date-schedule')?.checked,
      explicit:q('input[name=podcastEpisodeIsExplicit]')?.checked, imgs, body:document.body.innerText.split('\\n').filter(l=>/Draft|Scheduled|Published|Processing|Preview/i.test(l)).slice(0,6)}}""")
    for k,v in r.items(): print(k, v)
    page.screenshot(path="/private/tmp/claude-501/s/030431507006/scratchpad/spotup/draft_final.png")
