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
    # local form toggle only; never Save
    page.evaluate("document.querySelector('#publish-date-schedule').parentElement.click()")
    page.wait_for_timeout(2500)
    (OUT/"details_schedule.html").write_text(page.content())
    page.screenshot(path=str(OUT/"details_schedule.png"),full_page=True)
    sec=page.evaluate("""()=>{const r=document.querySelector('#publish-date-schedule');let p=r;for(let i=0;i<8;i++)p=p.parentElement;return p.outerHTML}""")
    (OUT/"schedule_section.html").write_text(sec)
    print(len(sec))
    els=page.evaluate("""()=>Array.from(document.querySelectorAll('input,select,[role=combobox],[role=spinbutton]')).filter(e=>/date|time|hour|min|am|pm|zone/i.test((e.id||'')+(e.name||'')+(e.getAttribute('aria-label')||'')+(e.getAttribute('placeholder')||''))).map(e=>({t:e.tagName,type:e.type,id:e.id,name:e.name,aria:e.getAttribute('aria-label'),ph:e.getAttribute('placeholder'),val:e.value,ro:e.readOnly}))""")
    for e in els: print(e)
    print(page.evaluate("()=>document.querySelector('textarea[name=description]')?'textarea':'no textarea'"))
finally:
    ctx.close()
