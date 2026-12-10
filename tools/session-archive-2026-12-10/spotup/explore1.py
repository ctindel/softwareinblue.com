import sys
from pathlib import Path
from cloakbrowser import launch_persistent_context
OUT=Path(__file__).parent
PROFILE=Path.home()/".cloak-profiles"/"spotify-creators"
SHOW="25r9ckggqIv6rGU8ca0WP2"
ctx=launch_persistent_context(str(PROFILE),headless=True,humanize=True)
try:
    page=ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(f"https://creators.spotify.com/pod/show/{SHOW}/episodes")
    page.wait_for_timeout(8000)
    print("url:",page.url)
    print("title:",page.title())
    (OUT/"episodes.html").write_text(page.content())
    page.screenshot(path=str(OUT/"episodes.png"))
    print(page.inner_text("body")[:800])
    links=page.evaluate("""()=>Array.from(document.querySelectorAll('a,button')).map(e=>[e.tagName,(e.innerText||'').trim().slice(0,40),e.getAttribute('href')]).filter(x=>/new|create|episode/i.test(x[1]+x[2]))""")
    for l in links[:30]: print(l)
finally:
    ctx.close()
