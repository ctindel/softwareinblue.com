"""The release engine: one tick over the step table.

No judgment here. A step runs when its dependencies are done, its inputs are
complete and (if it touches the outside world) it has a go grant. Polling
cadence, timeouts and the exit code are computed, never guessed.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable, Optional

from . import events
from .context import Context
from .grants import GrantError, digest_of
from .state import ReleaseState
from .timeutil import parse_publish_time, parse_when

EXIT_DONE, EXIT_FAILED, EXIT_WAITING, EXIT_BLOCKED, EXIT_NEEDS_USER = 0, 1, 3, 4, 5
WAKE_MIN_S, WAKE_MAX_S = 60, 300
WAKE_NEEDS_USER_S = 1800  # slow cadence while only the user can unblock (answers, files, ...)
WAKE_GO_S = 300  # while the ONLY open needs are a go_* (and a just-asked 2FA code): the user is expected soon
FAST_NEEDS = frozenset({"spotify_2fa_code"})  # a code goes stale in minutes: poll at the go cadence
NOTIFY_REPEAT_S = 4 * 3600  # re-notify this often while the same questions stay open
MAX_BLOCKED_H = float(os.environ.get("SIB_RELEASE_MAX_BLOCKED_H", "24"))  # then stop scheduling wakes


@dataclass(frozen=True)
class Outcome:
    status: str  # done | waiting | running | blocked | blocked_on_user | failed
    message: str = ""
    facts: dict[str, Any] = field(default_factory=dict)
    next_check_in: Optional[int] = None
    fields: dict[str, Any] = field(default_factory=dict)


RunFn = Callable[[Context, ReleaseState, bool], Outcome]
ProbeFn = Callable[[Context, ReleaseState], Optional[Outcome]]


@dataclass(frozen=True)
class Step:
    name: str
    group: str
    run: RunFn  # run(ctx, state, go); go=False must only describe, never act
    deps: tuple[str, ...] = ()
    external: bool = False
    probe: Optional[ProbeFn] = None  # "already satisfied in the outside world?"
    timeout_s: Optional[int] = None
    poll_s: int = 300
    link: str = ""  # name of the chain link, used in failure messages
    # Earliest time the outside world can act (e.g. a scheduled publish). The
    # timeout is measured from the later of first_wait_at and this.
    not_before: Optional[Callable[[ReleaseState], Optional[str]]] = None
    # Inputs (besides the dry-run command) that a go approves, e.g. the YouTube title and the
    # files that will be pushed. A change after approval voids the grant.
    approval: Optional[Callable[[Context, ReleaseState], Any]] = None


@dataclass
class Report:
    exit_code: int
    steps: list[dict[str, str]]
    needs_user: list[str]
    notify: bool
    wake_in: Optional[int]
    note: Optional[str] = None


EVENTS_SOFT_CAP = 2 * 1024 * 1024  # bytes; past this, identical repeated polls are no longer logged


class NotReadyToApprove(Exception):
    """A go cannot be given yet: what it would approve is incomplete or will still change."""

    def __init__(self, why: str) -> None:
        super().__init__(f"cannot approve yet: {why}")


def _why_not(e: Exception) -> str:
    return str(e) if isinstance(e, NotReadyToApprove) else f"cannot preview: {type(e).__name__}: {e}"


def preview(step: Step, ctx: Context, state: ReleaseState) -> str:
    return step.run(ctx, state, False).message


def approval_parts(step: Step, ctx: Context, state: ReleaseState) -> dict[str, str]:
    """One sha256 per thing a go approves: the dry-run text and every input the step lists.

    Raises NotReadyToApprove while a step it depends on is not done (what it would approve can still change).
    """
    unmet = [d for d in step.deps if state.status(d) != "done"]
    if unmet:
        raise NotReadyToApprove("these steps are not done yet: " + ", ".join(unmet))
    inputs = step.approval(ctx, state) if step.approval else {}
    parts = {"preview": digest_of(preview(step, ctx, state))}
    parts.update({f"input:{k}": digest_of(v) for k, v in sorted(inputs.items())})
    return parts


def approval_digest(step: Step, ctx: Context, state: ReleaseState) -> str:
    """What a go binds to: the dry-run command plus the inputs that shape the action."""
    return digest_of({"step": step.name, "parts": approval_parts(step, ctx, state)})


def changed_parts(old: dict[str, str], new: dict[str, str]) -> str:
    """Which approved things differ now, with short old/new digests (an old grant without parts: unknown)."""
    if not old:
        return "the approved command/inputs"
    keys = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
    return ", ".join(f"{k} ({(old.get(k) or 'none')[:8]} -> {(new.get(k) or 'none')[:8]})" for k in keys)


@dataclass
class GrantResult:
    granted: list[str]
    problems: dict[str, str]  # step -> why it got no grant


def grant_steps(state: ReleaseState, steps: list[Step], ctx: Context, names: Iterable[str],
                missing: Optional[Callable[[Step], list[str]]] = None,
                expect: Optional[dict[str, str]] = None) -> GrantResult:
    """Grant each of `names` (or `all` = every external step), bound to its current approval digest.

    Per step: a step that cannot be previewed, that still lacks required inputs (a grant must never
    bind a placeholder preview) or that already started gets no grant and is reported, without
    stopping the others. `expect` maps a step to the digest the person approved: a grant is refused when
    what would run now has another digest.
    """
    names = list(names)
    by = {s.name: s for s in steps}
    every = "all" in names
    if every:
        names = [s.name for s in steps if s.external]
    granted, digests, parts, problems = [], {}, {}, {}
    for n in names:
        if n not in by:
            raise ValueError(f"Unknown step: {n}")
        step = by[n]
        if state.status(n) == "done" or state.started(n):
            if not every:
                problems[n] = "already started or done; a new go needs `retry --force` first"
            continue
        try:
            absent = [k for k in (missing(step) if missing else []) if k != f"go_{n}"]
            if absent:
                problems[n] = "required inputs are missing: " + ", ".join(absent)
                continue
            p = approval_parts(step, ctx, state)
        except GrantError:
            raise
        except Exception as e:
            problems[n] = _why_not(e)
            continue
        d = digest_of({"step": n, "parts": p})
        if expect and n in expect and expect[n] != d:
            problems[n] = "what you approved has changed since you were shown it; look at the new preview and approve again"
            continue
        digests[n], parts[n] = d, p
        granted.append(n)
    state.grant_go(granted, digests, ctx.now(), parts)
    return GrantResult(granted, problems)


def stale_grants(state: ReleaseState, steps: list[Step], ctx: Context) -> dict[str, str]:
    """External steps whose grant no longer matches what would run now -> which inputs changed."""
    out: dict[str, str] = {}
    for s in steps:
        if s.external and not state.started(s.name) and state.has_go(s.name):
            try:
                now = approval_parts(s, ctx, state)
                if state.go_digest(s.name) != digest_of({"step": s.name, "parts": now}):
                    out[s.name] = changed_parts(state.go_parts(s.name), now)
            except GrantError:
                raise
            except Exception:  # an unpreviewable step cannot be matched to its approval either
                out[s.name] = "the command can no longer be previewed"
    return out


def select(steps: list[Step], only: Optional[Iterable[str]]) -> list[Step]:
    if not only:
        return steps
    wanted = set(only)
    unknown = wanted - {s.name for s in steps} - {s.group for s in steps}
    if unknown:
        raise ValueError(f"Unknown step or group: {', '.join(sorted(unknown))}")
    return [s for s in steps if s.name in wanted or s.group in wanted]


def _tick_step(step: Step, state: ReleaseState, ctx: Context, now: datetime,
               missing: Callable[[Step], list[str]]) -> Optional[Outcome]:
    st = state.step(step.name)
    if st["status"] in ("done", "failed"):
        return None
    if any(state.status(d) != "done" for d in step.deps):
        return None
    due = st.get("next_check_at")
    if st["status"] in ("waiting", "running") and due and now < datetime.fromisoformat(due):
        return None
    try:
        out = step.probe(ctx, state) if step.probe else None
        if out is None:
            # Inputs are only needed to start. An outward-facing step has started once its pid and attempt
            # time are recorded (BEFORE the side effect, and its grant is spent then); that is derived from
            # those records, never from `status`, which a hand-edit can reset.
            started = state.started(step.name) if step.external else st["status"] in ("waiting", "running")
            needs = [] if started else list(missing(step))
            stale = ""
            if step.external and not started:
                granted = state.go_digest(step.name)
                if granted is None:
                    if f"go_{step.name}" not in needs:
                        needs.append(f"go_{step.name}")
                else:
                    now_parts = approval_parts(step, ctx, state)
                    if granted != digest_of({"step": step.name, "parts": now_parts}):
                        stale = changed_parts(state.go_parts(step.name), now_parts)
                        if f"go_{step.name}" not in needs:
                            needs.append(f"go_{step.name}")
            if needs:
                try:
                    shown = preview(step, ctx, state) if step.external else ""
                except NotReadyToApprove as e:  # nothing to approve yet: say why, do not fail the step
                    shown = f"({e})"
                msg = ("needs: " + ", ".join(needs) + (f" (what you approved has changed: {stale})" if stale else "")
                       + (f" | dry-run: {shown}" if shown else ""))
                return Outcome("blocked_on_user", msg, fields={"needs": needs})
            out = step.run(ctx, state, True)
    except GrantError:
        raise  # the grants file is unusable: that is for the operator, not a failed step
    except Exception as e:  # fail loud, but never lose the state
        return Outcome("failed", f"{step.link or step.name}: {type(e).__name__}: {e}")
    first = st.get("first_wait_at")
    if out.status in ("waiting", "running") and step.timeout_s and first:
        start = datetime.fromisoformat(first)
        nb = step.not_before(state) if step.not_before else None
        if nb:
            start = max(start, parse_publish_time(nb))
        waited = (now - start).total_seconds()
        if waited > step.timeout_s:
            return Outcome("failed", f"{step.link or step.name}: timed out after "
                                     f"{int(waited // 60)} min; last: {out.message}", out.facts)
    return out


def advance(
    state: ReleaseState,
    steps: list[Step],
    ctx: Context,
    *,
    go: Iterable[str] = (),
    only: Optional[Iterable[str]] = None,
    missing: Callable[[Step], list[str]] = lambda step: [],
) -> Report:
    now = ctx.now()
    go = list(go)
    grant_note = ""
    if go:
        res = grant_steps(state, steps, ctx, go, missing=missing)
        grant_note = "; ".join(f"no grant for {n}: {why}" for n, why in sorted(res.problems.items()))
    selected = select(steps, only)
    log = events.events_path(state.path)
    for step in selected:
        out = _tick_step(step, state, ctx, now, missing)
        if out is None:
            continue
        state.facts.update(out.facts)
        fields = dict(out.fields)
        if out.status in ("waiting", "running"):
            delay = out.next_check_in or step.poll_s
            fields["next_check_at"] = (now + timedelta(seconds=delay)).isoformat()
        if out.status != "blocked_on_user":
            fields.setdefault("needs", [])
        old = state.status(step.name)
        before = state.step(step.name)["message"]
        state.transition(step.name, out.status, now, out.message, **fields)
        state.save()
        repeat = old == out.status and before == state.step(step.name)["message"]
        quiet = repeat and (out.status in ("blocked", "blocked_on_user") or
                            (log.exists() and log.stat().st_size > EVENTS_SOFT_CAP))
        if not quiet:  # nothing changed: no new information for the retrospective
            events.append(log, state.data["episode"], now, "transition", step=step.name, to=out.status,
                          message=out.message, link=step.link if out.status == "failed" else "",
                          **{"from": old})
    report = _report(state, steps, selected, now)
    if grant_note:
        report.note = "; ".join(x for x in (report.note, grant_note) if x)
    events.append(log, state.data["episode"], now, "tick", exit_code=report.exit_code,
                  only=sorted(only) if only else [])
    return report


def _report(state: ReleaseState, steps: list[Step], selected: list[Step], now: datetime) -> Report:
    by_name = {s.name: s for s in steps}
    chosen = {s.name for s in selected}

    def stuck_behind(name: str, seen: set[str]) -> list[str]:
        """Steps (even outside the selection) whose state decides this pending step's fate."""
        out: list[str] = []
        for d in by_name[name].deps:
            if d in seen:
                continue
            seen.add(d)
            if state.status(d) == "pending":
                out += stuck_behind(d, seen)
                if d not in chosen and all(state.status(x) == "done" for x in by_name[d].deps):
                    out.append(d)  # runnable, but this selection does not include it: only a full advance starts it
            elif state.status(d) != "done":
                out.append(d)
        return out

    rows, statuses, needs, waits, unrun = [], [], set(), [], []
    for s in selected:
        st = state.step(s.name)
        msg = st["message"]
        unmet = [d for d in s.deps if state.status(d) != "done"]
        eff = st["status"]
        if st["status"] == "pending" and unmet:
            msg = "waiting on: " + ", ".join(unmet)
            if any(state.status(d) == "pending" for d in stuck_behind(s.name, set())):
                msg += " (not started: this selection does not run it; run the full advance)"
            behind = [d for d in stuck_behind(s.name, set())]
            kinds = {state.status(d) for d in behind}
            if "failed" in kinds:
                eff = "failed"
            elif kinds & {"waiting", "running", "pending"}:  # a wait outside the selection is still a wait
                eff = "waiting"
                unrun += [d for d in behind if state.status(d) == "pending"]
            elif "blocked_on_user" in kinds:
                eff = "blocked_on_user"
            for d in behind:
                if state.status(d) == "pending":
                    waits.append(WAKE_MIN_S)
                elif state.status(d) in ("waiting", "running"):
                    due = state.step(d).get("next_check_at")
                    waits.append((datetime.fromisoformat(due) - now).total_seconds() if due else WAKE_MAX_S)
                elif state.status(d) == "blocked_on_user" and eff == "blocked_on_user":
                    needs.update(state.step(d).get("needs") or [])
        rows.append({"step": s.name, "group": s.group, "status": st["status"], "message": msg})
        statuses.append(eff)
        if st["status"] == "blocked_on_user":
            needs.update(st.get("needs") or [])
        if st["status"] in ("waiting", "running") and st.get("next_check_at"):
            waits.append((datetime.fromisoformat(st["next_check_at"]) - now).total_seconds())
    needs_user = sorted(needs)
    if "failed" in statuses:
        code = EXIT_FAILED
    elif all(x == "done" for x in statuses):
        code = EXIT_DONE
    elif "waiting" in statuses or "running" in statuses:
        code = EXIT_WAITING
    elif needs_user:
        code = EXIT_NEEDS_USER
    else:
        code = EXIT_BLOCKED
    wake, note = None, None
    if unrun and code == EXIT_WAITING:
        note = ("selection waits on steps it does not run: " + ", ".join(sorted(set(unrun)))
                + "; run the full `advance` (no --only)")
    if code == EXIT_WAITING:
        wake = int(max(WAKE_MIN_S, min(WAKE_MAX_S, min(waits) if waits else WAKE_MAX_S)))
    elif code == EXIT_NEEDS_USER:
        # Only a go is missing: the user is expected to answer soon, so poll faster than for other questions.
        wake = WAKE_GO_S if needs_user and all(n.startswith("go_") or n in FAST_NEEDS for n in needs_user) else WAKE_NEEDS_USER_S
    # Escalation: stop polling a release nobody is answering.
    if code == EXIT_NEEDS_USER:
        since = parse_when(state.data.setdefault("blocked_since", now.isoformat()))
        if (now - since).total_seconds() > MAX_BLOCKED_H * 3600:
            wake = None
            note = (f"blocked on the user for more than {MAX_BLOCKED_H:g}h: no more wakes are scheduled. "
                    "Answer the open questions (`python3 -m scripts.podcast_lib.release intake`) and run `advance` again.")
    else:
        state.data.pop("blocked_since", None)
    # Notify once per distinct set of needs, and again every NOTIFY_REPEAT_S while they stay open.
    last = state.data.get("notified_at")
    notify = bool(needs_user) and (needs_user != state.data.get("notified_needs") or last is None
                                   or (now - parse_when(last)).total_seconds() >= NOTIFY_REPEAT_S)
    if notify:
        state.data["notified_at"] = now.isoformat()
    state.data["notified_needs"] = needs_user
    state.save()
    return Report(code, rows, needs_user, notify, wake, note)
