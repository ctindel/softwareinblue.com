from pathlib import Path
from cloakbrowser import launch_persistent_context
OUT=Path(__file__).parent
PROFILE=Path.home()/".cloak-profiles"/"spotify-creators"
SHOW="25r9ckggqIv6rGU8ca0WP2"
ctx=launch_persistent_context(str(PROFILE),headless=True,humanize=True)
try:
    page=ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(f"https://creators.spotify.com/pod/show/{SHOW}/episodes")
    page.wait_for_timeout(6000)
    page.get_by_role("link",name="New episode").first.click()
    page.wait_for_timeout(8000)
    print("url:",page.url)
    (OUT/"wizard.html").write_text(page.content())
    page.screenshot(path=str(OUT/"wizard.png"),full_page=True)
    print(page.inner_text("body")[:1500])
    els=page.evaluate("""()=>Array.from(document.querySelectorAll('input,textarea,select,button,a,[role=button],[contenteditable]')).map(e=>({t:e.tagName,type:e.type||'',id:e.id,name:e.getAttribute('name'),aria:e.getAttribute('aria-label'),txt:(e.innerText||'').trim().slice(0,40),accept:e.getAttribute('accept'),href:e.getAttribute('href')}))""")
    for e in els: print(e)
finally:
    ctx.close()
