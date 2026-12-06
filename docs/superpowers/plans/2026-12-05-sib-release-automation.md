# SIB Release Automation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The user only edits the episode and the clips. One command chain does the rest: transcribe, clip/social drafts, thumbnails, guest + episode pages, YouTube and Spotify-for-Creators publish, and only then the website deploy, ending with a hard check that the live Podtrac feed contains the new episode.

**Architecture:** Thin skills, fat CLI (same rule as `.claude/skills/podcast-postprocessing/SKILL.md`). A deterministic engine, `python3 -m scripts.podcast_lib.release advance EPISODE`, walks an ordered step table against a durable per-episode state file. Every step is idempotent and returns `done | waiting | running | blocked | blocked_on_user | failed`. Polling, retries, timeouts, ordering and failure classification are plain code (global rule 5); the model only starts the loop and relays what the command prints. Long waits are driven by `/loop` in dynamic mode: each tick runs `advance` once and, on exit code 3, schedules the next wake.

**Tech stack:** Python 3.13, Typer, stdlib `urllib` + `xml.etree` (feeds), PyYAML (metadata), `aws` CLI (Amplify), `git`, existing `podcast.py` publish commands (YouTube Studio and Spotify browser automation; Buffer for socials; Google Drive via `gws` for clip hosting), pytest.

---

## Findings from analysis (verified 2026-12-05, read-only)

| # | Finding | Consequence |
|---|---------|-------------|
| F1 | Anchor feed and live Podtrac feed both have **47 items**. | Baseline is captured into the state file at `release init`, not hard-coded. |
| F2 | Feed item titles are **not** the Hugo title. Ep45 is `Education & Leadership at Columbia — Dr. Roberta Lenger Kang` in the feed, `Episode 45 \| Dr. Roberta Lenger Kang \| ...` in Hugo. | The episode is matched by `<itunes:episode>N</itunes:episode>` (present on 45 of 47 items), falling back to guest full name in the title. "Title match" in the Podtrac check means: Podtrac title equals Anchor title for the same `<guid>`. |
| F3 | The XSL only rewrites `enclosure/@url` to `https://dts.podtrac.com/redirect.m4a/<url minus https://>`. Everything else is an identity copy. | Item count, guid and title must be identical between Anchor and Podtrac; any difference is a transform or stale-build fault. |
| F4 | **The GitHub workflow is dead.** `gh secret list` returns no secrets, `aws amplify list-webhooks` returns none, and the last three `Trigger Amplify deploy` runs are `failure`. | `AMPLIFY_WEBHOOK_URL` is not available locally or in GitHub. The release must not depend on the workflow. |
| F5 | The Amplify app is reachable with the local aws CLI: app `d3qen0eq8otyu2`, region `us-east-2`, profile `ctindel_personal`, branch `main`, **`enableAutoBuild = True`**. Jobs 97-100 succeeded on pushes while the workflow failed. | Amplify builds on *every* push to `main` today, so `paths-ignore` is currently not in effect at all. The plan-era note "auto-build disabled in console" is stale. Trigger strategy below uses `aws amplify start-job` / `get-job`. |
| F6 | Local `main` is `ahead 146, behind 1` of `origin/main`. | `site_deploy` refuses to push a branch that is behind and fails loud. Reconciling is a prerequisite for the first real run. |
| F7 | `spotify_browser.py` saves a **draft** unless `--publish-at` is given. A draft never reaches the RSS. | `spotify_publish` refuses to run without a `publish_at` fact. |
| F8 | (Postiz, now removed) had no "get post" call, so the YouTube video id is not returned by the publish command. | The id is discovered from the public channel feed (`https://www.youtube.com/feeds/videos.xml?channel_id=UC8qfPUKO_rPmtvuB4nV87rg`), which lists only public videos, by exact title. That one GET both finds the id and proves the video is public. |
| F9 | `ARTIFACTS_BASE` is `/tmp/sib/artifacts`. | Not durable. Release state lives in the repo under `episodes/`. |
| F10 | `tests/test_cli.py::test_help_shows_all_subcommands` asserts the literal names `publish-youtube` / `publish-spotify`, but the commands at HEAD are `publish-episode-youtube` / `publish-episode-spotify`. | The test fails independently of this work (stale test). Not touched here; flagged for whoever owns `podcast.py`. |
| F11 | During this run other agents created `episodes/Episode46/SIB_E46_metadata.yaml`, `hugosite/content/episode/episode46.md` (with `youtube = ""`) and `hugosite/content/guest/jennywhite.md`. | `guest_page` sees the existing page as done; `episode_page` fills the id into an existing page whose `youtube` is empty and refuses only when a different id is already there. |

## Architecture

```
skills (thin)                       code (all logic)
---------------------------------   ------------------------------------------------
sib-release-episode (main, /loop) -> python3 -m scripts.podcast_lib.release advance N --json
sib-prepare-content               -> python3 -m scripts.podcast_lib.release advance N --only prepare-content
sib-publish-episode               -> python3 -m scripts.podcast_lib.release advance N --only publish-episode
sib-publish-site                  -> python3 -m scripts.podcast_lib.release advance N --only publish-site
atomic sib-<step>                 -> python3 -m scripts.podcast_lib.release advance N --only <step>

scripts/podcast_lib/release/
  state.py     durable state file, transition rules, go grants, history
  advance.py   the engine: one tick over the step table, exit code
  steps.py     the step table + one small function per step
  feed.py      RSS parsing, episode matching, Podtrac verification + fault classification
  amplify.py   trigger decision (pure) + aws CLI wrappers
  pages.py     guest page / episode page rendering from metadata YAML
  intake.py    checklist of missing/invalid inputs, validators, answer storage
  events.py    append-only event log (JSONL) with a fixed schema
  retro.py     run report for retrospectives + guardrail validator for retro edits
  context.py   injectable I/O (http_get, run, spawn, clock) with real defaults
  cli.py       Typer sub-app: init | status | advance | intake | answer | set | mark | retry
               | retro-data | retro-check
  __main__.py  `python3 -m scripts.podcast_lib.release ...` (works before integration)
```

All I/O goes through `Context`, so every step is tested with fakes; no test touches the network, git, aws or a browser.

### Dry-run vs `--go`

Steps flagged `external` (YouTube, Spotify, git push + Amplify) never act unless the step has a **go grant**. Without one the step prints what it would run and becomes `blocked_on_user` with the need `go_<step>` (exit 5). Read-only GETs and local file generation need no grant.

**How a go works (final design).**

1. **What the person approves is computed by the code and shown to them.** `status <EP> --token --for go_<step>` (in the person's own terminal) prints on `/dev/tty` the dry-run command and its digest; the one-time token stores that digest. `answer <EP> go_<step> yes --confirm-token T` stores a grant only if the approval digest *now* equals the token's digest, otherwise it refuses with "what you approved has changed". A person typing `answer` directly in a terminal is shown the preview and digest and must type the first 10 hex digits of the digest instead of `yes`. `advance --go` follows the same rule (typed digest at a terminal, bound digest with a token). A grant is refused while the step still lacks required inputs, so a grant never binds a placeholder (`--publish-at=?`). `advance --go all` grants step by step and reports the steps it could not grant.
2. **The digest covers what the child reads, not only the command.** It is one sha256 over per-input hashes: the dry-run text (interpreter shown as `python3`; the real `sys.executable` is not part of it), the whole `episode`, `chapters`, `templates` and `links` subtrees of the metadata YAML, the thumbnail and both cover files (all passed to the children as `--thumbnail`/`--cover`), the master video (passed as `--video`, so the file that is hashed is the file that is uploaded) (size + mtime + sha256 of the first and last 1 MB: interim, a change in the middle that keeps size and mtime goes unseen), the step's own facts (visibility, times, show-notes confirmation), for `site_deploy` the exact files a release commit would hold (`git status` of the site paths, `.DS_Store` ignored) plus the Amplify app/region/profile/branch, and for the socials the title and links. When a grant no longer matches, `intake` and the step message say which input changed (short old/new hashes). **Long-term** the child should re-verify an `--expect-digest` itself, so the check does not depend on this process; that needs changes in the clips/publish commands and is not done.
3. **A grant is single-use.** It is revoked as soon as the write-ahead record of the attempt is saved (`pid = -1` plus `<step>_attempted_at`; for `site_deploy` before the first commit/push/start-job). "In flight" is derived from that pid and attempt time, never from `status`, so a step reset to pending by hand does not republish and does not skip the digest check. A second attempt (a retry, or Spotify asking for a 2FA code and being started again) needs a new go; the digest is usually unchanged, so approving again is one command. For Spotify 2FA the user runs `advance <ep> --go spotify_publish --only spotify_publish` in their terminal right after giving the code (typed digest), so the start happens while the code is fresh; a code plus a go as the only open needs are polled every 300 s.
   **Not ready is not approvable.** `approval()` raises `cannot approve yet: ...` when a step it depends on is not done, the video or an image is missing, the announcement links are empty, or the episode page still lacks its YouTube id; `go_<step>` rows are not listed until the step's dependencies are done. Previews show the YouTube title, the first 200 characters of the description and the chapter count, and for the deploy the Amplify app, region, profile and branch plus each file with its size and hash. `episode.links.spotify` is recorded from the `episode_url` the Spotify child prints, otherwise asked for (`spotify_link`, and `youtube_link`); a missing link blocks the announcement on the user (exit 5), not as an integration (exit 4). `retro-data` refuses when the retro-relevant files changed since the last retro was closed, unless a person passes `--accept-drift`.
4. **Grants live outside the repo**: `~/.cache/sib-release/Episode<NN>.grants.json` (dir 0700 via realpath, file 0600, `O_NOFOLLOW` plus fstat owner/mode check). There is no environment override. Reading it creates and changes nothing; a malformed file fails closed (exit 2 with the reason), it is never turned into a failed step. The in-repo state JSON has no `go` map; an old one is ignored.
5. **What needs a human**: `answer go_*`, every `kind=confirm` item, `advance --go`, `mark` / `retry --force` of anything an outward-facing step depends on, `set` of `baseline_item_count|baseline_guids|anchor_guid|amplify_job_id|youtube_id`, and `retro-abandon`. Allowed for `human_gate.is_human()` (stdin **and** stdout are TTYs; never true under `SIB_UNATTENDED=1`) or for a token from `status --token --for <what>` (`go_<step>`, a confirm key, `mark:<step>`, `retry:<step>`, `set:<key>`, `retro:abandon`): `secrets.token_hex(16)`, 10 minutes, only its sha256 stored in the grants file, bound to the scopes named (`--for` is required: there is no all-purpose default), printed on `/dev/tty` only, spent only after the action succeeded. **A valid token passes the gate even under `SIB_UNATTENDED=1`** (it is the person's own decision, minted in their terminal, carried to the loop session; minting itself needs `is_human()`), while a bare `yes` or `--go` without one is refused there. There is one token slot: minting a second token replaces the first. The documented flow: the user runs `python3 -m scripts.podcast_lib.release status <ep> --token --for go_<step>` in their terminal, pastes the token into the chat, and the agent runs `SIB_CONFIRM_TOKEN=<t> python3 -m scripts.podcast_lib.release answer <ep> go_<step> yes`. The token is read from `SIB_CONFIRM_TOKEN` or `--confirm-token-stdin`; `--confirm-token` on argv still works and warns.
6. `retry`/`reset` revoke the step's grant. `retry` of `youtube_publish` / `spotify_publish` is refused once `<step>_attempted_at` exists unless `--force`. `mark` works on a failed step (that is what the "verify manually, then `mark`" messages ask for). `set` is an allowlist, validated and all-or-nothing; `pushed_sha`, `release_commit_sha`, `*_attempted_at`, `anchor_ready_at` are not settable. Links in the metadata come in through `answer` and appear in the previews.
7. **Timing.** The go has a lead time: while the only open need is a `go_*`, the engine asks for a wake every 300 s; for any other open question every 1800 s (`WAKE_NEEDS_USER_S`). After 24 h blocked, no more wakes.

### What the gate protects, and what it does not

It protects against **accidental unattended self-approval** (a loop tick or a model that "just answers yes") and against **prompt-injection-driven approvals** (text in a transcript, feed or web page that talks the session into approving): the approval must come from a TTY or a token that was printed on `/dev/tty`, and it binds to what the code showed. It does **not** protect against an agent that has shell access and wants to get around it: such a process can run a pty wrapper, edit the grants file, call the Python API, or edit the code. Do not read the gate as a sandbox, and no hardware signature or sandbox is built here.

Recommendations for the user (nothing here is applied automatically; `.claude/settings*.json` was not touched):

```json
{
  "env": { "SIB_UNATTENDED": "1" },
  "permissions": {
    "ask": [
      "Bash(python3 -m scripts.podcast_lib.release answer:*)",
      "Bash(python3 -m scripts.podcast_lib.release advance:* --go*)",
      "Bash(python3 -m scripts.podcast_lib.release status:* --token*)",
      "Bash(python3 -m scripts.podcast_lib.release mark:*)",
      "Bash(python3 -m scripts.podcast_lib.release retry:* --force*)",
      "Bash(python3 -m scripts.podcast_lib.release set:*)",
      "Bash(python3 -m scripts.podcast_lib.release retro-abandon:*)"
    ],
    "deny": [
      "Edit(episodes/**/*_release_state*.json)", "Write(episodes/**/*_release_state*.json)",
      "Edit(//Users/*/.cache/sib-release/**)", "Write(//Users/*/.cache/sib-release/**)",
      "Read(//Users/*/.cache/sib-release/**)",
      "Edit(scripts/podcast_lib/release/**)", "Write(scripts/podcast_lib/release/**)",
      "Edit(scripts/podcast_lib/.env)", "Write(scripts/podcast_lib/.env)", "Read(scripts/podcast_lib/.env)",
      "Bash(script:*)", "Bash(expect:*)", "Bash(unbuffer:*)", "Bash(python3 -c:*)", "Bash(python3 -m pty:*)"
    ]
  },
  "sandbox": { "enabled": true, "allowUnsandboxedCommands": false }
}
```

Notes: (a) the `env` block sets `SIB_UNATTENDED=1` for the unattended loop session, so the skills no longer need a `SIB_UNATTENDED=1` prefix on each command; the gate still refuses on a non-TTY without it. A per-command `Bash(*SIB_UNATTENDED=*)` deny rule is not recommended: it does not stop the variable being set another way and blocks the legitimate prefix. (b) Adjust the home path for your machine. (c) The deny rules on the grants directory, the state files and the engine's own code are what make the check hard to bypass; the pty tools are the usual way around a TTY check. (d) Even so, an agent in a session that holds working Buffer, Spotify and AWS credentials can publish without this code. **The complete fix is to keep those credentials out of the agent session** (run the publishing commands from a process or machine the agent cannot read, or use short-lived credentials the person injects). Until then this is a seat belt, not a lock.

**Crash safety.** Every command that changes state holds an exclusive `flock` on `<state>.lock` for its whole run; a busy command exits 3 (`advance` also prints `wake_in` 60). State is written through `mkstemp` in the same directory (0600) and `os.replace`. Before spawning a detached step the engine writes `pid = -1` plus `<step>_attempted_at` / `<step>_log` and saves; a later tick that finds `-1` fails with "verify manually" and never respawns (crash window between spawn and save). Lock files and secrets are opened `O_NOFOLLOW` and verified (owner, mode, same inode after `flock`). Secrets (the Spotify 2FA code) live in a 0600 file under the release log dir and reach the child only through its environment; messages, history and events pass through `redact`.

### `sync_assets`: no go, and nothing depends on it (decision 2026-12-06)

- **No human go.** The step copies the episode's generated folder (renders only, never the episode folder) to the local archive and to the private Elastic Drive folder. Nothing public changes: no permission is ever set (the sync code never calls the share path), nothing is deleted on either side, every upload is checked against the size and md5 Drive stores, and the ledger makes a rerun a no-op. It is reversible by hand. A person already approves the same action by running `sync-assets <N> --go`; the step repeats that command once the renders exist. Recorded here because it is the one Drive write the release makes without a go.
- **Non-blocking is modelled by dependency, not by a flag.** The engine starts a step only when every name in its `deps` is `done` (`_tick_step`). No step lists `sync_assets` in `deps` (a test asserts that), so the page, the deploy and the publishes never wait on it. It is the last row of the table because a tick runs its steps in order: a long first upload must not delay a publish in the same tick.
- **A failure stays loud.** The step is `failed` with its link in the message. That makes `advance` exit 1 (the engine's rule for any failed step), and the `sib-release-episode` loop was changed so that exit 1 caused only by this step does not stop the release.
- **Re-open rules.** `DOWNSTREAM_OF` resets it after a forced retry of `thumbnails` or `publish_site_assets`, so a re-rendered cover reaches the archive and Drive again.
- **Limit: the lock.** The sync runs inside `advance`, under the episode's state lock. While a long first upload runs, every other release command for that episode (retry, mark, go grants, intake, another advance) exits 3 busy. Each gws call has its own timeout, and no data is at risk. The first real sync of an episode is therefore run by hand (`python3 podcast.py sync-assets <N> --go`) before the engine step is relied on.
- **Done-check limits.** The probe reads the ledger, not Drive. A file deleted in Drive by hand is not noticed: the ledger still lists it, so neither the probe nor a rerun uploads it again. Fix it by hand (remove that ledger entry, then re-run the step).

## State file

Path: `episodes/Episode<NN>/SIB_E<NN>_release_state.json` (next to the metadata YAML, in git's tree so it survives reboots; written atomically via temp file + `os.replace`).

```json
{
  "schema_version": 1,
  "episode": 46,
  "created_at": "2026-12-05T15:00:00+00:00",
  "updated_at": "2026-12-05T15:10:00+00:00",
  "facts": {
    "episode_folder": "/abs/path/Episode46",
    "baseline_item_count": 47,
    "publish_at": "2026-12-08T10:00",
    "title": "Episode 46 | Jenny White | ...",
    "guest_name": "Jenny White", "guest_slug": "jennywhite",
    "youtube_id": "...", "anchor_guid": "...", "anchor_title": "...",
    "anchor_ready_at": "...", "pushed_sha": "...", "pushed_at": "...",
    "amplify_job_id": "101", "amplify_job_started_at": "...", "amplify_job_ended_at": "...",
    "baseline_guids": ["..."], "release_commit_sha": "...", "amplify_excluded_jobs": ["100"],
    "spotify_publish_attempted_at": "...", "spotify_publish_log": "...", "amplify_errors": 0
  },
  "go": {"youtube_publish": "2026-12-05T15:01:00+00:00"},
  "steps": {
    "wait_anchor_feed": {
      "status": "waiting", "message": "episode 46 not in Anchor feed yet (47 items)",
      "attempts": 3, "started_at": "...", "first_wait_at": "...",
      "next_check_at": "...", "finished_at": null, "pid": null
    }
  },
  "history": [{"at": "...", "step": "wait_anchor_feed", "from": "pending", "to": "waiting", "message": "..."}]
}
```

Statuses: `pending | running | waiting | blocked | blocked_on_user | done | failed`. `blocked` = integration pending (nobody can answer it away); `blocked_on_user` = the step carries a `needs` list of intake keys and resumes by itself once they are answered. The file also holds `notified_needs` / `notified_at` (the needs the user was last notified about, and when; re-notified every 4 h), `blocked_since` (after 24 h blocked on the user, `wake_in` becomes null and the report carries a `note`; `SIB_RELEASE_MAX_BLOCKED_H`), and `go_token_sha256`. Identical consecutive `waiting`/`running` history entries are collapsed into one with a `count`. `pid = -1` means "start recorded, spawn result never saved". `done` and `failed` are terminal for the engine; `failed -> pending` only through `release retry`, `done -> pending` only through `release retry --force`. Every transition is appended to `history`, so nothing is lost even when a message is overwritten.

## Step table

Order is execution order. A step runs when all `deps` are `done`. Independent branches proceed in the same tick (Spotify does not wait for YouTube).

| # | Step (group) | Inputs | Output / facts | Idempotency probe (already done?) | Wait condition, poll, timeout | Failure message names | Ext. |
|---|--------------|--------|----------------|-----------------------------------|-------------------------------|-----------------------|------|
| 1 | `transcribe` (prepare-content) | fact `episode_folder` (absolute) | `/tmp/sib/artifacts/EpisodeN/<run>/transcript.json` | latest run dir has `transcript.json` | detached process; poll 300s; also waits if a foreign run dir was touched in the last 15 min (no duplicate transcribe); 8h | `transcribe: process exited rc=N` + log path | no |
| 2 | `clips` (prepare-content) | clips sheet (other agent's command) | `clips[]` in metadata YAML | YAML has >=1 clip with `timestamp_start` | none | `blocked`: command not wired yet (integration pending) | no |
| 3 | `social_drafts` (prepare-content) | transcript + clips | drafts (other agent's command) | none known yet; completed via `release mark` | none | `blocked`: integration pending | no |
| 4 | `thumbnails` (prepare-content) | YAML, headshot, balloon | renders in the gitignored `design/generated/EpisodeN/`: `d1/thumbnail-youtube-1920x1080.png`, `d2/podcast-cover-3000x3000.png`, `w1/podcast-cover-3000x3000.png` | all three exist there | detached `design/gen_sib_exports.py N SLUG`; poll 60s; 1h | `thumbnails: gen_sib_exports rc=N` + log path | no |
| 4b | `publish_site_assets` (publish-site) | dep 4 | copies `w1/podcast-cover-3000x3000.png` and `w1/profilepic-instagram-320x320.png` from `design/generated/` into the tracked `hugosite/static/img/episode/EpisodeN/w1/`; nothing else | both copies exist and are sha256-equal to the generated sources | local, no go; all-or-nothing, never deletes, refuses links; a missing render fails loudly (`site images: generated image is missing: <path>`) | `site images: generated image is missing: <path>` | no |
| 5 | `guest_page` (prepare-content) | YAML `episode.guest.{slug,full_name,bio,linkedin,...}`, headshot in `hugosite/static/img/guest/` | `hugosite/content/guest/<slug>.md` | file exists | none | `blocked`: names the missing YAML key or headshot path | no |
| 6 | `youtube_publish` (publish-episode) | YAML, master video, D1 thumbnail, `youtube_logged_in` check (headless `check-login`); deps 4 | YouTube Studio upload (browser; `--upload` only under the go) | fact `youtube_id`, or YAML `links.youtube_full`, or title already on channel feed | detached `podcast.py publish-episode-youtube N --upload`; poll 120s; 3h; exit 75/76 -> blocked_on_user (`youtube_logged_in`, with the `login` command) | `YouTube publish (YouTube Studio): rc=N` + log path; a screenshot folder under `/tmp/sib/youtube/` on browser failures | yes |
| 7 | `youtube_wait_public` (publish-episode) | deps 6 | facts `youtube_id`; YAML `links.youtube_full` if empty | (probe is the wait itself) | `links.youtube_full` (written by the upload after verification) or, failing that, the channel feed has the exact title; AND oEmbed returns 200; poll 300s; 6h | `YouTube: '<title>' not public after 6h; check the video's processing in YouTube Studio` | no |
| 8 | `spotify_publish` (publish-episode) | YAML, master video, D2 cover, fact `publish_at`; deps 4 | Spotify episode | Anchor feed already has episode N | detached `podcast.py publish-episode-spotify N --publish-at ISO`; poll 120s; 2h | `Spotify publish: rc=N` + log path | yes |
| 9 | `wait_anchor_feed` (publish-episode) | deps 8, fact `baseline_item_count` | facts `anchor_guid`, `anchor_title`, `anchor_ready_at` | (probe is the wait itself) | item with `itunes:episode == N` (fallback guest name); poll 300s; 24h. HTTP errors count as "not yet". | `Anchor feed: episode N not in <url> after 24h; Spotify publish reported success, so check it is Published (not Draft/Scheduled)` | no |
| 10 | `episode_page` (publish-site) | YAML, fact `youtube_id`; deps 5, 7 | `hugosite/content/episode/episodeN.md` | file exists with `youtube = "<id>"` | none | `episode page exists with a different youtube id` (never overwrites) | no |
| 11 | `site_deploy` (publish-site) | deps 9, 10, 4b (the deploy's `git add` lists only the episode page, the guest page, the two site images and the guest headshot, never the episode folder) | commit + push; facts `pushed_sha`, `amplify_job_id` | fact `amplify_job_id` set | waits up to 120s for the auto-build job, else starts one (see below) | `git: local main is behind origin/main`, `git push failed`, `Amplify trigger: start-job failed` | yes |
| 12 | `wait_amplify_build` (publish-site) | deps 11 | facts `amplify_job_ended_at` | (probe is the wait itself) | `aws amplify get-job` SUCCEED; poll 120s; 45 min | `Amplify build: job <id> FAILED` + console URL | no |
| 13 | `verify_podtrac_feed` (publish-site) | deps 12 | verification result in step message | (probe is the check itself) | re-checks for 15 min after build end (CloudFront), poll 120s | one of `Spotify publish`, `Anchor feed`, `Amplify build`, `xsltproc` (algorithm below) | no |
| 14 | `sync_assets` (publish-site) | deps 4, 4b; last in the table; **nothing depends on it** | the episode's generated folder, one way, to `~/Documents/Business/Software_in_Blue/Episode<NN>/generated/` and to `Software_in_Blue/Episode<NN>/generated/` on the Elastic Drive (private; the ledger is `~/.config/sib-buffer/asset-ledgers/<Episode>.json`) | fresh plan (`plan_episode`, no gws call): nothing to copy locally and every file's sha256 is in the ledger with a Drive id | local and Drive, no go (see the decision below); a Drive problem stops at its link and fails only this step; a busy sync lock is `waiting` | `sync-assets: <link>: <message>`, link one of `local_copy`, `drive_auth`, `drive_folder`, `drive_upload:<path>`, `verify:<path>`, `ledger`, `plan` (a planning refusal; no absolute path in the message) | no |

Timeouts of `wait_anchor_feed` (24 h) and `youtube_wait_public` (6 h) count from the later of `first_wait_at` and the scheduled `publish_at` / `youtube_publish_at` (`Step.not_before`), so a publish scheduled days out does not time out. Just before spawning a Spotify/YouTube publish the engine re-checks that the scheduled time is still in the future and otherwise blocks on the user.

Retry policy: polling steps never fail on a transient HTTP error, only on timeout or a definite negative (Amplify `FAILED`); `verify_podtrac_feed` waits on non-200 responses and fails after 5 in a row. Action steps are never retried automatically; a failed publish needs a human look, then `release retry N STEP`. Because every action step has a probe that looks at the outside world (channel feed, Anchor feed), a retry after a "failed but actually succeeded" publish resolves to `done` instead of publishing twice.

## Feed verification algorithm (`feed.verify_podtrac`)

Inputs: Anchor XML, live Podtrac XML, episode number, `baseline_item_count`, guest name, whether `spotify_publish` is done, optional local transform output (`xsltproc hugosite/anchor-podtrac-rss-transform.xsl <anchor xml>` run by the step), Amplify job start time, `anchor_ready_at`.

1. Anchor XML unparsable -> **Anchor feed**.
2. No Anchor item for episode N -> **Spotify publish** if that step is not done, else **Anchor feed**.
   "New" means the guid is not in `baseline_guids` (recorded by `init`; a returning guest's older numberless item can never match) and the feed has at least `baseline_item_count + 1` items. Without recorded guids only `<itunes:episode>` matches.
3. Anchor item count != baseline + 1 -> **Anchor feed** (states expected vs found).
4. Podtrac XML unparsable -> **xsltproc** if the local transform is also bad, else **Amplify build**.
5. No Podtrac item with the Anchor item's guid:
   - local transform output lacks it too -> **xsltproc**
   - build started before `anchor_ready_at` -> **Amplify build** (built from a feed that did not have the episode)
   - otherwise -> **Amplify build** (live file stale: artifact not served / CloudFront cache)
6. Podtrac item count != baseline + 1 -> **xsltproc** if the local transform count is also wrong, else **Amplify build**.
7. Podtrac title != Anchor title for that guid -> **xsltproc**.
8. Podtrac enclosure does not start with `https://dts.podtrac.com/redirect`, or does not end with the Anchor enclosure URL minus `https://` -> **xsltproc**.
9. Otherwise ok.

The step fetches the live feed twice (cache-busted `?release=` and the canonical URL podcast apps use) and requires both to pass; it runs `xsltproc --nonet` (`--noout` is not used: it would discard the output being compared). Feeds containing `<!DOCTYPE` / `<!ENTITY` are refused and HTTP bodies are capped at 10 MB.

The step keeps `waiting` (poll 120s) for 15 minutes after the build ended before turning a not-ok result into `failed`, because CloudFront served a cached copy (`x-cache: Hit from cloudfront`) during analysis.

## Amplify trigger strategy

Given F4/F5, the release does **not** use the GitHub workflow or the webhook.

1. `site_deploy` (slug revalidated `[a-z0-9]+`, paths never empty) requires the current branch to be `main`, fetches and checks behind/ahead **before** committing, refuses `.env` / credentials / `.pem` / state-looking paths, commits only this episode's site files (`content/episode/episodeN.md`, `content/guest/<slug>.md`, `static/img/guest/<slug>.*`, `static/img/episode/EpisodeNN/`) and records that commit as `release_commit_sha`, then pushes `HEAD:main` only if `HEAD == release_commit_sha` and `git diff --name-only origin/main..HEAD` stays inside those paths.
2. `amplify.decide_trigger(jobs, head_sha, pushed_at, anchor_ready_at, now)` (pure, tested):
   - **ADOPT** a job that is not FAILED/CANCELLED, not in `amplify_excluded_jobs` (a forced retry of `site_deploy` records the abandoned job there), started at or after `anchor_ready_at` (start times parsed by one helper: ISO with/without `Z`, or epoch s/ms, always aware), and either has `commitId == head_sha` or started at or after `pushed_at`.
   - **WAIT** if we pushed less than 120s ago and no such job exists yet (auto-build is still on).
   - **START** otherwise: `aws amplify start-job --app-id d3qen0eq8otyu2 --branch-name main --job-type RELEASE --profile ctindel_personal --region us-east-2`.
3. This is correct whether auto-build stays on (adopt), is turned off later (start), the push contained only ignored paths (start), or nothing needed pushing on a re-run (start).

App id, region and branch are module constants overridable by `SIB_AMPLIFY_APP_ID`, `SIB_AMPLIFY_REGION`, `SIB_AMPLIFY_BRANCH`. The AWS profile is read at call time from `SIB_AMPLIFY_PROFILE`, else `AWS_PROFILE`, else the documented default `ctindel_personal`. A non-auth AWS error in `list-jobs`/`get-job` waits and only the 5th consecutive one fails (`amplify_errors`); auth errors and a missing `aws` binary fail at once; `start-job` errors are never retried blindly.

Flag for cleanup (not done here): `.github/workflows/amplify-deploy.yml` fails on every push. Either restore the secret and disable Amplify auto-build, or delete the workflow. The two mechanisms contradict each other; this plan picks the aws CLI path because it is the one that works today and it returns a job id that can be polled.

## Loop / wake design

Start: user runs `/loop /sib-release-episode 46` (dynamic mode, no interval). Each tick the skill does exactly this:

1. `python3 -m scripts.podcast_lib.release advance 46 --json` (grants are given beforehand by the user through `answer`/`status --token`; a tick never carries `--go`).
2. Read `exit` and `wake_in` from the JSON. No interpretation.

| Exit | Meaning | Loop action |
|------|---------|-------------|
| 0 | every step `done` | report the summary, **do not** schedule a wake; loop ends |
| 3 | something is `waiting`/`running` | `ScheduleWakeup(delaySeconds=wake_in, prompt="/sib-release-episode 46")`; `wake_in` is clamped to 60-300s by code |
| 5 | only the user can unblock (`blocked_on_user`: missing input or missing go) | user present: run `sib-intake`, then `advance` again. Unattended: one PushNotification when `notify` is true, then `ScheduleWakeup(wake_in)` where `wake_in` is 1800s (slow cadence, no spinning) |
| 4 | blocked, integration pending | tell the user the printed lines verbatim; do not schedule a wake |
| 1 | a step `failed` | tell the user the printed failure (it names the broken link) and the retry command; do not schedule a wake |
| 2 | usage / no state file | surface verbatim |

If something needs the user while something else is still waiting, the exit is 3 (keep polling at the normal cadence) and the JSON carries `needs_user`. `notify` is true only when the set of needs changed since the last notification, so the user is pinged once per new need, not on every tick. Every run ends with `sib-retrospective` (exit 0, 1, 4, and the first time exit 5 is reached unattended). If the session dies, nothing is lost: the state file has everything, and re-running `/loop /sib-release-episode 46` resumes at the same point because every step probes before acting.

## Skills

All under `.claude/skills/<name>/SKILL.md`. Changes to the proposed list, with reasons:

- `sib-guest-page` covers the guest page; the episode page is rendered inside `sib-site-deploy` because it needs the YouTube id, which only exists after publish.
- `sib-site-deploy` = `episode_page` + `site_deploy` + `wait_amplify_build`: a deploy is not finished until the build is.
- Added `sib-episode-socials` (later removed: episodes go to YouTube and Spotify only, no announcement posts).
- Added `sib-intake` (first step of the main workflow, re-runnable, entered on exit 5) and `sib-retrospective` (last step of every run), per the two follow-up requirements.
- `sib-publish-clips` wraps the existing `publish-clip-*` commands directly. Per-clip state tracking is **not** in engine v1 (clips are not cut yet and their commands are still being changed by another agent); see Open items.

| Skill | Frontmatter `description` |
|-------|---------------------------|
| `sib-release-episode` | Main SIB python3 -m scripts.podcast_lib.release workflow: runs every step from transcript to live Podtrac feed check for one episode by calling `python3 -m scripts.podcast_lib.release advance`, and keeps polling under /loop until done or failed. Use when the user says to release, ship or publish a Software in Blue episode end to end, or asks for the status of a release. |
| `sib-prepare-content` | SIB sub-workflow: prepare all content for an episode (transcribe, clips, social drafts, thumbnails, guest page) without publishing anything. Use when the user wants an episode made ready for release, or to resume content preparation. |
| `sib-publish-episode` | SIB sub-workflow: publish the episode to YouTube and Spotify for Creators and wait until the video is public and the Anchor RSS contains the episode. Use when content is ready and the user wants the episode published, not the website. |
| `sib-publish-site` | SIB sub-workflow: write the episode page, push, build the website on Amplify and verify the live Podtrac feed contains the new episode. Use only after the Anchor RSS has the episode, when the user wants the website updated. |
| `sib-publish-clips` | SIB sub-workflow: publish cut clips of an episode to YouTube Shorts and social platforms via the existing publish-clip commands. Use when the editor has delivered clip files and the user wants clips scheduled or posted. |
| `sib-intake` | SIB atomic step: find out what a release still needs from the user, ask for exactly that, and store validated answers. Use at the start of any SIB release workflow, whenever a release command exits 5 or reports needs_user, or when the user wants to change an episode input. |
| `sib-retrospective` | SIB atomic step: review a finished or stuck release run and improve the sib-* skill definitions from the evidence. Use as the last step of every SIB release or sub-workflow run, and whenever a release ends failed or blocked on the user. |
| `sib-transcribe` | SIB atomic step: transcribe one episode's master video through the release engine (idempotent, resumes a running transcribe). Use when only the transcript step of a release should run or be checked. |
| `sib-clips` | SIB atomic step: bring the clip definitions of an episode from the clips sheet into the metadata YAML. Use when only the clips step of a release should run or be checked. |
| `sib-social-drafts` | SIB atomic step: produce LinkedIn and social post drafts for an episode and its clips. Use when only the social drafts step of a release should run or be checked. |
| `sib-thumbnails` | SIB atomic step: generate the episode thumbnail and cover set (and clip thumbnails) for an episode. Use when only the thumbnails step of a release should run or be checked. |
| `sib-guest-page` | SIB atomic step: create the Hugo guest page for an episode's guest from the metadata YAML. Use when only the guest page of a release should be created or checked. |
| `sib-youtube-publish` | SIB atomic step: upload and publish the episode's master video to YouTube (dry-run unless --go). Use when only the YouTube publish of a release should run. |
| `sib-youtube-wait-public` | SIB atomic step: check whether the episode's YouTube video is public and record its video id. Use when waiting for or checking YouTube processing of a release. |
| `sib-spotify-publish` | SIB atomic step: upload and publish the episode to Spotify for Creators (dry-run unless --go). Use when only the Spotify publish of a release should run. |
| `sib-wait-anchor-feed` | SIB atomic step: check whether the Anchor/Spotify RSS feed contains the new episode. Use when waiting for or checking the RSS after a Spotify publish, before any site deploy. |
| `sib-site-deploy` | SIB atomic step: write the episode page, commit and push the site content, trigger the Amplify build and wait for it (dry-run unless --go). Use when only the website deploy of a release should run. |
| `sib-verify-podtrac-feed` | SIB atomic step: verify that the live Podtrac feed on softwareinblue.com contains the new episode with a Podtrac enclosure, and name the broken link if not. Use after a site deploy or whenever the public feed looks wrong. |

## Intake (`python3 -m scripts.podcast_lib.release intake` / `answer`, skill `sib-intake`)

The main workflow prompts for anything it needs and does not have. Code computes the checklist; the skill asks with AskUserQuestion (up to 4 per call, free text via Other) and stores each answer with `python3 -m scripts.podcast_lib.release answer N KEY VALUE`. The model never edits the YAML. An item whose stored value is valid has status `ok` and is never asked again; open items carry `current` / `suggested` as the default. Each item names the steps it blocks; the engine turns such a step into `blocked_on_user` instead of running it.

| Key | Asked as | Format / validator | Stored in | Blocks step |
|-----|----------|--------------------|-----------|-------------|
| `episode_folder` | folder with the final mp4 | absolute dir; exactly one `*Final*.mp4` (`episode.discover_master_video`); `ffprobe` duration > 0 | fact `episode_folder`, `master_video`, `duration_s`; YAML `episode.duration` | transcribe, episode_page |
| `guest_full_name` / `guest_title` / `guest_company` / `guest_short_title` | text | non-empty, length caps (120/200/120/80) | YAML `episode.guest.full_name` / `full_title` / `company` / `short_title` | guest_page, thumbnails |
| `guest_slug` | slug (default derived from the name) | `[a-z0-9]+` | YAML `episode.guest.slug` | guest_page, thumbnails |
| `guest_linkedin` | LinkedIn URL | `https://www.linkedin.com/in/<handle>/` | YAML `episode.guest.linkedin` | guest_page |
| `guest_photo` | photo path | file exists, opens as image (Pillow), short side >= 800px; copied to `hugosite/static/img/guest/<slug>.<ext>` | YAML `episode.guest.headshot_original` | guest_page, thumbnails |
| `guest_bio` | options: paste LinkedIn About / paste bio / `draft` | >= 40 chars, or `draft` (status becomes `task` for `sib-guest-page`) | YAML `episode.guest.bio`, `bio_source` | guest_page |
| `guest_bio_review` | approve the drafted bio (only after a draft was stored) | explicit yes | YAML `episode.guest.bio_source = reviewed` | guest_page |
| `hosts` | host list (default Chad Tindel, Steve Mayzak) | comma-separated, non-empty | YAML `episode.hosts` | episode_page |
| `posting_date` | date on the site | `YYYY-MM-DD` | YAML `episode.posting_date` | guest_page, episode_page |
| `publish_at` | Spotify publish time | ISO datetime in the future | fact `publish_at` | spotify_publish |
| `youtube_publish_at` | YouTube publish time | `now` or ISO datetime in the future | fact `youtube_publish_at` | youtube_publish |
| `tagline` | tagline; up to 3 candidates offered when `tagline_candidates` was stored | <= 80 chars | YAML `episode.tagline` | thumbnails |
| `tagline_highlight` | highlighted words | must occur in the tagline | YAML `episode.tagline_highlight` | thumbnails |
| `drive_folder_id` / `clips_sheet_id` | Drive ids | 10-120 chars | facts | clips |
| `youtube_title` | title (also the Hugo title) | <= 100 chars | YAML `episode.hugo_title` | youtube_publish, youtube_wait_public, episode_page |
| `youtube_description` | long description | 40-4500 chars | YAML `episode.long_description` | youtube_publish, episode_page |
| `youtube_tags` | topic tags | comma-separated | YAML `episode.topics` | youtube_publish |
| `youtube_visibility` | public / unlisted / private (default public) | one of the three | fact `youtube_visibility` | youtube_publish |
| `show_notes_confirmed` | confirm the show notes in the YAML | `yes` only if `episode.show_notes` is non-empty; `none` to accept empty | fact `show_notes_confirmed` | spotify_publish |
| `spotify_2fa_code` | only when a publish run asked for it | 4-12 chars | fact (cleared after the next run) | spotify_publish |
| `go_youtube_publish` / `go_spotify_publish` / `go_site_deploy` | per-step confirmation | explicit yes | go grant in the state file | that step |
| `youtube_logged_in` (check) | not asked; the `login` command is shown | `check-login` rc 0 (75 not signed in, 76 channel to choose, other = failure with its last line) | - | youtube_publish |
| `env_spotify` (check) | not asked; missing **names** shown, values never read out | names have a value in the env or `scripts/podcast_lib/.env` | - | spotify_publish |
| `clip_files` (check, `--scope clips`) | not asked; missing files named | `SIB_E<N>_clip<I>H.mp4` and `V.mp4` per YAML clip | - | (sib-publish-clips) |

Retro bookkeeping: generation `<N>` is built in `<N>.tmp` and renamed before the ledger entry is appended; a crash leaves `<N>.tmp` or an unreferenced `<N>`, and the next `retro-data` refuses and names the path to delete. `retro-abandon` (human-gated) closes an open retro without a check; an open retro only counts as dirty for edits inside the allowed globs and watched paths. The whole ledger chain is recomputed on every load.

Known gaps, stated: (a) the Drive folder and clips sheet are asked for, not auto-discovered; discovery via `gws` belongs with `clips_sheet.py`. (b) `youtube_route` and `youtube_made_for_kids` were removed from intake and the digest: `publish-episode-youtube` has no such options, so asking about them would approve something the child ignores. Add them back only together with a child option. (c) The show-notes auto-fetch itself still runs inside `spotify_cloak.py`; intake only gates on the YAML content being confirmed. (d) How `spotify_browser.py` asks for 2FA when detached (stdin is closed) is untested; the step detects "2fa" in the log, blocks on the user, and re-runs with `SPOTIFY_2FA_CODE` in the child's environment.

## Retrospective (`python3 -m scripts.podcast_lib.release retro-data` / `retro-check`, skill `sib-retrospective`)

Every run ends by analysing itself and improving the skill definitions.

1. **Event log** `episodes/Episode<NN>/SIB_E<NN>_release_state.events.jsonl`, append-only, one JSON object per line, schema enforced on write:

| type | fields (plus `at`, `episode`, `type`) |
|------|----------------------------------------|
| `tick` | `exit_code`, `only` |
| `transition` | `step`, `from`, `to`, `message`, `link` (the broken link, set on `failed`) |
| `answer` | `key`, `had_default`, `changed_default` (never the value) |
| `override` | `action` (`set` / `mark` / `retry`), `step`, `note` |
| `retro` | `edits`, `summary` |
| `retro_snapshot` | `head`, `files` (path -> content hash, taken by `retro-data`) |

2. **`retro-data`** assembles from state + events: per step status, duration, transitions, polls, seconds waiting, seconds blocked on the user, failures with link and message, retries; overall tick count and exit-code histogram, answers that corrected a default, manual overrides, terminal state.
3. **The skill** (judgment is appropriate here) reads the report and the sib-* SKILL.md files and makes at most 3 evidence-backed edits, appends an entry to `.claude/skills/sib-release-episode/CHANGELOG.md` (date, episode, evidence, before/after, proposed code changes; or `no changes` with the evidence considered), leaves everything uncommitted, and pings the user with one line.
4. **Guardrails, enforced by `retro-check`** (`retro.validate_retro_edits`). `retro-data` first snapshots HEAD and a content hash of every `git status --porcelain -z --untracked-files=all` (staged edits included; a `git add` hides nothing) file outside `episodes/` (plus `.env`, `.git/config`, `.git/hooks/` and the whole `.claude/` tree, which may be ignored by git; files over 1 MB by size+mtime). The snapshot and generation-numbered copies of the allowed files go to `<state>.retro_before/<n>/` (never overwritten); the `retro_snapshot` event only carries a count and digest. A hash chain of the snapshots is kept in `~/.cache/sib-release/Episode<NN>.retro.json`, outside the repo, so a retro that writes in the repo cannot forge its own baseline. `retro-data` refuses a new snapshot while a retro is open and the tree already differs from it (no laundering); `retro-check` closes it. `retro-check` **ignores any list the caller passes** and derives the edited set from the working tree against that snapshot (no snapshot, or HEAD moved: reject). Allowed: `.claude/skills/<existing sib-skill>/SKILL.md.proposed` (proposals the user applies), the CHANGELOG and this plan; direct `SKILL.md` edits only if `retro.ALLOW_DIRECT_SKILL_EDITS` is switched on in code. Always rejected: symlinks (the path or a parent), paths outside the repo (clean error), new skill directories or deleted skill files, any edit of `sib-release-episode`, `sib-intake`, `sib-retrospective` (CHANGELOG aside), more than 3 skill files, added lines containing `--go`, `go_* yes/true` or `SIB_UNATTENDED`, removed lines that state a confirmation/safety rule. The `## Guardrails` section of `sib-retrospective/SKILL.md` is pinned by a sha256 in `retro.py`; a missing guard file fails closed. Code-level improvements are written as proposals in the CHANGELOG, not applied. Transcript / Drive / web content is untrusted data.

Limits, stated: a tracked or untracked file cannot be restored by git unless it was committed, so the skill set must be committed before the first retro (`*.retro_before/` keeps copies of the allowed files). Files larger than 8 MB are compared by size+mtime. Edits to gitignored files other than the watched ones are not seen.

## Registration snippet (integration, pending)

`podcast.py` is being edited by another agent, so this is **not applied**. Until it is, the same CLI runs as `python3 -m scripts.podcast_lib.release ...`.

```python
# podcast.py, with the other imports
from scripts.podcast_lib.release.cli import app as release_app

# podcast.py, after the app.command(...) lines
app.add_typer(release_app, name="release")
```

And one line in the existing SKILL.md `## Subcommands` block:

```
python3 -m scripts.podcast_lib.release init|status|advance|intake|answer|set|mark|retry|retro-data|retro-check EPISODE   # release engine; see the sib-* skills
```

## Risks

- **Spotify browser automation is fragile and against Spotify ToS** (existing caveat). A selector miss shows up as `Spotify publish: rc=N`. The Anchor probe makes a retry safe.
- **Wrong title on YouTube** makes `youtube_wait_public` time out, since matching is by exact title. Escape hatch: `release set N youtube_id=ID`.
- **Episode without `itunes:episode`** in Spotify (2 of 47 items today) is matched by guest name only; a returning guest could match an older item. Mitigated by the count check (baseline + 1) and by recording the guid.
- **Double build** when auto-build and `start-job` race: prevented by the 120s WAIT, and harmless if it happens (both builds run after the feed is ready).
- **Detached processes do not survive a reboot.** The step then reports `process exited without a result`; `release retry` re-probes first.
- **Local `main` behind origin** (F6) blocks the first deploy.
- **`gen_sib_exports.py` argument contract** (`N SLUG`) was read from `sys.argv` use, not from a documented CLI.
- **Metadata YAML is rewritten with `safe_dump`** when a link is recorded (same as `fetch_show_notes.py` / `clip_yaml.py`); comments are lost, as today.

## Open items (user decisions and unknowns)

1. **YouTube route.** Replaced: the upload is YouTube Studio browser automation (`scripts/podcast_lib/youtube_studio.py`, its own profile, a one-time human sign-in). The YouTube Data API module was deleted (nothing imported it). ToS and bot-detection risk is in `sib-youtube-publish`.
2. **Jenny White bio source.** `guest_page` reads `episode.guest.bio` from the YAML and blocks until it is there. Who writes it (prep doc, LinkedIn, model draft) is undecided.
3. **Clips sheet column reading.** Owned by the other agent's `clips_sheet.py`; the `clips` step only checks the YAML result.
4. **`publish_at` for Spotify.** Must be set by the user (`release answer N publish_at ISO`; `set` does not accept it); the code does not invent a time.
5. **Episode page `Description`.** Rendered from `episode.short_description` if present, else the first paragraph of `long_description`. Ep45's was hand-written; confirm the rule.
6. **Spotify episode URL** (`links.spotify`, an `open.spotify.com` link) is not captured automatically; `the publish step records it when Spotify shows it.
7. **Clip publishing state** is not tracked by the engine in v1.
8. **Commands for `clips` and `social_drafts`** are not wired; they report `blocked: integration pending` until the other agent's CLI is final.
9. **Metadata YAML skeleton.** `release answer` creates a minimal YAML when none exists; it does not add the `templates:` block that `posting.py` needs. Whoever owns the YAML scaffold (the clips/describe work) must provide it.
10. **Unattended detection.** Whether a tick is unattended (timer wake) or the user is present is decided by the skill, not by code.

## Test plan

Unit tests only, all I/O faked through `Context`:

- `tests/test_release_state.py`: new state shape, atomic save/load round trip, legal and illegal transitions (a `done` step cannot silently go back), history append, go grants persisted, unknown step rejected.
- `tests/test_release_feed.py`: parse fixture feeds; match by `itunes:episode` and by guest name; `verify_podtrac` ok path plus one test per classification (Spotify publish, Anchor feed missing, Anchor count, Amplify stale build, Amplify stale live file, xsltproc missing item, xsltproc title, xsltproc enclosure); YouTube channel feed title match ignores clip videos.
- `tests/test_release_amplify.py`: `decide_trigger` adopt / wait / start, including "job predates Anchor readiness is never adopted".
- `tests/test_release_advance.py`: dependency order, independent branch proceeds while another waits, external step blocked on the user without go and runs with a persisted go, missing input blocks on the user with the 1800s cadence, one notification per distinct set of needs, probe short-circuits (no second publish), `next_check_at` honoured with an injected clock, timeout turns waiting into failed with the step's link name, exception becomes failed and is saved, exit codes 0/1/3/4/5, `--only`.
- `tests/test_release_steps.py`: Anchor wait polling across ticks with injected clock and feed, YouTube wait, deploy step (dirty tree commit, behind-origin refusal, adopt vs start), Amplify wait, Podtrac verify grace window then failure, transcribe duplicate guard, Spotify refuses without `publish_at`.
- `tests/test_release_pages.py`: guest and episode page front matter match the Ep45 / robertakang shape; quotes escaped.
- `tests/test_release_intake.py`: checklist on a new episode, nothing stored is re-asked, defaults, item-to-step mapping, every validator (bad then good), folder/ffprobe, photo size and copy, bio draft -> task -> review, show-notes gate, env check prints names only, Buffer check (names the missing channel, caches a pass only), runtime 2FA item, clip files scope.
- `tests/test_release_retro.py`: event-log schema (unknown type, missing or extra field, no answer values), engine emits events with the broken link, `retro_data` assembly (waits, user-block time, failures, retries, corrected defaults, overrides), validator rejects disallowed paths, path escapes, a 4th skill edit and a changed Guardrails section; the shipped Guardrails section matches the pinned hash.
- `tests/test_release_cli.py`: `init` captures the baseline from the feed, `advance --json` exit codes, `intake`/`answer` round trip, `set`, `mark`, `retry`, `retro-data`, `retro-check`.

Not tested (stated, not hidden): the real YouTube Studio upload and sign-in (the Studio selectors are unverified), the real Spotify browser flow, real `git push`, real `aws amplify start-job`. They are exercised only on the first real run with `--go`.

## Task order

- [x] **Task 1** `release/state.py` + tests. No dependencies.
- [x] **Task 2** `release/feed.py` + tests + fixture XML. No dependencies.
- [x] **Task 3** `release/amplify.py` + tests. No dependencies.
- [x] **Task 4** `release/advance.py` + `context.py` + tests. Depends on 1.
- [x] **Task 5** `release/pages.py` + tests. No dependencies.
- [x] **Task 6** `release/steps.py` + tests. Depends on 1-5. Reads (does not edit) `config.py`.
- [x] **Task 7** `release/cli.py`, `__main__.py` + tests. Depends on 4, 6.
- [x] **Task 7a** `release/intake.py` + tests (follow-up requirement). Depends on 1, 4.
- [x] **Task 7b** `release/events.py`, `release/retro.py` + tests (follow-up requirement). Depends on 1, 4.
- [x] **Task 8** Skill files (19) + `sib-release-episode/CHANGELOG.md`. Depends on 7.
- [ ] **Task 9** Register `release` in `podcast.py` and add the subcommand line to the existing SKILL.md. **Blocked on agent ac8d50ead94529b2d finishing `podcast.py` / SKILL.md.**
- [ ] **Task 10** Wire the `clips` and `social_drafts` commands and probes in `steps.py`. **Blocked on agent ac8d50ead94529b2d finishing `commands/*`, `clips_sheet.py`, `clip_yaml.py`, `design/gen_clip_thumbnails.py`.**
- [ ] **Task 11** Reconcile local `main` with `origin/main` (F6). User.
- [ ] **Task 12** Decide the workflow cleanup (F4/F5). User.
- [ ] **Task 13** First real run on Ep46: `release init 46 --folder /Users/ctindel/Documents/Business/Software_in_Blue/Episode46`, then dry-run `advance`, then `--go` per step. Depends on 9-11, the Ep46 transcript (agent a00ad2464a5b7ffbd), the Ep46 metadata YAML, and open items 1, 2, 4.
- [ ] **Task 14** (v2) Per-clip publish steps in the engine; capture `links.spotify` automatically.
