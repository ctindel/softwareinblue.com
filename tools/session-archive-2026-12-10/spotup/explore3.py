from pathlib import Path
from cloakbrowser import launch_persistent_context
OUT=Path(__file__).parent
PROFILE=Path.home()/".cloak-profiles"/"spotify-creators"
SHOW="25r9ckggqIv6rGU8ca0WP2"
ctx=launch_persistent_context(str(PROFILE),headless=True,humanize=True)
try:
    page=ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(f"https://creators.spotify.com/pod/show/{SHOW}/episode/1gT8U3JHXYqVVh1Xaj0wpp/details")
    page.wait_for_timeout(9000)
    (OUT/"details.html").write_text(page.content())
    page.screenshot(path=str(OUT/"details.png"),full_page=True)
    print(page.inner_text("body")[:2500])
    els=page.evaluate("""()=>Array.from(document.querySelectorAll('input,textarea,select,button,[role=radio],[role=switch],[contenteditable]')).filter(e=>!/^ot-|handler/.test(e.id)).map(e=>({t:e.tagName,type:e.type||'',id:e.id,name:e.getAttribute('name'),aria:e.getAttribute('aria-label'),txt:(e.innerText||'').trim().slice(0,40),val:(e.type=='text'||e.type=='number')?e.value.slice(0,30):'',chk:e.checked,dis:e.disabled,enc:e.getAttribute('data-encore-id')}))""")
    for e in els: print(e)
finally:
    ctx.close()
