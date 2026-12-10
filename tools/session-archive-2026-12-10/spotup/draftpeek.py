import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as up
from scripts.podcast_lib.spotify_profile_lock import profile_lock
with profile_lock(up.LOCK_PATH), up.open_profile(True) as page:
    page.goto(up.LIST_URL + "/../episode/25LoMVTGSoy8eWxHSrtSo2/wizard".replace("/../","/").replace("/episodes/episode","/episode") if False else f"{up.SHOW_PREFIX}/episode/25LoMVTGSoy8eWxHSrtSo2/wizard")
    page.wait_for_timeout(9000)
    print("url", page.url)
    t = page.inner_text("body")
    print([l.strip() for l in t.splitlines() if l.strip()][:14])
    print(page.evaluate("""()=>({files:[...document.querySelectorAll('input[type=file]')].map(e=>({id:e.id,acc:e.getAttribute('accept'),name:e.name})),
      title:document.querySelector('#title-input')?.value, next:[...document.querySelectorAll('button')].filter(b=>/^(Next|Save|Schedule|Publish)/i.test(b.innerText.trim())).map(b=>[b.innerText.trim(),b.disabled]),
      sched:!!document.querySelector('#publish-date-schedule')})"""))
