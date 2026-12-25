"""`python3 -m scripts.podcast_lib.release ...` — Typer sub-app for the release engine.

Exit codes of `advance`: 0 all done, 1 a step failed, 2 usage/no state/refused,
3 waiting (run again after `wake_in` seconds) or busy (another release command holds
the lock; `wake_in` 60 for `advance`, "try again in a minute" for the others),
4 blocked (integration pending), 5 needs the user (run `intake`).

Every command that changes the state holds an exclusive per-episode lock for its
whole run. Approvals (`answer go_*`, confirm items, `advance --go`, and `mark` /
`retry --force` / sensitive `set` that skip ordering) are accepted only from a human:
an interactive terminal, or a one-time token (10 minutes, bound to what it was
minted for) that `status --token` prints on /dev/tty. Grants live outside the repo
and are bound to the previewed command and inputs. This guards against an unattended
session approving itself by accident; it is NOT a security boundary against anyone
who can already run commands as you (see the plan doc for the settings.json deny rules).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from typing import Any, Callable, Iterator, Optional

import typer
from rich.console import Console

from .. import human_gate
from . import amplify, events, feed, intake as intake_mod, retro
from .advance import (NotReadyToApprove, Step, advance as run_advance, approval_digest, grant_steps, preview,
                      select, stale_grants)
from .context import Context, real_context
from .grants import GrantError, RetroLedger
from .private import PrivateFileError, private_dir
from .redact import redact_facts
from .state import CMD, ReleaseState, StateBusy, StateError, lock as state_lock, state_path
from .steps import ATTEMPT_GUARDED, build_steps

app = typer.Typer(help="End-to-end episode release: durable state, polling, feed verification.",
                  no_args_is_help=True)

# Replaced in tests.
context_factory: Callable[[int], Context] = real_context


def _unattended() -> bool:
    return os.environ.get("SIB_UNATTENDED") == "1"


def _tty_write(text: str) -> bool:  # replaced in tests
    """Print to the controlling terminal only (never stdout, which a session may capture)."""
    try:
        with open("/dev/tty", "w") as tty:
            tty.write(text)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def _grants_ok() -> Iterator[None]:
    """An unusable grants file stops the command (exit 2, with the reason); it is never a failed step."""
    try:
        yield
    except (GrantError, PrivateFileError) as e:
        typer.echo(f"grants: {e}", err=True)
        raise typer.Exit(2)


@contextlib.contextmanager
def _locked(episode: int, *, busy_exit: int = 3, on_busy: Optional[Callable[[str], None]] = None,
            must_exist: bool = True) -> Iterator[tuple[Context, Optional[ReleaseState], list[Step]]]:
    """Context + state + steps, holding the episode's exclusive lock for the whole command."""
    ctx = context_factory(episode)
    steps = build_steps()
    path = state_path(episode, ctx.repo)
    try:
        with state_lock(path), _grants_ok():
            state: Optional[ReleaseState] = None
            if must_exist:
                try:
                    state = ReleaseState.load(path, [s.name for s in steps], ctx.grants_dir)
                except StateError as e:
                    typer.echo(str(e), err=True)
                    raise typer.Exit(2)
            yield ctx, state, steps
    except StateBusy as e:
        if on_busy:
            on_busy(str(e))
        typer.echo(str(e), err=True)
        raise typer.Exit(busy_exit)


def _open_readonly(episode: int) -> tuple[Context, ReleaseState, list[Step]]:
    ctx = context_factory(episode)
    steps = build_steps()
    try:
        state = ReleaseState.load(state_path(episode, ctx.repo), [s.name for s in steps], ctx.grants_dir)
    except StateError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2)
    return ctx, state, steps


def _hint(scope: list[str]) -> str:
    """The `--for` words that mint a token for `scope` (go:X is written go_X)."""
    return " ".join("--for " + (f"go_{x[3:]}" if x.startswith("go:") else x) for x in scope)


def _token_value(option: Optional[str], from_stdin: bool) -> Optional[str]:
    """The confirmation token: SIB_CONFIRM_TOKEN, `--confirm-token-stdin`, or (discouraged) --confirm-token."""
    if option:
        typer.echo("warning: a token on the command line shows in the process list and shell history; "
                   "prefer SIB_CONFIRM_TOKEN or --confirm-token-stdin", err=True)
        return option
    env = os.environ.get("SIB_CONFIRM_TOKEN", "").strip()
    if env:
        return env
    if from_stdin:
        return sys.stdin.readline().strip() or None
    return None


def _authorize(state: ReleaseState, ctx: Context, token: Optional[str], what: str,
               scope: list[str]) -> Callable[[], None]:
    """An approval needs a human. Returns `commit()`, to call once the action succeeded (it spends the token).

    Allowed for a person at a terminal (human_gate.is_human, which is never true under SIB_UNATTENDED=1), or
    for a valid token: minted by a person in their own terminal (minting needs is_human), scope-bound,
    unexpired and unspent. A token passes even under SIB_UNATTENDED=1: it IS the person's decision, carried
    to a session that is not at a terminal. A bare `yes` or `--go` without one is refused there.
    """
    if human_gate.is_human():
        return lambda: None
    if token and state.grants.token_ok(token, scope, ctx.now()):
        return state.grants.consume_token
    why = "SIB_UNATTENDED=1 is set and no valid token was given" if _unattended() else "no person is at a terminal"
    typer.echo(f"refused: {what} needs a human ({why}). Run it in a terminal, or run "
               f"`{CMD} status {ctx.episode} --token {_hint(scope)}` in your own terminal and give the printed "
               "token through SIB_CONFIRM_TOKEN or --confirm-token-stdin (valid 10 minutes, once; a second "
               "token minted meanwhile replaces it).", err=True)
    raise typer.Exit(2)


def _event(ctx: Context, state: ReleaseState, type: str, **fields) -> None:
    events.append(events.events_path(state.path), ctx.episode, ctx.now(), type, **fields)


@app.command("init")
def init(episode: int = typer.Argument(..., help="Episode number, e.g. 46")) -> None:
    """Create the state file and record the feed baseline (item count and guids before the release)."""
    with _locked(episode, must_exist=False) as (ctx, _, steps):
        path = state_path(episode, ctx.repo)
        if path.exists():
            typer.echo(f"State already exists: {path}")
            raise typer.Exit(0)
        status, body = ctx.http_get(feed.ANCHOR_RSS_URL)
        try:
            items = feed.parse_feed(body) if status == 200 else None
        except feed.FeedError:
            items = None
        if items is None:
            typer.echo(f"Anchor feed: cannot read {feed.ANCHOR_RSS_URL} (HTTP {status}); no baseline, not "
                       "initialised. This is a feed/network problem, not a step: wait and run "
                       f"`python3 -m scripts.podcast_lib.release init {episode}` again.", err=True)
            raise typer.Exit(1)
        # Only an item that carries this episode's number counts as "already published".
        # A guest-name-only match could be a returning guest's older episode; it stays in the baseline.
        present = feed.find_episode(items, episode)
        guest = intake_mod.yget(intake_mod.load_meta(ctx), "episode.guest.full_name")
        by_name = None if present else (feed.find_episode(items, episode, guest) if guest else None)
        state = ReleaseState.new(path, episode, [s.name for s in steps], ctx.now())
        state.facts["baseline_item_count"] = len(items) - (1 if present else 0)
        state.facts["baseline_guids"] = [i.guid for i in items if not (present and i.guid == present.guid)]
        state.save()
        typer.echo(f"Initialised {path}; baseline {state.facts['baseline_item_count']} feed items"
                   + (f" (episode {episode} is already in the feed)" if present else ""))
        if by_name:
            typer.echo(f"note: the older item '{by_name.title}' mentions the guest but has no episode number; "
                       "it stays in the baseline and will not satisfy the Anchor-feed gate.")


def _print_report(report, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps({"exit": report.exit_code, "wake_in": report.wake_in,
                               "needs_user": report.needs_user, "notify": report.notify,
                               "note": report.note, "steps": report.steps}, indent=2))
        return
    console = Console()
    for row in report.steps:
        console.print(f"{row['status']:>16}  {row['step']:<20} {row['message']}", markup=False, highlight=False)
    console.print(f"exit={report.exit_code} wake_in={report.wake_in} needs_user={report.needs_user}",
                  markup=False, highlight=False)
    if report.note:
        console.print(f"note: {report.note}", markup=False, highlight=False)


def _expand(go: list[str], steps: list[Step]) -> list[str]:
    return [x.name for x in steps if x.external] if "all" in go else list(go)


def _confirm_keys() -> list[str]:
    return [i.key for i in intake_mod.ITEMS if i.kind == "confirm" and not i.key.startswith("go_")]


def _external_dependents(step: str, steps: list[Step]) -> bool:
    """Would marking/resetting `step` change what an outward-facing step may do?"""
    by = {s.name: s for s in steps}
    if by[step].external:
        return True
    return any(s.external and step in _ancestors(s.name, by) for s in steps)


def _ancestors(name: str, by: dict[str, Step]) -> set[str]:
    out: set[str] = set()
    for d in by[name].deps:
        out |= {d} | _ancestors(d, by)
    return out


def _confirm_typed(name: str, shown: str, digest: str) -> None:
    """A person at a terminal approves a go by typing the first 10 hex digits of what they were shown."""
    typer.echo(f"{name} would run: {shown}\n{name} digest {digest[:10]} (sha256 {digest})")
    typed = typer.prompt(f"type {digest[:10]} to approve exactly this for {name}", default="", show_default=False)
    if typed.strip().lower() != digest[:10]:
        typer.echo(f"not approved: {name}", err=True)
        raise typer.Exit(2)


@app.command("advance")
def advance(
    episode: int = typer.Argument(...),
    go: list[str] = typer.Option([], "--go", help="Grant a real run to an outward-facing step (or `all`), bound "
                                                  "to the command shown by the dry-run. Human only."),
    only: list[str] = typer.Option([], "--only", help="Restrict to step or group names."),
    as_json: bool = typer.Option(False, "--json"),
    confirm_token: Optional[str] = typer.Option(None, "--confirm-token", help="One-time token (discouraged on argv; prefer SIB_CONFIRM_TOKEN)."),
    confirm_token_stdin: bool = typer.Option(False, "--confirm-token-stdin", help="Read the one-time token from stdin."),
    keep_page_body: bool = typer.Option(False, "--keep-page-body", help="episode_page: keep an existing page body "
                                        "that differs from the template render (default: refuse)."),
) -> None:
    """Run one tick: do everything that can be done now, then report."""
    def busy(msg: str) -> None:
        busy_report = {"exit": 3, "wake_in": 60, "needs_user": [], "notify": False, "note": msg, "steps": []}
        if as_json:
            typer.echo(json.dumps(busy_report, indent=2))

    with _locked(episode, on_busy=busy) as (ctx, state, steps):
        ctx.keep_page_body = keep_page_body
        commit = None
        problems: dict[str, str] = {}
        try:
            if go:
                names = _expand(go, steps)
                unknown = [n for n in names if n not in {s.name for s in steps if s.external}]
                if unknown:
                    raise ValueError(f"Unknown or not outward-facing step: {', '.join(unknown)}")
                commit = _authorize(state, ctx, _token_value(confirm_token, confirm_token_stdin),
                                    "`advance --go`", [f"go:{n}" for n in names])
                rows = intake_mod.checklist(ctx, state, steps=set(names))
                by = {s.name: s for s in steps}
                human = human_gate.is_human()
                ok_names, expect = [], {}
                for n in names:  # what was reviewed must be what runs
                    if state.status(n) == "done" or state.started(n):
                        if "all" not in go:
                            ok_names.append(n)  # named explicitly: say why there is nothing to grant
                        continue
                    absent = [k for k in intake_mod.missing_for(rows, n) if k != f"go_{n}"]
                    if absent:  # never ask for a go on a placeholder preview
                        problems[n] = "required inputs are missing: " + ", ".join(absent)
                        continue
                    try:
                        digest = approval_digest(by[n], ctx, state)
                        shown = preview(by[n], ctx, state)
                    except GrantError:
                        raise
                    except Exception as e:
                        problems[n] = str(e) if isinstance(e, NotReadyToApprove) else \
                            f"cannot preview: {type(e).__name__}: {e}"
                        continue
                    if human:
                        _confirm_typed(n, shown, digest)
                    elif state.grants.token_bound(f"go:{n}") != digest:
                        problems[n] = ("the token was not minted for this preview, or it changed since: what you "
                                       f"approved has changed; run `{CMD} status {episode} --token --for go_{n}` again")
                        continue
                    expect[n] = digest
                    ok_names.append(n)
                res = grant_steps(state, steps, ctx, ok_names, expect=expect,
                                  missing=lambda step: intake_mod.missing_for(rows, step.name))
                problems.update(res.problems)
                if res.granted and commit:
                    commit()
                if "all" in go and not res.granted and not problems:
                    typer.echo("nothing to grant: every outward-facing step has started or finished", err=True)
                for n, why in sorted(problems.items()):
                    typer.echo(f"no grant for {n}: {why}", err=True)
            wanted = {s.name for s in select(steps, only)}
            rows = intake_mod.checklist(ctx, state, steps=wanted, stale_go=stale_grants(state, steps, ctx))
            report = run_advance(state, steps, ctx, only=only,
                                 missing=lambda step: intake_mod.missing_for(rows, step.name))
        except (ValueError, StateError) as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2)
    _print_report(report, as_json)
    raise typer.Exit(report.exit_code)


def _scopes(names: list[str], steps: list[Step]) -> list[str]:
    """`--for` words -> token scopes: go_<step> (or a bare step name), a confirm key, mark:/retry:<step>,
    set:<key>, retro:abandon."""
    external = {s.name for s in steps if s.external}
    every = {s.name for s in steps}
    out = []
    for n in names:
        if n.startswith("go_") and n[3:] in external:
            out.append(f"go:{n[3:]}")
        elif n in external:
            out.append(f"go:{n}")
        elif n in _confirm_keys():
            out.append(f"confirm:{n}")
        elif n.partition(":")[0] in ("mark", "retry") and n.partition(":")[2] in every:
            out.append(n)
        elif n.startswith("set:") and n[4:] in HUMAN_ONLY:
            out.append(n)
        elif n in ("retro:abandon", "retro-abandon"):
            out.append("retro:abandon")
        elif n in ("retro:accept-drift", "retro-accept-drift"):
            out.append("retro:accept-drift")
        else:
            typer.echo(f"cannot mint a token for {n!r}. Use go_<step>, a confirm item "
                       f"({', '.join(_confirm_keys())}), mark:<step>, retry:<step>, set:<key> "
                       f"({', '.join(HUMAN_ONLY)}) or retro:abandon.", err=True)
            raise typer.Exit(2)
    return out


@app.command("status")
def status(
    episode: int = typer.Argument(...), as_json: bool = typer.Option(False, "--json"),
    token: bool = typer.Option(False, "--token", help="Mint a one-time approval token (10 min), print it and "
                                                      "the preview+digest it approves on the terminal. Needs a "
                                                      "person at a terminal."),
    for_: list[str] = typer.Option([], "--for", help="What the token is for (required with --token): go_<step>, "
                                                     "a confirm item, mark:<step>, retry:<step>, set:<key>."),
) -> None:
    """Show the stored state without running anything."""
    if as_json and token:
        typer.echo("--json never carries a token; run `status --token` without --json in your own terminal", err=True)
        raise typer.Exit(2)
    ctx, state, steps = _open_readonly(episode)
    recorded_on = intake_mod.yget(intake_mod.load_meta(ctx), "episode.recorded_on") or None
    with _grants_ok():
        rows = [{"step": s.name, "group": s.group, **{k: state.step(s.name)[k] for k in
                 ("status", "message", "next_check_at")}} for s in steps]
        if as_json:  # never carries a token; secret-looking facts are masked
            typer.echo(json.dumps({"facts": redact_facts(state.facts), "recorded_on": recorded_on,
                                   "go": state.grants.granted(), "steps": rows}, indent=2))
            return
        typer.echo(f"recorded_on: {recorded_on or '(not set: `release intake` asks for it)'}")
        for r in rows:
            typer.echo(f"{r['status']:>16}  {r['step']:<20} {r['message']}")
        if token:
            _mint(ctx, state, steps, for_)


def _mint(ctx: Context, state: ReleaseState, steps: list[Step], for_: list[str]) -> None:
    if not human_gate.is_human():
        typer.echo("no token: this needs a person at a terminal (stdin and stdout TTYs) and SIB_UNATTENDED unset",
                   err=True)
        raise typer.Exit(2)
    if not for_:
        typer.echo("no token: say what it is for with --for (go_<step>, a confirm item, mark:<step>, retry:<step>, "
                   "set:<key>); a token covers only what you name", err=True)
        raise typer.Exit(2)
    scope = _scopes(for_, steps)
    by = {s.name: s for s in steps}
    bind, shown = {}, []
    for sc in scope:
        if sc.startswith("go:"):  # the token carries the digest of the preview the person is shown now
            try:
                digest, text = approval_digest(by[sc[3:]], ctx, state), preview(by[sc[3:]], ctx, state)
            except GrantError:
                raise
            except NotReadyToApprove as e:
                typer.echo(f"no token: {sc[3:]}: {e}", err=True)
                raise typer.Exit(2)
            except Exception as e:
                typer.echo(f"no token: {sc[3:]} cannot be previewed yet ({type(e).__name__}: {e})", err=True)
                raise typer.Exit(2)
            bind[sc] = digest
            shown.append(f"  {sc[3:]}: would run: {text}\n  {sc[3:]}: digest {digest[:10]}")
    try:
        with state_lock(state.path):
            tok = state.grants.mint_token(scope, ctx.now(), bind)
    except StateBusy:
        typer.echo("no token: another release command is running; try again in a minute", err=True)
        raise typer.Exit(3)
    text = f"approval token (once, valid 10 minutes, for {', '.join(scope)}): {tok}\n" + "\n".join(shown) + "\n"
    if not _tty_write(text):
        state.grants.consume_token()
        typer.echo("no token: cannot open /dev/tty", err=True)
        raise typer.Exit(2)
    typer.echo("token printed on the terminal")


@app.command("lookup-recorded-on")
def lookup_recorded_on(episode: int = typer.Argument(...)) -> None:
    """Search your primary Google Calendar (read-only) for the recording date and cache the candidates.

    Run only when you ask for it: `intake`, `advance` and `status` never call the calendar. Nothing is stored
    in the metadata; confirm a date with `answer <EPISODE> recorded_on YYYY-MM-DD`.
    """
    ctx, state, _steps = _open_readonly(episode)
    try:
        rec = intake_mod.lookup_recorded_on(ctx, state)
    except intake_mod.IntakeError as e:
        typer.echo(f"refused: {e}", err=True)
        raise typer.Exit(1)
    if rec["error"]:
        typer.echo(f"note: {rec['error']}")
    if not rec["candidates"]:
        typer.echo(f"calendar lookup found nothing between {rec['window'][0]} and {rec['window'][1]}; "
                   f"give the date: answer {episode} recorded_on YYYY-MM-DD")
    for c in rec["candidates"]:
        typer.echo(f"  {c['date']}  {c['title']}  [{c['reason']}]")
    typer.echo(f"nothing is stored. Confirm one or give the date: python3 -m scripts.podcast_lib.release answer "
               f"{episode} recorded_on YYYY-MM-DD")


@app.command("intake")
def intake(
    episode: int = typer.Argument(...),
    scope: str = typer.Option("release", help="release | clips (adds the clip-file checks)"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List what the release still needs from the user. Exit 0 = nothing, 5 = questions open."""
    ctx, state, steps = _open_readonly(episode)
    with _grants_ok():
        rows = _intake_rows(ctx, state, steps, scope)
    open_rows = [r for r in rows if r["status"] != "ok"]
    if as_json:
        typer.echo(json.dumps({"open": open_rows, "ok": [r["key"] for r in rows if r["status"] == "ok"]}, indent=2))
    else:
        for r in open_rows:
            extra = f" [{r['error']}]" if r["error"] else ""
            default = f" (default: {r['suggested']})" if r["suggested"] else ""
            shown = f"\n          would run: {r['preview']}" if r.get("preview") else ""
            typer.echo(f"{r['status']:>8}  {r['key']:<22} {r['prompt']} <{r['format']}>{default}{extra}{shown}")
            if r.get("note"):
                typer.echo(f"          note: {r['note']}")
            for sug in r.get("suggestions") or []:
                typer.echo(f"          suggestion (not stored until you answer): {sug['date']}  {sug['title']}  [{sug['reason']}]")
        typer.echo(f"{len(open_rows)} open, {len(rows) - len(open_rows)} ok")
    raise typer.Exit(5 if open_rows else 0)


def _intake_rows(ctx: Context, state: ReleaseState, steps: list[Step], scope: str) -> list[dict]:
    rows = intake_mod.checklist(ctx, state, scope=scope, stale_go=stale_grants(state, steps, ctx))
    by = {s.name: s for s in steps}
    for r in rows:  # show the user exactly what a go would approve
        if r["key"].startswith("go_") and r["key"][3:] in by:
            try:
                r["preview"] = preview(by[r["key"][3:]], ctx, state)
            except Exception as e:
                r["preview"] = f"(cannot preview yet: {type(e).__name__}: {e})"
    return rows


@app.command("answer")
def answer(episode: int = typer.Argument(...), key: str = typer.Argument(...),
           value: str = typer.Argument(..., help="The answer. For a go_* item typed by a person: the first 10 "
                                                 "hex digits of the digest shown (run once with `yes` to see it)."),
           confirm_token: Optional[str] = typer.Option(None, "--confirm-token", help="One-time token (discouraged on argv; prefer SIB_CONFIRM_TOKEN)."),
    confirm_token_stdin: bool = typer.Option(False, "--confirm-token-stdin", help="Read the one-time token from stdin.")) -> None:
    """Validate and store one intake answer (metadata YAML key, state fact or go grant)."""
    with _locked(episode) as (ctx, state, steps):
        commit, expect = None, None
        if key.startswith("go_"):
            commit = _authorize(state, ctx, _token_value(confirm_token, confirm_token_stdin),
                                f"`answer {key}`", [f"go:{key[3:]}"])
            step = next((x for x in steps if x.name == key[3:] and x.external), None)
            if step is not None:
                try:
                    digest, shown = approval_digest(step, ctx, state), preview(step, ctx, state)
                except GrantError:
                    raise
                except NotReadyToApprove as e:
                    typer.echo(f"rejected {key}: {e}", err=True)
                    raise typer.Exit(1)
                except Exception as e:
                    typer.echo(f"rejected {key}: cannot preview {step.name} yet ({type(e).__name__}: {e}); fix its "
                               "inputs first", err=True)
                    raise typer.Exit(1)
                if human_gate.is_human():  # a person approves what they were just shown, not "yes"
                    typer.echo(f"{step.name} would run: {shown}\n{step.name} digest {digest[:10]} (sha256 {digest})")
                    if value.strip().lower() != digest[:10]:
                        typer.echo(f"not approved. To approve exactly this: `{CMD} answer {episode} {key} "
                                   f"{digest[:10]}`", err=True)
                        raise typer.Exit(1)
                    value, expect = "yes", digest
                else:
                    expect = state.grants.token_bound(f"go:{step.name}")
                    if expect is None:
                        typer.echo(f"refused: this token carries no preview of {step.name}. Mint one with "
                                   f"`{CMD} status {episode} --token --for {key}`", err=True)
                        raise typer.Exit(2)
        elif intake_mod.item_kind(key) == "confirm":
            commit = _authorize(state, ctx, _token_value(confirm_token, confirm_token_stdin),
                                f"`answer {key}`", [f"confirm:{key}"])
        try:
            res = intake_mod.answer(ctx, state, key, value, expect_digest=expect)
        except intake_mod.IntakeError as e:  # a rejected value does not spend the token
            typer.echo(f"rejected {key}: {e}", err=True)
            raise typer.Exit(1)
        if commit:
            commit()
        _event(ctx, state, "answer", key=key, had_default=res["had_default"], changed_default=res["changed_default"])
    typer.echo(f"stored {key} -> {res['stored_in']}")


def _bad(msg: str):
    raise ValueError(msg)


def _nonneg_int(v: str) -> int:
    return int(v) if re.fullmatch(r"\d{1,9}", v) else _bad("expected a non-negative integer")


def _token(v: str) -> str:
    return v if re.fullmatch(r"[^\s]{1,300}", v) else _bad("expected one token without spaces (max 300 chars)")


# Facts a person may correct by hand, with the validator/coercer each one needs. Everything
# else (go grants, intake answers, secrets, step status, push/attempt records) is not settable.
SETTABLE: dict[str, Callable[[str], Any]] = {
    "youtube_id": lambda v: v if feed.valid_video_id(v) else _bad("not a YouTube video id (11 chars of A-Za-z0-9_-)"),
    "baseline_item_count": _nonneg_int,
    "baseline_guids": lambda v: [_token(x.strip()) for x in v.split(",") if x.strip()] or _bad("expected a list"),
    "anchor_guid": _token,
    "amplify_job_id": lambda v: v if re.fullmatch(r"\d{1,12}", v) else _bad("expected digits"),
    "transcript_flags_ack": lambda v: v if re.fullmatch(r"[0-9a-f]{64}", v) else _bad("expected the 64-hex sha256 the step printed"),
    "transcript_backfill": lambda v: v if v == "1" else _bad("expected 1"),
    "transcribe_backend": lambda v: v if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,30}", v) else _bad("expected a backend name"),
}
# Settable only by a human: they steer the feed-before-deploy gate, point at a build, or name the video
# the site and the announcement will link to (`youtube_id`; the metadata links come in through `answer`
# and appear in the preview of the steps that publish them).
# transcript_flags_ack: the content scan blocked a public transcript; only a person may wave it through.
HUMAN_ONLY = ("baseline_item_count", "baseline_guids", "anchor_guid", "amplify_job_id", "youtube_id",
              "transcript_flags_ack")


@app.command("set")
def set_fact(episode: int = typer.Argument(...), pairs: list[str] = typer.Argument(..., help="KEY=VALUE ..."),
             confirm_token: Optional[str] = typer.Option(None, "--confirm-token", help="One-time token (discouraged on argv; prefer SIB_CONFIRM_TOKEN)."),
    confirm_token_stdin: bool = typer.Option(False, "--confirm-token-stdin", help="Read the one-time token from stdin.")) -> None:
    """Manual override of an allowed state fact (youtube_id, baseline_*, ...). Logged."""
    with _locked(episode) as (ctx, state, _):
        parsed: dict[str, Any] = {}
        for pair in pairs:
            key, sep, value = pair.partition("=")
            if not sep or not key:
                typer.echo(f"expected KEY=VALUE, got {pair!r}", err=True)
                raise typer.Exit(2)
            if key not in SETTABLE:
                typer.echo(f"`set` cannot change {key!r}. Allowed: {', '.join(sorted(SETTABLE))}. Intake answers go "
                           "through `answer`; go grants need a human.", err=True)
                raise typer.Exit(2)
            try:
                parsed[key] = SETTABLE[key](value)
            except ValueError as e:
                typer.echo(f"rejected {key}: {e}", err=True)
                raise typer.Exit(2)
        human = [k for k in parsed if k in HUMAN_ONLY]
        commit = _authorize(state, ctx, _token_value(confirm_token, confirm_token_stdin),
                            f"`set {', '.join(human)}`", [f"set:{k}" for k in human]) if human else None
        for key, value in parsed.items():
            state.facts[key] = value
            _event(ctx, state, "override", action="set", step="", note=key)
        state.save()
        if commit:
            commit()
    typer.echo("ok")


@app.command("mark")
def mark(episode: int = typer.Argument(...), step: str = typer.Argument(...),
         note: str = typer.Option("", help="Why this was done by hand."),
         confirm_token: Optional[str] = typer.Option(None, "--confirm-token", help="One-time token (discouraged on argv; prefer SIB_CONFIRM_TOKEN)."),
    confirm_token_stdin: bool = typer.Option(False, "--confirm-token-stdin", help="Read the one-time token from stdin.")) -> None:
    """Manual override: record a step as done because it was completed outside the engine (works on a failed step)."""
    with _locked(episode) as (ctx, state, steps):
        if step not in {s.name for s in steps}:
            typer.echo(f"Unknown step: {step}", err=True)
            raise typer.Exit(2)
        commit = None
        if _external_dependents(step, steps):  # skips ordering that outward-facing steps rely on
            commit = _authorize(state, ctx, _token_value(confirm_token, confirm_token_stdin),
                                f"`mark {step}`", [f"mark:{step}"])
        try:
            state.mark_done(step, ctx.now(), f"marked done by hand: {note}".rstrip(": "))
        except StateError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2)
        state.save()
        if commit:
            commit()
        _event(ctx, state, "override", action="mark", step=step, note=note)
    typer.echo(f"{step}: done")


# Steps whose result is derived from the one before; a rebuilt deploy must re-run them.
DOWNSTREAM_OF = {"site_deploy": ("wait_amplify_build", "verify_podtrac_feed"),
                 "thumbnails": ("publish_site_assets", "sync_assets"),  # a re-rendered cover is copied again
                 "publish_site_assets": ("sync_assets",)}
DOWNSTREAM_FACTS = ("amplify_job_ended_at", "amplify_errors", "verify_http_errors")


@app.command("retry")
def retry(episode: int = typer.Argument(...), step: str = typer.Argument(...),
          force: bool = typer.Option(False, "--force", help="Also reset a step that is done, or one that "
                                                            "already acted outside (it may have published)."),
          confirm_token: Optional[str] = typer.Option(None, "--confirm-token", help="One-time token (discouraged on argv; prefer SIB_CONFIRM_TOKEN)."),
    confirm_token_stdin: bool = typer.Option(False, "--confirm-token-stdin", help="Read the one-time token from stdin.")) -> None:
    """Put a failed step back to pending, and revoke its go (a retry needs a fresh yes)."""
    with _locked(episode) as (ctx, state, steps):
        by = {s.name: s for s in steps}
        if step not in by:
            typer.echo(f"Unknown step: {step}", err=True)
            raise typer.Exit(2)
        tried = state.facts.get(f"{step}_attempted_at")
        if step in ATTEMPT_GUARDED and tried and not force:
            typer.echo(f"refused: {step} was started at {tried} and may already have acted outside "
                       f"(log: {state.facts.get(step + '_log', 'unknown')}). Check the outside world "
                       f"(YouTube Studio/Spotify/Buffer) first; if it did NOT happen, `retry {episode} {step} --force`, "
                       f"if it did, `mark {episode} {step}`.", err=True)
            raise typer.Exit(2)
        commit = _authorize(state, ctx, _token_value(confirm_token, confirm_token_stdin),
                            f"`retry {step} --force`", [f"retry:{step}"]) if force else None
        try:
            state.reset(step, ctx.now(), force=force)
            for d in DOWNSTREAM_OF.get(step, ()):  # their result belonged to the deploy being redone
                if state.status(d) != "pending":  # done, failed, waiting, running...: all belonged to the old deploy
                    state.reset(d, ctx.now(), force=True)
        except StateError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2)
        if step == "site_deploy":
            old = state.facts.get("amplify_job_id")
            if old:  # a forced retry must not re-adopt the build we gave up on
                state.facts["amplify_excluded_jobs"] = [*state.facts.get("amplify_excluded_jobs", []), old]
            gone = ["amplify_job_id", "amplify_job_started_at", "site_deploy_attempted_at", *DOWNSTREAM_FACTS]
            sha = state.facts.get("pushed_sha")
            on_remote = bool(sha) and not force and ctx.run(
                ["git", "merge-base", "--is-ancestor", str(sha), f"origin/{amplify.BRANCH}"]).rc == 0
            if not on_remote:  # keep pushed_sha/pushed_at when the remote already has the commit: no second push,
                gone += ["pushed_sha", "pushed_at"]  # and the auto-build grace window still applies
            for k in gone:
                state.facts.pop(k, None)
        state.save()
        if commit:
            commit()
        _event(ctx, state, "override", action="retry", step=step, note="force" if force else "")
    typer.echo(f"{step}: pending" + (f" (go revoked; it needs a new `go_{step}` before it acts)"
                                      if by[step].external else ""))


def _retro_parts(ctx: Context, state: ReleaseState):
    base = state.path.with_name(state.path.stem + ".retro_before")
    return base, RetroLedger(ctx.grants_dir, ctx.episode)


@app.command("retro-data")
def retro_data(episode: int = typer.Argument(...),
               accept_drift: bool = typer.Option(False, "--accept-drift", help="Take the current state of the "
                                                 "retro-relevant files as the new baseline (human only)."),
               confirm_token: Optional[str] = typer.Option(None, "--confirm-token"),
               confirm_token_stdin: bool = typer.Option(False, "--confirm-token-stdin")) -> None:
    """Print the run report (JSON) a retrospective is based on, and snapshot the working tree first."""
    with _locked(episode) as (ctx, state, _):
        base, ledger = _retro_parts(ctx, state)
        try:
            now = retro.snapshot(ctx.run, ctx.repo)
            open_ = retro.load_open(base, ledger)
        except retro.RetroError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2)
        if open_:  # a retro is already in progress
            edited = [e for e in retro.edited_paths(open_[0], now, ctx.repo) if retro.relevant(e)]
            if edited:  # a new snapshot now would make these edits the baseline
                typer.echo(f"refused: a retro is in progress and the tree already differs from its snapshot "
                           f"({', '.join(edited[:6])}). Run `{CMD} retro-check {episode} --summary ...` first; "
                           "fix what it rejects (a new retro-data cannot launder it).", err=True)
                raise typer.Exit(1)
        else:
            closed = ledger.closed_tree()
            if closed is not None and closed != retro.relevant_digest(now):
                if not accept_drift:
                    typer.echo("refused: the retro-relevant files (skills, changelog, plan, .env, .claude, git hooks) "
                               "changed since the last retro was closed, outside any retro. Look at what changed "
                               f"(`git status`, `git diff`); if you made the change, run `{CMD} retro-data {episode} "
                               "--accept-drift` in your terminal.", err=True)
                    raise typer.Exit(1)
                drift_commit = _authorize(state, ctx, _token_value(confirm_token, confirm_token_stdin),
                                          "`retro-data --accept-drift`", ["retro:accept-drift"])
            else:
                drift_commit = None
            try:
                private_dir(base)
                retro.begin(now, ctx.repo, base, ledger, ctx.now())
            except (retro.RetroError, OSError) as e:
                typer.echo(f"retro-data: {e}", err=True)
                raise typer.Exit(2)
            if drift_commit:
                drift_commit()
            _event(ctx, state, "retro_snapshot", head=now["head"], count=len(now["files"]),
                   digest=retro.snapshot_sha(now))
        typer.echo(json.dumps(retro.retro_data(state, events.read(events.events_path(state.path)), ctx.now()),
                              indent=2))


@app.command("retro-check")
def retro_check(
    episode: int = typer.Argument(...),
    paths: Optional[list[str]] = typer.Argument(None, help="Ignored: the edited set is derived from the working "
                                                            "tree against the `retro-data` snapshot."),
    summary: str = typer.Option(..., help="One line: what changed, or `no changes`."),
) -> None:
    """Enforce the retrospective guardrails on what changed since `retro-data`. Exit 1 = revert."""
    with _locked(episode) as (ctx, state, _):
        base, ledger = _retro_parts(ctx, state)
        try:
            open_ = retro.load_open(base, ledger)
            if open_ is None:
                typer.echo("retro edit rejected: no snapshot in progress; run `retro-data` before editing "
                           "anything", err=True)
                raise typer.Exit(1)
            before, before_text = open_
            now = retro.snapshot(ctx.run, ctx.repo)
            edited = retro.edited_paths(before, now, ctx.repo)
            errors = retro.validate_retro_edits(edited, ctx.repo, before_text)
        except retro.RetroError as e:
            typer.echo(f"retro edit rejected: {e}", err=True)
            raise typer.Exit(1)
        if now["head"] != before["head"]:
            errors.append("HEAD moved since the snapshot: a retro must not commit")
        if paths and sorted(paths) != edited:
            typer.echo(f"note: ignoring the listed paths; the working tree shows these edits: {edited}", err=True)
        if errors:
            for e in errors:
                typer.echo(f"retro edit rejected: {e}", err=True)
            typer.echo("undo: delete new *.proposed files; restore a tracked file with `git checkout -- <file>`; "
                       "a file that is not tracked cannot be restored by git, copy it back from the "
                       f"{base.name}/ folder next to the state file.", err=True)
            raise typer.Exit(1)
        ledger.close(retro.relevant_digest(now))
        _event(ctx, state, "retro", edits=edited, summary=summary)
    typer.echo("retro edits allowed and logged")


@app.command("retro-abandon")
def retro_abandon(episode: int = typer.Argument(...),
                  confirm_token: Optional[str] = typer.Option(None, "--confirm-token", help="One-time token (discouraged on argv; prefer SIB_CONFIRM_TOKEN)."),
    confirm_token_stdin: bool = typer.Option(False, "--confirm-token-stdin", help="Read the one-time token from stdin.")) -> None:
    """Close an open retro without checking it (a person decided to drop it, e.g. after reverting by hand)."""
    with _locked(episode) as (ctx, state, _):
        commit = _authorize(state, ctx, _token_value(confirm_token, confirm_token_stdin),
                            "`retro-abandon`", ["retro:abandon"])
        _, ledger = _retro_parts(ctx, state)
        if not ledger.load()["open"]:
            typer.echo("no retro in progress")
            return
        try:
            tree = retro.relevant_digest(retro.snapshot(ctx.run, ctx.repo))
        except retro.RetroError as e:
            typer.echo(f"retro-abandon: {e}", err=True)
            raise typer.Exit(2)
        ledger.close(tree)
        commit()
        _event(ctx, state, "override", action="retro-abandon", step="", note="")
    typer.echo("retro closed without a check; the next retro-data starts a new snapshot")
