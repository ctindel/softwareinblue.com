import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com-wt-spotup")
from scripts.podcast_lib import spotify_cloak_upload as U
from scripts.podcast_lib.spotify_profile_lock import profile_lock
S,url,img=sys.argv[1:4]
CTX="""e=>{let p=e;while(p.parentElement){p=p.parentElement;const t=p.innerText||'';if(t.trim())return t.slice(0,200)}return ''}"""
def shot(page,n): page.screenshot(path=f"{S}/spthumb/{n}.png", full_page=True)
with profile_lock(U.LOCK_PATH), U.open_profile(True) as page:
    page.set_viewport_size({"width":1400,"height":1500})
    page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(12000)
    inputs=page.locator("input[type=file][accept^='image']:not(#show-art-upload)")
    assert inputs.count()==1, f"expected one thumbnail input, got {inputs.count()}"
    ctx=inputs.evaluate(CTX); print("INPUT CONTEXT:",ctx.replace("\n"," | "))
    assert "humbnail" in ctx and "Episode art" not in ctx, "input is not clearly the thumbnail one"
    inputs.set_input_files(img); page.wait_for_timeout(8000); shot(page,"after_upload")
    print("DIALOGS:",[d[:300].replace("\n"," | ") for d in page.locator("[role=dialog]:visible").all_inner_texts()])
    print("BUTTONS:",[b.strip() for b in page.locator("button:visible").all_inner_texts() if b.strip()])
