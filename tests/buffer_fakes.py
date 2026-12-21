"""Fakes for Buffer (MCP over httpx.MockTransport) and Drive (a scripted gws runner). No test touches the network."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

ORG_ID = "65b9457bf5c1ac6d38341f09"
CH_YT = "6b1487038541f09ecb5cd83d"
CH_PAGE = "65b945d33769a83b9642f62f"
CH_CHAD = "65b945d33769a83b9642f77a"
TEST_KEY = "bfr-test-KEY-0123456789abcdef"
FAR_FUTURE = "2031-01-01T10:00:00-05:00"

# The live shape: the personal profile is named "ctindel" (displayName is the public name).
CHANNELS = [
    {"id": CH_YT, "name": "softwareinblue", "displayName": "softwareinblue", "service": "youtube",
     "type": "channel", "isDisconnected": False, "isLocked": False},
    {"id": CH_PAGE, "name": "softwareinblue", "displayName": "Can I get that software in blue?",
     "service": "linkedin", "type": "page", "isDisconnected": False, "isLocked": False},
    {"id": CH_CHAD, "name": "ctindel", "displayName": "Chad Tindel", "service": "linkedin",
     "type": "profile", "isDisconnected": False, "isLocked": False},
]


# Account b (softwareinblue.com login): X and Instagram, as listed live on 2026-12-10. Facebook is not connected.
ORG_B = "65b9457bf5c1ac6d38341f0b"
CH_X = "65b945d33769a83b9642f0a1"
CH_IG = "65b945d33769a83b9642f0a2"
KEY_B = "bfr-test-KEYB-0123456789abcdef"
CHANNELS_B = [
    {"id": CH_X, "name": "softwareinblue", "displayName": "softwareinblue", "service": "twitter",
     "type": "profile", "isDisconnected": False, "isLocked": False},
    {"id": CH_IG, "name": "softwareinblue", "displayName": "softwareinblue", "service": "instagram",
     "type": "business", "isDisconnected": False, "isLocked": False},
]


class FakeBuffer:
    """Routes MCP tools/call to Python callables. Records every call. Scripts 429s and errors per tool.

    `posts` are the existing posts list_posts returns; a created post is appended to it (store_created), so a
    later dedup check sees it, as it would on Buffer. `page_size` makes list_posts page with hasNextPage True.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.auth_headers: list[str] = []
        self.session_headers: list[Optional[str]] = []
        self.channels = [dict(c) for c in CHANNELS]
        self.accounts: Optional[list[dict[str, Any]]] = None  # None: one organization with the cap below
        self.limit = 10
        self.posts: list[dict[str, Any]] = []
        self.page_size: Optional[int] = None
        self.store_created = True
        self.session_id: Optional[str] = "sess-1"
        self.create_reply: Callable[[dict[str, Any]], Any] = self._default_create
        self.fail_create: Optional[Exception] = None
        self.create_status: Optional[int] = None  # HTTP status for create_post instead of an answer
        self.create_answer: Optional[str] = None  # raw text body for create_post (e.g. not JSON)
        self.throttle: dict[str, list[int]] = {}  # tool -> Retry-After values to answer 429 with, in order
        self.throttle_header: dict[str, list[str]] = {}  # raw Retry-After header values (dates allowed)
        self.isError: dict[str, str] = {}
        self.wrapped = False  # the live server's shape: one text item holding [payload, {"rateLimit": ...}]
        self.raise_after_store: Optional[Exception] = None  # the post is stored, then the answer is lost (a timeout)
        self._next_id = 1000

    def scheduled(self, count: int, due: str = FAR_FUTURE) -> None:
        """Add `count` scheduled posts (on a channel that is not one under test) with the given dueAt."""
        for i in range(count):
            self.posts.append({"id": f"sched{i:04d}", "channelId": CH_YT, "text": f"other {i}",
                               "dueAt": due, "status": "scheduled", "assets": []})

    def _default_create(self, args: dict[str, Any]) -> Any:
        self._next_id += 1
        post_id = f"{self._next_id:024x}"
        return {"post": {"id": post_id, "status": "scheduled"}}

    def _tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "get_account":
            if self.accounts is not None:
                return {"id": "acct", "organizations": self.accounts}
            return {"id": "acct", "organizations": [{"id": ORG_ID, "name": "My Organization",
                                                     "limits": {"scheduledPosts": self.limit}}]}
        if name == "list_channels":
            return self.channels
        if name == "list_posts":
            nodes = self.posts
            if args.get("status") == ["scheduled"]:
                nodes = [p for p in self.posts if p.get("status") == "scheduled"]
            if args.get("channelIds"):
                nodes = [p for p in nodes if p.get("channelId") in args["channelIds"]]
            start = int(args.get("after") or 0)
            size = self.page_size or len(nodes) or 1
            page = nodes[start:start + size]
            more = start + size < len(nodes)
            info = {"hasNextPage": more, "endCursor": str(start + size) if more else None}
            return {"edges": [{"node": p} for p in page], "pageInfo": info}
        if name == "get_post":
            return {"id": args["postId"], "status": "scheduled", "externalLink": None, "error": None}
        if name == "create_post":
            if self.fail_create is not None:
                raise self.fail_create
            reply = self.create_reply(args)
            if self.store_created:
                node = {"id": (reply.get("post") or reply).get("id") if isinstance(reply, dict) else None,
                        "channelId": args.get("channelId"), "text": args.get("text"), "dueAt": args.get("dueAt"),
                        "status": "scheduled", "assets": args.get("assets") or [],
                        "metadata": args.get("metadata")}
                self.posts.append(node)
            if self.raise_after_store is not None:
                raise self.raise_after_store
            return reply
        raise AssertionError(f"unexpected tool {name}")

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.auth_headers.append(request.headers.get("authorization", ""))
        self.session_headers.append(request.headers.get("mcp-session-id"))
        method = body.get("method")
        if method == "initialize":
            headers = {"mcp-session-id": self.session_id} if self.session_id else {}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}}, headers=headers)
        if method == "notifications/initialized":
            return httpx.Response(202)
        name, args = body["params"]["name"], body["params"]["arguments"]
        self.calls.append((name, args))
        if name == "create_post" and self.create_status is not None:
            return httpx.Response(self.create_status, text=self.create_answer or "")
        if name == "create_post" and self.create_answer is not None:
            return httpx.Response(200, text=self.create_answer, headers={"content-type": "application/json"})
        if self.throttle_header.get(name):
            raw = self.throttle_header[name].pop(0)
            return httpx.Response(429, headers={"retry-after": raw},
                                  json={"errors": [{"message": "slow down"}]})
        if self.throttle.get(name):
            wait = self.throttle[name].pop(0)
            return httpx.Response(429, headers={"retry-after": str(wait)},
                                  json={"errors": [{"message": "slow down", "extensions": {"window": "15m"}}]})
        if name in self.isError:
            text = self.isError[name]
            if self.wrapped:
                text = json.dumps([text, {"rateLimit": [{"remaining": 140, "resetSeconds": 800}]}])
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 2, "result": {
                "isError": True, "content": [{"type": "text", "text": text}]}})
        data = self._tool(name, args)
        rate = {"rateLimit": [{"remaining": 140, "resetSeconds": 800}]}
        if self.wrapped:
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 2, "result": {"content": [
                {"type": "text", "text": json.dumps([data, rate])}]}})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 2, "result": {"content": [
            {"type": "text", "text": json.dumps(data)}, {"type": "text", "text": json.dumps(rate)}]}})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def tool_calls(self, name: str) -> list[dict[str, Any]]:
        return [a for n, a in self.calls if n == name]


_Q_NAME = re.compile(r"name = '((?:[^'\\]|\\.)*)'")
_Q_CONTAINS = re.compile(r"name contains '((?:[^'\\]|\\.)*)'")
_Q_PARENT = re.compile(r"'((?:[^'\\]|\\.)*)' in parents")
_Q_MIME = re.compile(r"mimeType = '((?:[^'\\]|\\.)*)'")


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


def gws_upload_target(args: list[str], cwd: Optional[str]) -> Path:
    """The file gws reads for an --upload, or gws's own refusal (the rule seen with gws `drive files create`).

    gws takes --upload only for a path inside its working directory: an absolute path, or one that resolves outside
    it, is error[validation]. A value starting with '-' is read as a flag. A call with no directory of its own (cwd
    None) runs in gws's scratch directory, so every upload there is refused."""
    from scripts.podcast_lib.drive_share import DriveError
    raw = args[args.index("--upload") + 1]
    if raw.startswith("-"):
        raise DriveError("gws drive files create failed: error[validation]: error: unexpected argument "
                         f"'{raw[:2]}' found")
    if cwd is None or os.path.isabs(raw):
        raise DriveError(f"gws drive files create failed: error[validation]: --upload '{raw}' resolves to "
                         f"'{raw}' which is outside the current directory")
    base = Path(cwd).resolve()
    target = (base / raw).resolve()
    if not target.is_relative_to(base):
        raise DriveError(f"gws drive files create failed: error[validation]: --upload '{raw}' resolves to "
                         f"'{target}' which is outside the current directory")
    if not target.is_file():
        raise DriveError(f"gws drive files create failed: error[validation]: --upload '{raw}': no such file")
    return target


class FakeGws:
    """Scripted `gws` for drive_share. Keeps a store of Drive files; honours the `q` clauses drive_share sends
    (parent, name with \\-escapes, mimeType) and records every argv in `calls`.

    An --upload is read the way gws reads it (gws_upload_target), so a path gws would refuse raises here too. `cwds`
    and `uploads` record the working directory of each call and the argv of each upload as it was sent."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.cwds: list[Optional[str]] = []
        self.uploads: list[tuple[list[str], Optional[str]]] = []
        self.files: dict[str, dict[str, Any]] = {}
        self.fail_on: Optional[str] = None
        self.permission_bodies: list[dict[str, Any]] = []
        self.accounts_used: list[Optional[str]] = []
        self.denied_accounts: set[str] = set()  # accounts whose sharing call is refused with a 403
        self.deleted: list[dict[str, Any]] = []
        self.public: set[str] = set()  # files that have an anyone-permission now
        self._n = 0

    def add(self, name: str, parent: str, *, file_id: Optional[str] = None, mime: str = "video/quicktime",
            size: Optional[int] = None, md5: Optional[str] = None, owned: bool = True) -> str:
        """Seed a file that is already in Drive (for the reuse and lookup paths)."""
        fid = file_id or f"seed-{name}"
        self.files[fid] = {"id": fid, "name": name, "parents": [parent], "mimeType": mime,
                           "size": None if size is None else str(size), "md5Checksum": md5, "ownedByMe": owned,
                           "trashed": False}
        return fid

    def __call__(self, args: list[str], timeout: Optional[int] = None, account: Optional[str] = None,
                 cwd: Optional[str] = None) -> Any:
        self.calls.append(list(args))
        self.cwds.append(cwd)
        self.accounts_used.append(account)
        if self.fail_on and self.fail_on in " ".join(args):
            from scripts.podcast_lib.drive_share import DriveError
            raise DriveError(f"gws {' '.join(args[:3])} failed: boom")
        if args[:3] == ["drive", "files", "list"]:
            q = json.loads(args[args.index("--params") + 1])["q"]
            name = _unescape(_Q_NAME.search(q).group(1)) if _Q_NAME.search(q) else None
            contains = _unescape(_Q_CONTAINS.search(q).group(1)) if _Q_CONTAINS.search(q) else None
            parent = _unescape(_Q_PARENT.search(q).group(1)) if "in parents" in q else None
            mime = _unescape(_Q_MIME.search(q).group(1)) if "mimeType" in q else None
            hits = [f for f in self.files.values() if not f["trashed"]
                    and (name is None or f["name"] == name)
                    and (contains is None or contains in f["name"])
                    and (parent is None or parent in f["parents"]) and (mime is None or f["mimeType"] == mime)]
            return {"files": [{k: v for k, v in f.items() if k not in ("parents", "trashed")} for f in hits]}
        if args[:3] == ["drive", "files", "create"]:
            body = json.loads(args[args.index("--json") + 1])
            self._n += 1
            fid = f"id{self._n}" + re.sub(r"[^A-Za-z0-9]", "", body["name"])  # Drive-like: letters and digits
            rec = {"id": fid, "name": body["name"], "parents": body.get("parents", []),
                   "mimeType": body.get("mimeType", ""), "size": None, "md5Checksum": None, "ownedByMe": True,
                   "trashed": False}
            if "--upload" in args:
                self.uploads.append((list(args), cwd))
                path = gws_upload_target(args, cwd)
                rec["size"] = str(path.stat().st_size)
                rec["md5Checksum"] = hashlib.md5(path.read_bytes()).hexdigest()
                rec["mimeType"] = args[args.index("--upload-content-type") + 1]
            self.files[fid] = rec
            return {"id": fid}
        if args[:3] == ["drive", "files", "get"]:
            file_id = json.loads(args[args.index("--params") + 1])["fileId"]
            rec = self.files[file_id]
            return {k: v for k, v in rec.items() if k not in ("parents", "trashed")}
        if args[:3] == ["drive", "permissions", "create"]:
            if account in self.denied_accounts:
                from scripts.podcast_lib.drive_share import DriveError
                raise DriveError(f"gws drive permissions create failed: 403 Forbidden: insufficient permissions")
            file_id = json.loads(args[args.index("--params") + 1])["fileId"]
            self.permission_bodies.append(json.loads(args[args.index("--json") + 1]))
            self.public.add(file_id)
            return {"id": f"perm-{file_id}"}
        if args[:3] == ["drive", "permissions", "list"]:
            file_id = json.loads(args[args.index("--params") + 1])["fileId"]
            perms = [{"id": f"perm-{file_id}", "type": "anyone", "role": "reader"}] if file_id in self.public else []
            return {"permissions": perms}
        if args[:3] == ["drive", "permissions", "delete"]:
            params = json.loads(args[args.index("--params") + 1])
            self.deleted.append({"account": account, "params": params})
            self.public.discard(params["fileId"])
            return {}
        raise AssertionError(f"unexpected gws call: {' '.join(args)}")

    def count(self, *words: str) -> int:
        return sum(1 for c in self.calls if all(w in c for w in words))
