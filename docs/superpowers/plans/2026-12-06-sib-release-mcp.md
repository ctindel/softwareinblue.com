# SIB release MCP server (PR 1 of 8: core)

`scripts/mcp/sib_release_server.py` is a Mac-side MCP server that lets Maggie, a container agent, read the state of a
SIB episode release. It is read-only by construction. The release engine's approval surface is out of reach: the
server never builds an argv for it.

## Tools (exactly two)

| Tool | Arguments | Built from | Returns |
|---|---|---|---|
| `release_status` | `episode: int` (0..999) | `status N --json`, `intake N --scope release --json` | `{episode, steps: [{name, status, link}], needs_user: [key], wake_in, exit}` |
| `release_intake` | `episode: int`, `scope: "release" \| "clips" \| "all"` (default `all`) | `intake N --scope S --json` (`all` runs `clips`, which already includes every release item) | `{rows: [{key, state}]}` |

- `state` is `ok`, `missing`, `invalid` or `task`. A `go_*` row carries only its key and state. Its preview, suggested
  value and error are never returned.
- `exit` follows the `advance` vocabulary: `1` a step failed, `5` needs the user, `4` blocked, `0` all done, `3` not
  finished (see `wake_in`). `wake_in` is the smallest number of seconds until a waiting step is due, never negative.
- `link` is the first `https://` URL in a step's message, or `null`.

## Failures are shapes, never data

Any failure returns `{status, broken_link, since, retry_after_s}` and nothing else:

| `status` | When | `broken_link` | `retry_after_s` |
|---|---|---|---|
| `busy` | the release CLI exits 3 (the episode's state lock is held) | `null` | 60 |
| `unreachable` | the CLI timed out (60 s), or the Mac could not start it | `engine` or `mac_server` | 60 |
| `error` | the CLI refused or failed, its JSON is malformed or inconsistent, or the input was invalid | `null` for invalid input; `engine`, or `auth` when the grants store is unusable | `null` |

`since` is when this call observed the failure. The server keeps no cache, so a failure can never replay an earlier
pass. `tailscale` is a `broken_link` value that the caller reports when it cannot reach this address; the server
itself never returns it.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SIB_RELEASE_MCP_TOKEN` | (required) | Bearer token, at least 24 characters from `A-Z a-z 0-9 . _ ~ -`. The server refuses to start without it. |
| `SIB_RELEASE_BIND` | `127.0.0.1` | An IP literal. Set it to the Mac's Tailscale IP so the container can reach it. Hostnames are refused. |
| `SIB_RELEASE_PORT` | `8851` | TCP port. |

Run it with `python3 -m scripts.mcp.sib_release_server` from the repository root. Only the token is required.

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
of these.

## Verified and not verified

Verified here: the tool surface, argv shape under fuzzing, environment allowlist, `shell=False`, stdin closed, failure
shapes, the no-stale-pass rule, the `go_*` rule, the egress walker, bearer auth with a fake ASGI app, and state
immutability in a fake run.

Not verified: the real `mcp` package registration and transport (the `mcp` package is not installed in this
environment, so those two tests are skipped); the engine's real `status --json` and `intake --json` output beyond the
fake shapes in the tests; whether FastMCP's pydantic layer coerces a string episode before it reaches the function
(the function rejects it, but the framework may convert it first); and the launchd and caffeinate setup.
