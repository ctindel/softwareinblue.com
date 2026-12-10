import json, re, sys, time, urllib.request, urllib.parse, urllib.error
from pathlib import Path

ENV = Path("/Users/ctindel/src/softwareinblue.com/scripts/podcast_lib/.env")
BASE = "https://app.asana.com/api/1.0"
WS = "1214822446712280"
PROJ = "1221196209514380"

pat = None
for line in ENV.read_text().splitlines():
    m = re.match(r"\s*(?:export\s+)?ASANA_PAT\s*=\s*(.*)\s*$", line)
    if m:
        pat = m.group(1).strip().strip('"').strip("'")
        break
if not pat:
    sys.exit("ASANA_PAT not found")

def redact(s: str) -> str:
    return s.replace(pat, "<REDACTED>") if pat else s

def get(path, **params):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params, safe=",")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {pat}", "Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            hdrs = {k: v for k, v in r.headers.items() if k.lower().startswith("x-ratelimit") or k.lower() == "retry-after"}
            return r.status, json.loads(r.read()), hdrs
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        return e.code, redact(body)[:400], {}

def page_all(path, **params):
    out = []
    params = dict(params, limit=100)
    while True:
        st, body, h = get(path, **params)
        if st != 200:
            return st, body, out
        out.extend(body["data"])
        nxt = body.get("next_page")
        if not nxt or not nxt.get("offset"):
            return st, body, out
        params["offset"] = nxt["offset"]
        time.sleep(0.2)

what = sys.argv[1]
if what == "me":
    st, body, h = get("/users/me", opt_fields="name,email,workspaces.name,workspaces.gid")
    # print only name + workspace names, not email
    if st == 200:
        d = body["data"]
        print("status", st, "user_name", d.get("name"), "workspaces", [w["name"]+":"+w["gid"] for w in d.get("workspaces", [])])
    else:
        print("status", st, redact(str(body)))
    print("ratelimit headers", h)
elif what == "project":
    st, body, sections = page_all(f"/projects/{PROJ}/sections", opt_fields="name,created_at")
    print("sections status", st, [s["name"]+" ("+s["gid"]+")" for s in sections])
    st, p, _ = get(f"/projects/{PROJ}", opt_fields="name,created_at,created_by.name,owner.name,team.name,archived,default_view,public,members.name,custom_field_settings.custom_field.name,custom_field_settings.custom_field.resource_type,custom_field_settings.custom_field.type,custom_field_settings.is_important")
    print("project", st, json.dumps(p.get("data", p), indent=1) if st==200 else p)
elif what == "fields":
    st, cf, out = page_all(f"/workspaces/{WS}/custom_fields", opt_fields="name,type,resource_type,enum_options.name,enum_options.enabled,enum_options.color,created_by.name,is_global_to_workspace")
    print("workspace custom_fields status", st)
    for f in out:
        print(json.dumps({k: f.get(k) for k in ("name","type","resource_type","is_global_to_workspace","created_by")}, default=str))
        if f.get("enum_options"):
            print("   enum:", [(o["name"], o.get("enabled")) for o in f["enum_options"]])
    st, pcs, out = page_all(f"/projects/{PROJ}/custom_field_settings", opt_fields="custom_field.name,custom_field.type,is_important")
    print("project custom_field_settings", st, [(x["custom_field"]["name"], x["custom_field"]["type"]) for x in out] if st==200 else pcs)
elif what == "tasks":
    st, body, tasks = page_all(f"/projects/{PROJ}/tasks", opt_fields="name,completed,due_on,due_at,assignee.name,parent.name,num_subtasks,notes,created_at,created_by.name,memberships.section.name,custom_fields.name,custom_fields.display_value,permalink_url")
    print("tasks status", st, "count", len(tasks))
    for t in tasks:
        sec = [m["section"]["name"] for m in t.get("memberships", []) if m.get("section")]
        print(json.dumps({
            "name": t["name"], "completed": t["completed"], "due_on": t.get("due_on"), "due_at": t.get("due_at"),
            "assignee": (t.get("assignee") or {}).get("name"), "parent": (t.get("parent") or {}).get("name"),
            "num_subtasks": t.get("num_subtasks"), "notes_len": len(t.get("notes") or ""),
            "created_at": t.get("created_at"), "created_by": (t.get("created_by") or {}).get("name"),
            "section": sec, "custom_fields": [(c["name"], c.get("display_value")) for c in t.get("custom_fields", []) if c.get("display_value")],
        }, default=str))
elif what == "members":
    st, body, out = page_all(f"/projects/{PROJ}/project_memberships", opt_fields="user.name,write_access")
    print("members status", st, [(m["user"]["name"], m.get("write_access")) for m in out] if st==200 else body)
