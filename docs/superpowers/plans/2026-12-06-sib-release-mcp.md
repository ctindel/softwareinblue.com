# SIB release MCP server (PR 1 of 8: core)

`scripts/mcp/sib_release_server.py` is a Mac-side MCP server that lets Maggie, a container agent, read the state of a
SIB episode release. It is read-only by construction. The release engine's approval surface is out of reach: the
server never builds an argv for it.

## Tools (exactly two)

| Tool | Arguments | Built from | Returns |
|---|---|---|---|
| `release_status` | `episode: int` (0..999) | `status N --json` (one read) | `{episode, steps: [{name, group, status, message, link, next_check_at}]}` |
| `release_intake` | `episode: int`, `scope: "release" \| "clips" \| "all"` (default `all`) | `intake N --scope S --json` (`all` runs `clips`, which already includes every release item) | `{rows: [{key, state}]}` |

- `status` is one of `pending`, `running`, `waiting`, `blocked`, `blocked_on_user`, `done`, `failed`, as the engine
  wrote it. `message` is clipped to 500 characters. `next_check_at` is the ISO time the engine recorded, unchanged.
- `link` is the first `https://` URL in a step's message, reduced to scheme, host and path. The query string, fragment
  and any `user:pass@` are dropped, because they carry keys, signatures and passwords. `null` when no URL is present.
- `state` is `ok`, `missing`, `invalid` or `task`. A `go_*` row carries only its key and state. Its preview, suggested
  value and error are never returned.

### What the server does not derive

`status --json` carries only each step's name, group, status, message and next_check_at. The engine's exit code, wake
interval and needs-user list come from `advance --json`. That command runs a tick, and a tick can publish, so this
server does not call it. The engine computes those values inside `advance._report`, which also writes state, so they
cannot be re-computed here without drifting from it. Open questions come from `release_intake`. Tools that need the
engine's exit or wake time must read `advance` in their own terminal, not through this server.

### Snapshots

`release_status` is one read of one file, so it cannot mix two moments of the episode. `release_intake` is a separate
read. A caller that reads both may see them differ by an engine tick between the two calls.

## Failures are shapes, never data

Any failure returns `{status, broken_link, since, retry_after_s}` and nothing else:

| `status` | When | `broken_link` | `retry_after_s` |
|---|---|---|---|
| `busy` | more than `MAX_CONCURRENT` (2) calls are in flight: the excess call is answered at once and starts nothing (`retry_after_s` 5). The release CLI's exit 3 (a held state lock) also maps here as a defensive branch. | `null` | 5 or 60 |
| `unreachable` | the CLI did not finish within 60 s (the child's process group is killed and reaped), or the Mac could not start it | `engine` or `mac_server` | 60 |
| `error` | the CLI refused or failed; its JSON is malformed or inconsistent; a stream exceeded its cap; or the input was invalid | `null` for invalid input; `engine`, or `auth` when the grants store is unusable | `null` |

Exit 3 is defensive. The real `status` and `intake` commands take no episode lock, so they never exit 3 in normal
operation. The branch exists so that an unexpected busy reply is reported as busy and never as data.

`since` is when this call observed the failure. The server keeps no cache, so a failure can never replay an earlier
pass. `tailscale` is a `broken_link` value that the caller reports when it cannot reach this address; the server
itself never returns it.

## Limits

| Limit | Value | Behaviour past it |
|---|---|---|
| Calls in flight | `MAX_CONCURRENT` = 2 | `busy`, `retry_after_s` 5, nothing is started |
| CLI stdout | 1 MiB | the child is stopped; `error`, `engine` |
| CLI stderr | 64 KiB | the child is stopped; `error`, `engine` |
| Cleanup | any failure after the child starts (a reader that cannot start, a wait that raises, a timeout, an overflow) | the child's process group is killed, the child is reaped, the pipes are closed |
| CLI wall time | 60 s | the child is killed; `unreachable`, `engine` |
| Step message | 500 characters | clipped with `...`; a trailing piece of the token is removed |

### Cancellation and the cap

The concurrency slot belongs to the worker thread that runs the engine call, not to the awaiting task. The worker
holds it until its child is killed (the whole process group) and reaped, then releases it. So `MAX_CONCURRENT` caps
live children. When a client disconnects, the awaiting task is cancelled: it only sets the worker's stop flag, and
the worker's wait (ticked every 0.1 s) sees it, kills the group, reaps the child and releases the slot. A cancelled
call therefore ends its child within about a tenth of a second, not at the 60 s timeout, and a new call is answered
`busy` only while a child is really alive.

### Event loop and worker threads

The MCP registration (`MCP_TOOLS`) is async. The concurrency slot is taken on the event loop before the work is
dispatched, and the blocking body runs in a worker thread (`asyncio.to_thread`). FastMCP would otherwise run a sync
tool on the loop itself, so one slow engine call would stall every request, including the `busy` answer. The plain
sync tools (`TOOLS`) keep the same names and signatures for direct Python callers and the tests.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SIB_RELEASE_MCP_TOKEN` | (required) | Bearer token, at least 24 characters from `A-Z a-z 0-9 . _ ~ -`. The server refuses to start without it. |
| `SIB_RELEASE_BIND` | `127.0.0.1` | An IP literal: IPv4, or IPv6 (for example `fd7a:115c:a1e0::1`, the Tailscale ULA form). Hostnames are refused. Every wildcard spelling is refused: `0.0.0.0`, `::`, `::0`, `0:0:0:0:0:0:0:0`, and the IPv4-mapped `::ffff:0.0.0.0` and `::ffff:0:0`. The check compares the address value, so it does not depend on the Python version. |
| `SIB_RELEASE_PORT` | `8851` | TCP port. |

An IPv6 bind is written in brackets in the Host and Origin allowlist (`[::1]:8851`, `http://[::1]:8851`), which is how
browsers and clients send it. Run it with `python3 -m scripts.mcp.sib_release_server` from the repository root.

Auth: the bearer header must be exactly `Authorization: Bearer <token>`, present once. Anything else gets `401` with a
fixed body that contains no token and no hint of the expected value. The comparison uses `hmac.compare_digest`.

Egress: every returned string passes a tree walker that removes the server token, any `Bearer` value, and anything the
release redact rules recognise. A new field added to a result is covered without any change to the walker.

## Running it on the Mac

- Keep the token out of the launchd plist. A plist is readable by anyone who can read the user's LaunchAgents folder.
  Put the token in a `0600` file outside the repository, and have a small wrapper export it before starting the server.
- The Mac must stay awake while Maggie may call it. A launchd job can run the server under
  `caffeinate -i -s` (prevent idle and system sleep). This is a recommendation; it was not run here.

## Rule: Maggie can never self-approve

No tool mints tokens, answers `go_*` items or edits grants. The approval surface (`answer`, `set`, `mark`, `retry`,
`advance --go`, `status --token`, and the grants directory) is not reachable through this server. The server enforces
this in three places: the tool list is exactly two names, `_assert_read_only` refuses any argv that is not a read, and
the argv builders take only a validated int and a fixed enum. Tests in `tests/test_sib_release_server.py` encode each
of these, one test per write word.

## Verified and not verified

Verified here, with fakes only: the tool surface, argv shape under fuzzing, the read guard for each write word, the
environment allowlist, `shell=False`, stdin closed, the output and concurrency limits, failure shapes, the no-stale-pass
rule, the `go_*` rule, link and message reduction, the egress walker, IPv4 and IPv6 allowlists, bearer auth with a fake
ASGI app, and state immutability in a fake run.

Verified with `mcp` 1.30.0 in a throwaway venv (`mcp<2`: the 2.x series removed `FastMCP`, which the codebase's
carousel server uses): the FastMCP registration, the bearer-gated HTTP app through the starlette test client, the
event-loop test (three slow calls, the third answered `busy` at once), and the strict argument schema (`True`, `46.0`
and `"46"` refused). Under the system Python, where `mcp` is not
installed, those four tests are skipped (the registration, the transport, the event loop, and the argument coercion).

Not verified:

- `mcp` 2.x. The codebase's API is the 1.x `FastMCP`; a move to 2.x would need a port.
- A live HTTP server bound to a Tailscale address, and a client on the other end of it.
- The engine's real `status --json` and `intake --json` output beyond the fake shapes in the tests.
- The launchd and caffeinate setup.
- The engine's own read-only property: `status` and `intake` were read as code, not run against an episode.
