import re
import sys
sys.path.insert(0, "/Users/ctindel/src/softwareinblue.com")
from scripts.podcast_lib import clips_sheet as cs


def walk(fid, ind=""):
    for c in cs._list_children(fid):
        mt = c.get("mimeType", "")
        print(ind + c["name"], mt.split(".")[-1].split("/")[-1], c["id"])
        if mt.endswith("folder"):
            walk(c["id"], ind + "  ")


for e in (41, 42):
    for f in cs._list_children(cs.SIB_DRIVE_ROOT_ID):
        if re.match(r"^Episode_0*%d$" % e, f["name"]):
            print("==", f["name"])
            walk(f["id"])
