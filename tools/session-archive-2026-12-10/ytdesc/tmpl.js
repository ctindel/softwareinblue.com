(async()=>{const P=__P__;
const OLD="a podcast by and for people engaged in technology sales.",NEW="a podcast hosted by Chad Tindel and Steve Mayzak for people engaged in technology sales.";
const sha=async s=>{const b=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(s));return [...new Uint8Array(b)].map(x=>x.toString(16).padStart(2,'0')).join('')};
const sl=ms=>new Promise(r=>setTimeout(r,ms));
const boxes=()=>[...document.querySelectorAll('#textbox[contenteditable]')];
const box=()=>boxes().find(b=>(b.getAttribute('aria-label')||'').startsWith('Tell viewers'));
const title=()=>boxes().find(b=>(b.getAttribute('aria-label')||'').startsWith('Add a title'));
const sv=()=>document.querySelector('#save');const sd=()=>{const s=sv();return !!s&&(s.hasAttribute('disabled')||s.getAttribute('aria-disabled')==='true')};
const r={ep:P.ep};
for(let i=0;i<40&&!(box()&&location.href.includes(P.id));i++)await sl(500);
await sl(1500);
const b=box(); if(!b||!location.href.includes(P.id)) return JSON.stringify({...r,res:'FAIL',why:'no description box / wrong page '+location.href});
const before=b.innerText; const tb=title().innerText;
if(await sha(before)!==P.bs) return JSON.stringify({...r,res:'FAIL',why:'studio text hash != public before text',len:before.length,count:before.split(OLD).length-1});
if(!sd()) return JSON.stringify({...r,res:'FAIL',why:'save enabled before edit'});
const w=document.createTreeWalker(b,NodeFilter.SHOW_TEXT);let n,hit=null,c=0;while(n=w.nextNode()){if(n.data.includes(OLD)){hit=n;c++}}
if(c!==1) return JSON.stringify({...r,res:'FAIL',why:'text nodes with OLD '+c});
b.focus();const k=hit.data.indexOf(OLD);const rg=document.createRange();rg.setStart(hit,k);rg.setEnd(hit,k+OLD.length);const sel=getSelection();sel.removeAllRanges();sel.addRange(rg);
if(sel.toString()!==OLD) return JSON.stringify({...r,res:'FAIL',why:'selection mismatch'});
document.execCommand('insertText',false,NEW);await sl(800);
const after=b.innerText;
if(await sha(after)!==P.es||after.length>5000||title().innerText!==tb) return JSON.stringify({...r,res:'FAIL',why:'post-edit mismatch, NOT saved (unsaved edit left in page)',len:after.length});
sv().click(); let ok=false; for(let i=0;i<40;i++){await sl(500);if(sd()){ok=true;break}}
const fin=await sha(box().innerText);
const dl=[...document.querySelectorAll('tp-yt-paper-dialog[opened],ytcp-dialog[opened]')].map(d=>d.innerText.slice(0,150));
return JSON.stringify({...r,res:ok&&fin===P.es?'OK':'FAIL',why:ok?'':'save did not complete',dl});
})()
