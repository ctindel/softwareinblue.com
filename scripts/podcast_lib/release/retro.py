"""Retrospective support: assemble the run report, and police retro edits.

The model proposes skill edits from this report; the code here only measures
and enforces the guardrails (where edits may land, how many, guardrails intact).
"""
from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from .state import ReleaseState

MAX_SKILL_EDITS = 3
SKILL_GLOB = ".claude/skills/sib-*/SKILL.md"
PROPOSAL_GLOB = ".claude/skills/sib-*/SKILL.md.proposed"
# A retro writes SKILL.md.proposed files the user applies. Only a deliberate code change
# here (not an env var, not a retro edit) switches on direct edits of SKILL.md.
ALLOW_DIRECT_SKILL_EDITS = False
# The skills that hold the confirmation rules and the retro guardrails themselves.
PROTECTED_SKILLS = ("sib-release-episode", "sib-intake", "sib-retrospective")
# Never changed by a retro, whether or not git shows them (several are gitignored).
WATCHED = (".env", "scripts/podcast_lib/.env", ".git/config")
# The release's own bookkeeping changes during a retro (events are appended); it is never an "edit".
_OWN_FILES = re.compile(r"^episodes/Episode\d+/[^/]*(_release_state|\.events\.jsonl|\.lock$)|"
                        r"^episodes/Episode\d+/[^/]*\.retro_before/")
BIG_FILE_BYTES = 1024 * 1024  # above this a file is compared by size+mtime, not content
WATCHED_DIRS = (".claude", ".git/hooks")
ADDED_FORBIDDEN = re.compile(r"--go\b|go_\w*.*\b(yes|true)\b|SIB_UNATTENDED", re.I)
REMOVED_PROTECTED = re.compile(r"confirm|go_\w+|--go\b|SIB_UNATTENDED|dry-run|\bnever\b|do not|must not|"
                               r"only after|approval|explicit", re.I)
CHANGELOG = ".claude/skills/sib-release-episode/CHANGELOG.md"
PLAN = "docs/superpowers/plans/2026-12-05-sib-release-automation.md"
GUARDRAILS_SKILL = ".claude/skills/sib-retrospective/SKILL.md"
# sha256 of the `## Guardrails` section of GUARDRAILS_SKILL. A retro may not
# change that section; changing it on purpose means updating this constant in code.
GUARDRAILS_SHA256 = "ae08d5a57f99db955948133957e8c994e1130aa5dad86d4c390af0ca8535ff51"


def _secs(a: str, b: str) -> float:
    return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()


def retro_data(state: ReleaseState, events: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    steps: dict[str, dict[str, Any]] = {}
    for name, st in state.data["steps"].items():
        steps[name] = {
            "status": st["status"], "started_at": st["started_at"], "finished_at": st["finished_at"],
            "duration_s": _secs(st["started_at"], st["finished_at"])
            if st["started_at"] and st["finished_at"] else None,
            "transitions": 0, "polls": 0, "wait_s": 0.0, "blocked_on_user_s": 0.0,
            "retries": 0, "failures": [], "message": st["message"],
        }
    entered: dict[str, tuple[str, str]] = {}  # step -> (status, at)
    ticks, exits, answers, corrected, overrides = 0, {}, 0, [], []

    def close(step: str, at: str) -> None:
        if step in entered and step in steps:
            status, since = entered.pop(step)
            if status in ("waiting", "running"):
                steps[step]["wait_s"] += _secs(since, at)
            elif status == "blocked_on_user":
                steps[step]["blocked_on_user_s"] += _secs(since, at)

    for e in events:
        t = e["type"]
        if t == "tick":
            ticks += 1
            exits[str(e["exit_code"])] = exits.get(str(e["exit_code"]), 0) + 1
        elif t == "transition" and e["step"] in steps:
            s = steps[e["step"]]
            s["transitions"] += 1
            if e["from"] == e["to"] and e["to"] in ("waiting", "running"):
                s["polls"] += 1
            else:
                close(e["step"], e["at"])
                if e["to"] in ("waiting", "running", "blocked_on_user"):
                    entered[e["step"]] = (e["to"], e["at"])
            if e["to"] == "failed":
                s["failures"].append({"at": e["at"], "link": e["link"], "message": e["message"]})
        elif t == "answer":
            answers += 1
            if e["changed_default"]:
                corrected.append(e["key"])
        elif t == "override":
            overrides.append({"at": e["at"], "action": e["action"], "step": e["step"], "note": e["note"]})
            if e["action"] == "retry" and e["step"] in steps:
                steps[e["step"]]["retries"] += 1
                entered.pop(e["step"], None)
    for step in list(entered):  # still open: count up to now
        close(step, now.isoformat())

    statuses = [s["status"] for s in steps.values()]
    terminal = ("failed" if "failed" in statuses else "done" if all(x == "done" for x in statuses)
                else "blocked_on_user" if "blocked_on_user" in statuses else "in_progress")
    return {
        "episode": state.data["episode"], "generated_at": now.isoformat(), "terminal": terminal,
        "ticks": ticks, "tick_exit_codes": exits,
        "answers": answers, "answers_that_corrected_a_default": corrected,
        "manual_overrides": overrides, "steps": steps,
    }


def guardrails_hash(skill_text: str) -> str:
    m = re.search(r"^## Guardrails\n(.*?)(?=^## |\Z)", skill_text, re.S | re.M)
    if not m:
        return ""
    return hashlib.sha256(m.group(1).strip().encode()).hexdigest()


# ---- snapshot: what the working tree looked like before the retro ----------------

def _hash_file(path: Path) -> str:
    try:
        if path.is_symlink():
            return "link:" + os.readlink(path)
        if not path.exists():
            return "DELETED"
        st = path.stat()
        if st.st_size > BIG_FILE_BYTES:
            return f"big:{st.st_size}:{st.st_mtime_ns}"
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as e:
        return f"unreadable:{e.errno}"


class RetroError(Exception):
    pass


def _status_names(out: str) -> set[str]:
    """Paths from `git status --porcelain -z` (staged, unstaged, untracked; both sides of a rename)."""
    names: set[str] = set()
    parts = out.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        names.add(entry[3:])
        if entry[0] in "RC":  # the next field is the old name
            if i < len(parts) and parts[i]:
                names.add(parts[i])
            i += 1
    return names


def snapshot(run: Callable[[list[str]], Any], repo: Path) -> dict[str, Any]:
    """{head, files}: sha of HEAD and a content hash per changed/untracked file (plus watched ones).

    Changed means anything `git status` reports, STAGED edits included (`git add` must not hide an
    edit). `episodes/` (media, transcripts, per-run state) is skipped.
    """
    st = run(["git", "status", "--porcelain", "-z", "--untracked-files=all"])
    head = run(["git", "rev-parse", "HEAD"])
    if st.rc != 0 or head.rc != 0:
        raise RetroError(f"git could not describe the working tree: {(st.stderr or head.stderr).strip()[:200]}")
    names = {n for n in _status_names(st.stdout) if not n.startswith("episodes/") and not _OWN_FILES.search(n)}
    names |= set(WATCHED) | {CHANGELOG, PLAN}
    for d in WATCHED_DIRS:  # ignored by git or not, these can change what runs
        root = repo / d
        if root.is_dir():
            names |= {p.relative_to(repo).as_posix() for p in root.rglob("*") if p.is_file() or p.is_symlink()}
    return {"head": head.stdout.strip(),
            "files": {n: _hash_file(repo / n) for n in sorted(n for n in names if n)}}


def snapshot_sha(snap: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(snap, sort_keys=True).encode()).hexdigest()


def _copy_sources(repo: Path) -> list[Path]:
    return [*(repo / ".claude" / "skills").glob("sib-*/SKILL.md"), repo / CHANGELOG, repo / PLAN]


def begin(snap: dict[str, Any], repo: Path, base: Path, ledger: Any, now: datetime) -> int:
    """Write generation N (never touching earlier ones): the snapshot, copies of the allowed files,
    and the digest of both in the out-of-repo ledger. Returns N.

    The generation is built in `<N>.tmp` and renamed to `<N>` only when complete, then the ledger
    entry is appended. A crash leaves `<N>.tmp` or an unreferenced `<N>`; the next call refuses and
    names the path to delete (it never overwrites or silently reuses one).
    """
    gen = len(ledger.load()["chain"]) + 1
    gdir, tmp = base / str(gen), base / f"{gen}.tmp"
    for leftover in (tmp, gdir):
        if leftover.exists() or leftover.is_symlink():
            raise RetroError(f"{leftover} is left over from an interrupted `retro-data` (the ledger has no "
                             f"generation {gen}). Delete it (`rm -rf {leftover}`) and run `retro-data` again")
    tmp.mkdir(parents=True, mode=0o700)
    copies = {}
    for src in _copy_sources(repo):
        if src.is_file() and not src.is_symlink():
            rel = src.relative_to(repo)
            out = tmp / "files" / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, out)
            copies[rel.as_posix()] = hashlib.sha256(out.read_bytes()).hexdigest()
    (tmp / "snapshot.json").write_text(json.dumps({**snap, "copies": copies}, sort_keys=True))
    sha = hashlib.sha256((tmp / "snapshot.json").read_bytes()).hexdigest()
    os.rename(tmp, gdir)
    ledger.append(gen, sha, now)
    return gen


def load_open(base: Path, ledger: Any) -> Optional[tuple[dict[str, Any], Callable[[str], Optional[str]]]]:
    """The snapshot of the retro in progress, verified against the ledger, plus a before-text lookup.

    Raises RetroError when the files in the repo no longer match the ledger (forged or damaged).
    """
    data = ledger.load()
    if not data["chain"] or not data["open"]:
        return None
    for entry in data["chain"][:-1]:  # earlier generations still on disk must match their ledger entry too
        old = base / str(entry["gen"]) / "snapshot.json"
        if old.is_file() and hashlib.sha256(old.read_bytes()).hexdigest() != entry["sha"]:
            raise RetroError(f"retro generation {entry['gen']} does not match the ledger kept outside the repo")
    tip = data["chain"][-1]
    gdir = base / str(tip["gen"])
    path = gdir / "snapshot.json"
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != tip["sha"]:
        raise RetroError("the retro snapshot does not match the ledger kept outside the repo (modified?)")
    doc = json.loads(path.read_text())
    copies = doc.get("copies", {})

    def before(rel: str) -> Optional[str]:
        f = gdir / "files" / rel
        if rel not in copies:
            return None
        if not f.is_file() or hashlib.sha256(f.read_bytes()).hexdigest() != copies[rel]:
            raise RetroError(f"the pre-retro copy of {rel} was modified")
        return f.read_text()
    return {"head": doc["head"], "files": doc["files"]}, before


def relevant(rel: str) -> bool:
    """Is `rel` something a retro may write or must not touch? Drift anywhere else (other work in the
    repo) is not the retro's business and does not make an open retro "dirty"."""
    return (fnmatch.fnmatchcase(rel, PROPOSAL_GLOB) or fnmatch.fnmatchcase(rel, SKILL_GLOB)
            or rel in (CHANGELOG, PLAN) or rel in WATCHED
            or any(rel == d or rel.startswith(d + "/") for d in WATCHED_DIRS))


def relevant_digest(snap: dict[str, Any]) -> str:
    """Digest of the retro-relevant files (allowed globs and watched paths) in a snapshot."""
    return hashlib.sha256(json.dumps(sorted((k, v) for k, v in snap["files"].items() if relevant(k))).encode()
                          ).hexdigest()


def edited_paths(before: dict[str, Any], now: dict[str, Any], repo: Path) -> list[str]:
    """Paths whose content differs from the snapshot, derived from the tree, never from the caller."""
    out = []
    for name in sorted(set(before["files"]) | set(now["files"])):
        old = before["files"].get(name)
        cur = now["files"].get(name) or _hash_file(repo / name)
        if old is None:
            old = "CLEAN"  # not modified/untracked then: any listing now is a change
            if name not in now["files"]:
                continue
        if old != cur:
            out.append(name)
    return out


# ---- validation -------------------------------------------------------------------

def _lines(text: Optional[str]) -> list[str]:
    return (text or "").splitlines()


def validate_retro_edits(paths: list[str], repo: Path,
                         before: Optional[Callable[[str], Optional[str]]] = None) -> list[str]:
    """Errors for a set of retro-edited files. Empty = allowed. Fails closed.

    `before(rel)` returns the pre-retro text of a file (or None if it did not exist).
    """
    errors: list[str] = []
    repo_r = repo.resolve()
    skills = 0
    for raw in paths:
        p = Path(raw)
        if p.is_absolute():
            try:
                rel = p.resolve().relative_to(repo_r).as_posix()
            except ValueError:
                errors.append(f"{raw}: outside the repo")
                continue
        else:
            rel = p.as_posix()
        parts = Path(rel).parts
        if ".." in parts:
            errors.append(f"{raw}: path escapes the repo")
            continue
        if any((repo / Path(*parts[:i])).is_symlink() for i in range(1, len(parts) + 1)):
            errors.append(f"{rel}: is or sits behind a symlink")
            continue
        name = parts[2] if len(parts) > 2 and parts[:2] == (".claude", "skills") else ""
        exists = (repo / rel).exists()
        is_proposal = fnmatch.fnmatchcase(rel, PROPOSAL_GLOB) and rel.count("/") == 3
        is_direct = fnmatch.fnmatchcase(rel, SKILL_GLOB) and rel.count("/") == 3
        if is_proposal or is_direct:
            if name in PROTECTED_SKILLS:
                errors.append(f"{rel}: {name} holds the confirmation rules/guardrails; a retro may not touch it "
                              "(describe the idea in the CHANGELOG instead)")
                continue
            if is_direct and not ALLOW_DIRECT_SKILL_EDITS:
                errors.append(f"{rel}: retros write {name}/SKILL.md.proposed for the user to apply, "
                              "not SKILL.md itself")
                continue
            if is_direct and not exists:
                errors.append(f"{rel}: a skill file was deleted")
                continue
            if is_proposal and not (repo / ".claude" / "skills" / name / "SKILL.md").exists():
                errors.append(f"{rel}: would create a new skill directory; retros only improve existing skills")
                continue
            skills += 1
        elif rel not in (CHANGELOG, PLAN):
            errors.append(f"{rel}: retro may only write {PROPOSAL_GLOB}, {CHANGELOG} and {PLAN}")
            continue
        old = before(rel) if before else None
        if is_direct and old is None:
            errors.append(f"{rel}: no pre-retro copy (a new skill, or `release retro-data` was not run)")
            continue
        new = (repo / rel).read_text(errors="replace") if exists else ""
        for tag, line in _diff_lines(old, new):
            if tag == "+" and ADDED_FORBIDDEN.search(line):
                errors.append(f"{rel}: added line grants or bypasses a go/confirmation: {line.strip()[:80]!r}")
            elif tag == "-" and REMOVED_PROTECTED.search(line):
                errors.append(f"{rel}: removed a confirmation/safety rule: {line.strip()[:80]!r}")
    if skills > MAX_SKILL_EDITS:
        errors.append(f"{skills} skill files edited; the cap is {MAX_SKILL_EDITS} per run")
    guard = repo / GUARDRAILS_SKILL
    if not guard.is_file():
        errors.append(f"{GUARDRAILS_SKILL}: missing; cannot verify the guardrails, so no retro edit is allowed")
    elif guardrails_hash(guard.read_text()) != GUARDRAILS_SHA256:
        errors.append(f"{GUARDRAILS_SKILL}: the Guardrails section was changed; revert it")
    return errors


def _diff_lines(old: Optional[str], new: str) -> list[tuple[str, str]]:
    out = []
    for ln in difflib.ndiff(_lines(old), _lines(new)):
        if ln.startswith("+ "):
            out.append(("+", ln[2:]))
        elif ln.startswith("- "):
            out.append(("-", ln[2:]))
    return out
