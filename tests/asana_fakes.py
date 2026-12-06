"""In-memory fake of the Asana REST endpoints the tracking tool uses. No network.

`FakeAsana.transport()` is an httpx.MockTransport. Failure injection: `fail(method, path_suffix,
mode, times=1)` where mode is "429", "500", or "timeout_after" (the write is applied, then the
reply is lost, which is the case that must not produce a duplicate).
"""
from __future__ import annotations

import json
from typing import Any, Optional

import httpx

from scripts.podcast_lib.asana_tracking import PROJECT_GID

USER_GID = "1000000000000001"


class FakeAsana:
    def __init__(self) -> None:
        self.sections: dict[str, dict[str, Any]] = {}
        self.tasks: dict[str, dict[str, Any]] = {}
        self.requests: list[tuple[str, str, Optional[dict]]] = []
        self._next = 100
        self._faults: list[list[Any]] = []

    def new_gid(self) -> str:
        self._next += 1
        return str(self._next)

    def fail(self, method: str, path_suffix: str, mode: str, times: int = 1) -> None:
        self._faults.append([method, path_suffix, mode, times])

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def writes(self) -> list[tuple[str, str, Optional[dict]]]:
        return [r for r in self.requests if r[0] != "GET"]

    # ---- helpers --------------------------------------------------------
    def _view(self, t: dict[str, Any]) -> dict[str, Any]:
        return {"gid": t["gid"], "name": t["name"], "notes": t["notes"], "completed": t["completed"],
                "due_at": t["due_at"], "parent": {"gid": t["parent"]} if t["parent"] else None,
                "memberships": t["memberships"]}

    def _project_tasks(self) -> list[dict[str, Any]]:
        return [self._view(t) for t in self.tasks.values()
                if any(m["project"]["gid"] == PROJECT_GID for m in t["memberships"])]

    def _children(self, parent: str) -> list[dict[str, Any]]:
        return [self._view(t) for t in self.tasks.values() if t["parent"] == parent]

    def _take_fault(self, method: str, path: str) -> Optional[str]:
        for f in self._faults:
            if f[0] == method and path.endswith(f[1]) and f[3] > 0:
                f[3] -= 1
                return f[2]
        return None

    def _reply(self, status: int, data: Any = None, headers: Optional[dict] = None) -> httpx.Response:
        body = {"data": data, "next_page": None} if status < 400 else {"errors": [{"message": "x"}]}
        return httpx.Response(status, json=body, headers=headers or {})

    # ---- routing --------------------------------------------------------
    def _handle(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        body = json.loads(request.content) if request.content else None
        self.requests.append((method, path, body))
        fault = self._take_fault(method, path)
        if fault == "429":
            return self._reply(429, headers={"Retry-After": "2"})
        if fault == "500":
            return self._reply(500)
        if method == "GET":
            return self._get(path)
        data = (body or {}).get("data", {})
        if fault == "timeout_after":
            self._write(method, path, data)
            raise httpx.ReadTimeout("fake: reply lost after the write", request=request)
        return self._write(method, path, data)

    def _get(self, path: str) -> httpx.Response:
        if path == "/api/1.0/users/me":
            return self._reply(200, {"gid": USER_GID, "name": "Tester"})
        if path.startswith("/api/1.0/tasks/") and path.count("/") == 4:
            t = self.tasks.get(path.rsplit("/", 1)[-1])
            if t is None:
                return self._reply(404, None)
            view = self._view(t)
            for m in view["memberships"]:
                if m["section"] and m["section"]["gid"] in self.sections:
                    m["section"] = {"gid": m["section"]["gid"],
                                    "name": self.sections[m["section"]["gid"]]["name"]}
            return self._reply(200, view)
        if path == f"/api/1.0/projects/{PROJECT_GID}/sections":
            return self._reply(200, [{"gid": s["gid"], "name": s["name"]} for s in self.sections.values()])
        if path == f"/api/1.0/projects/{PROJECT_GID}/tasks":
            return self._reply(200, self._project_tasks())
        if path.endswith("/subtasks"):
            return self._reply(200, self._children(path.split("/")[-2]))
        return self._reply(404, None)

    def _write(self, method: str, path: str, data: dict) -> httpx.Response:
        if method == "POST" and path == f"/api/1.0/projects/{PROJECT_GID}/sections":
            gid = self.new_gid()
            self.sections[gid] = {"gid": gid, "name": data["name"]}
            return self._reply(201, {"gid": gid, "name": data["name"]})
        if method == "POST" and path == "/api/1.0/tasks":
            if not data.get("projects") and not data.get("parent") and not data.get("workspace"):
                # the live API's exact refusal for a create with no container (seen 2026-12-05)
                return self._reply(400, None)
            memberships = [{"project": p, "section": None} for p in data.get("projects", [])]
            return self._reply(201, self._make_task(data, parent=None, memberships=memberships))
        if method == "POST" and path.endswith("/subtasks"):
            parent = path.split("/")[-2]
            return self._reply(201, self._make_task(data, parent=parent, memberships=[]))

        if method == "PUT" and path.startswith("/api/1.0/tasks/"):
            gid = path.rsplit("/", 1)[-1]
            task = self.tasks.get(gid)
            if task is None:
                return self._reply(404, None)
            for k, v in data.items():
                task[k] = v
            return self._reply(200, self._view(task))
        if method == "POST" and "/sections/" in path and path.endswith("/addTask"):
            section = path.split("/")[-2]
            task = self.tasks[data["task"]]
            task["memberships"] = [{"project": {"gid": PROJECT_GID}, "section": {"gid": section}}]
            return self._reply(200, None)
        return self._reply(404, None)

    def _make_task(self, data: dict, parent: Optional[str], memberships: list) -> dict[str, Any]:
        gid = self.new_gid()
        task = {"gid": gid, "name": data["name"], "notes": data.get("notes", ""), "completed": False,
                "due_at": data.get("due_at"), "parent": parent,
                "memberships": [{"project": {"gid": m["project"]},
                                 "section": {"gid": m["section"]} if m["section"] else None}
                                for m in memberships]}
        self.tasks[gid] = task
        return self._view(task)
