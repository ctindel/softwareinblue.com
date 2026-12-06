# SIB posting by Maggie: feasibility and design

Status: design only, 2026-12-05. Nothing was changed on the server or in ctindel-infra. Evidence is quoted as
`path:line`. Paths under `maggie/`, `tailscale-proxy/` are in `~/src/ctindel-infra` on `ctindel-build.dev.aws.elasticsa.co`
(read over ssh). Paths under `scripts/` are in this repo. "unknown" means it cannot be told without reading secrets or
running something on the server.

## 0. Summary

1. **Phase 1 (clips) needs no browser.** The Mac code already posts clips to LinkedIn page, LinkedIn profile and YouTube
   (regular video or Short) through Buffer: `scripts/podcast_lib/commands/publish_clip_socials.py:1-12`,
   `publish_clip_youtube.py:1-9`, `buffer_client.py:35` (`https://mcp.buffer.com/mcp`). Buffer fetches the file from a Drive
   link and publishes at `dueAt` itself. So Maggie only has to create the Buffer post once, a day or more ahead. Her daily
   9 AM wake is enough; no sub-daily polling and no exit node are involved. Buffer, Asana and Drive links do not need the
   residential exit.
2. **Phase 2 (episodes) is the hard part.** It needs YouTube Studio and Spotify for Creators browser automation (cloakbrowser,
   persistent profiles) inside the Maggie container. That container has no cloakbrowser, no verified ffmpeg, no display
   login path for a first Google sign-in, and its LLM terminal times out at 180 s. A spike is required before any commitment.
3. **Egress for browsers already exists in a better form than expected**: a SOCKS5 relay `maggie-tailscale-proxy:1055` that
   fails closed and exits through residential Tailscale exit nodes (section 5). It is a single shared "active" exit with strict
   priority (raspi first, then the EvoGyms-site nodes); the user chose to keep that priority and alert on the first failover.

## 1. Container, runtime, crons (item 1)

| Question | Finding | Evidence |
|---|---|---|
| Image | `nousresearch/hermes-agent:latest`, command `gateway run`, `env_file: .env`. No Dockerfile for the gateway. | `maggie/docker-compose.yml:4-6` |
| Tools installed at start | `init-tools.sh` installs curl, unzip, poppler, Chromium libs, **xvfb, x11vnc, novnc, websockify** (apt); httpx, boto3, google-auth (pip); firecrawl-anydoc, composio; npm `@googleworkspace/cli`, `agent-browser`, `playwright-core`; `agent-browser install` downloads Chrome into `/usr/local/lib/agent-browser-browsers`. | `maggie/init-tools.sh:22-27,29-33,38,49,54-64` |
| cloakbrowser | **Not installed anywhere in `maggie/`** (grep for cloakbrowser finds nothing in compose/init-tools/skills). Our code imports it: `scripts/podcast_lib/youtube_studio.py:339`, `spotify_cloak.py:19`. Needs `pip install cloakbrowser` plus its patched Chromium download. | grep, `init-tools.sh` |
| ffmpeg / ffprobe | **Not installed by init-tools.sh**; whether the hermes image ships it is unknown. Phase 1 does not need it (Buffer fetches Drive files). | `init-tools.sh:22-27` |
| Python | Hermes venv `/opt/hermes/.venv/bin/python3` (MCP servers run with it: `mcp-servers/README.md:87`); system `python3` has google-auth. Version unknown. Our repo code needs >= 3.10 style typing (uses `Optional`, `from __future__`, so 3.9 may work); unverified. | `init-tools.sh:13-14,29-33` |
| gws | Installed (`npm -g @googleworkspace/cli`) and wrapper `gws-maggie <account>`; accounts are gmail, tindelmg, chadsname, jho, lftl, spindlecode. **No `elastic` account**, and the Software_in_Blue Drive folder is owned by `ctindel@elastic.co` (`drive_share.py:39-41`, uses `~/.config/gws-elastic-ctindel` on the Mac). Which account tindelmg/chadsname map to is unknown. | `init-tools.sh:54`, `gws-maggie.sh:3-4,95-147` |
| Display / VNC | xvfb, x11vnc, novnc, websockify packages are installed, but nothing in compose publishes a VNC/noVNC port or starts them (grep found no `x11vnc`/`novnc` use outside init-tools). A headed login would need a start recipe and a safe way to reach the port (the dashboard is on 9119 behind basic auth, `docker-compose.yml:19-20`; Tailscale serve config in `maggie/tailscale-config/serve.json`, content not read). | `init-tools.sh:26`, grep |
| Disk / EFS | Data dir `/mnt/ctindel-efs/ctindel-agents/maggie` (NFS4 EFS `fs-0c5f...` us-east-2) mounted at `/opt/data`. EFS grows elastically, so 10 GB fits; throughput mode and cost are unknown. Host local disk size unknown (`tf/` and `packer/` are generic SA-demo images: m5.4xlarge/40 GB, g6.2xlarge/100 GB; they do not identify this box). `config.yaml` has `container_disk: 51200` but `terminal.backend: local`, so it may not apply. | `HERMES-DEPLOYMENT.md:25-60`, `profiles/default/config.yaml:50-58`, `packer/*.json` |
| LLM time limits | `terminal.timeout: 180`, `code_execution.timeout: 300`, `max_turns: 200`, `background_process_notifications: none`. A 10 GB upload cannot be a foreground tool call; it needs a detached runner or a no-agent cron script. | `profiles/default/config.yaml:50-53,93-96,121-123` |
| Skills/scripts reach container | `python3 maggie/deploy_to_efs.py --dest /opt/data/scripts <file>` tars into the container with `docker exec`; files land root-owned, 644/755, so hermes can run but not modify them. Then `check_skill_drift.py` must say "in sync". | `deploy_to_efs.py:1-23`, `HERMES-DEPLOYMENT.md:489-497`, `mcp-servers/README.md:94-98` |
| Crons | Hermes cron, definitions in `cron/jobs.json` **on EFS** (not in the repo), standard 5-field cron in UTC. Documented jobs: daily `0 14 * * *` `/maggie-todos` (agent), Monday `30 13 * * 1` `linkedin_post.py --run` (no-agent script), daily `0 2 * * *` `la-tete-bill.sh`. The `cronjob` toolset exists in the household profile (`profiles/household/config.yaml:59`). Sub-daily expressions are syntactically possible; nothing in the repo proves a sub-daily job works. Note UTC: `0 14` is 9 AM only in EST; in summer it is 10 AM EDT. | `HERMES-DEPLOYMENT.md:464-470,67-68`, `RECURRING-TASKS.md:17-20,51-62` |
| Monday LinkedIn cron | `linkedin_post.py` is **not in the infra repo** (only referenced): `skills/maggie-todos/SKILL.md:154`, `RECURRING-TASKS.md:47,58`. It lives at `/opt/data/scripts/linkedin/` on EFS; its source and its LinkedIn mechanism are unknown from the repo. Init-tools mentions composio for "LinkedIn drafts ... attach PDFs" (`init-tools.sh:49-51`) and `.env` lists `COMPOSIO_API_KEY (LinkedIn OAuth connected)` (`HERMES-DEPLOYMENT.md:259`). Asana completion happens inside the script (`RECURRING-TASKS.md:52`). | as cited |

Verdict: Phase 1 **go**. Phase 2 **risky** (missing cloakbrowser/ffmpeg, no verified headed login path, 180 s limit).

## 2. Getting code (item 2)

- The pattern: Maggie's `GITHUB_TOKEN` (compose env_file `.env`) is documented as "fine-grained: read/write elastic/ctindel-presos +
  elastic/ctindel-infra" (`HERMES-DEPLOYMENT.md:258`), used by the monthly carousel task to "Pull ctindel-presos via
  GITHUB_TOKEN" (`RECURRING-TASKS.md:39`).
- **Decision (user): the SIB repo has been added to her GitHub access. Primary route = clone/pull the repo to EFS** (for
  example `/opt/data/src/softwareinblue.com`, a read-only checkout; a read-only token is enough) and run
  `python3 -m scripts.podcast_lib.sib_jit ...` from it. The token scope that now covers this repo is the user's statement;
  I have not verified it (no secrets read). Check in spike S0: `git ls-remote` of the repo from the container prints a SHA.
- **The code is not pushed yet.** Local `main` is ahead 146 / behind 1 of its remote, and the working tree has many
  uncommitted changes. Nothing may be pushed without the user's approval. Plan: the user approves pushing a **new branch
  `sib-automation`** only; `main` is not touched. Maggie pulls that branch (pinned: she checks out an exact commit SHA that is
  written in her skill or in the Asana task, not "latest"), and a later merge to `main` is a separate decision.
- Consequence of "pull the repo" that the user should accept knowingly: the whole Mac pipeline (episode tooling, notes about
  `.env` handling, `scripts/podcast_lib/.env.example`) lands on EFS where the agent's terminal can read it. No secrets are
  in git (`.env` is git-ignored), but the agent could also edit the checkout. Mitigation: read-only token, fetch a pinned SHA
  with `git fetch` + `git checkout --detach <sha>` + `git status --porcelain` empty before each run (abort if dirty), and the
  `sib_jit` module must not import the Mac-only browser modules.
- **Fallback (kept):** a self-contained `sib_jit` package shipped through `deploy_to_efs.py` into `/opt/data/scripts/sib_jit/`
  (root-owned, 644/755, not editable by the agent; `deploy_to_efs.py:1-23`). Use it if the repo token turns out to be too broad, if
  the checkout is found dirty, or if the Hermes venv lacks the repo's dependencies. Needs checking either way: which
  third-party imports `buffer_client.py` and the Asana client use in the Hermes venv.

## 3. Asana MCP for SIB (item 3)

Template: `maggie/mcp-servers/asana-elastic-carousels/server.py` (345 lines). Its wall is hardcoded constants
(`PROJECT_GID`, `SECTION_GID`, lines 68-69, forbidden sibling at 74); no tool schema accepts a gid for project/section
(lines 16-17); every gid-based call re-fetches the task and refuses anything outside the section
(`_verify_task_in_section`, 125-146); returns go through `_common.sanitize_free_text` (`_common.py:36-50`, cap 300 chars);
tools return `{"status": ...}` dicts (`mcp-servers/README.md:30-33`). Registration is a `config.yaml` `mcp_servers:` entry with
`env: ASANA_PAT: "${ASANA_PAT}"` (`README.md:83-92`), one profile at a time (`HERMES-DEPLOYMENT.md:157`: household does not
inherit default).

New server `maggie/mcp-servers/asana-sib/server.py`:
- `PROJECT_GID = "1221196209514380"` (SIB; `asana_tracking.py`). Sections, in order: `Episodes` (releases),
  `Needs approval` (new clip tasks start here), `Scheduled` (approved: Maggie acts only here), `Posted` (verify only).
  Maggie must pin the **section GIDs**, not the names: a renamed or duplicated section name must not change what is approved (SEC-M2).
- The wall differs from the carousel one: tasks are in the **project**, and subtasks do not carry the parent's membership.
  `_verify_in_project(gid)` must accept (a) a task whose `memberships.project.gid == PROJECT_GID`, or (b) a subtask whose
  `parent` is such a task. Add a boundary test copied from `test_project_boundary.py` / `test_carousel_section_boundary.py`.
- Tools (all names illustrative):

| Tool | Purpose | Notes |
|---|---|---|
| `list_scheduled_clip_tasks()` | open parents named `Post Episode N clip M` in section `Scheduled`, with due date | returns gid, due, and the raw manifest block (sanitized copy for display only, never for hashing) |
| `get_task_stories(task_gid)` | read-only story log (who moved it into `Scheduled`, when) | needed for the mover check, section 7.6 |
| `get_clip_task(task_gid)` | notes (manifest) + Maggie's snapshot/status comments + subtasks | verifies in project |
| `get_subtasks(task_gid)` | the eight subtasks (`drive`, `li-co-h`, `li-co-v`, `li-me-h`, `li-me-v`, `yt-h`, `yt-v`, `verify`; `asana_tracking.py:89-102`) | |
| `append_status(task_gid, text)` | append a comment (story), not a notes edit | append-only, section 7 |
| `record_url(subtask_gid, url)` | writes a `URL: <https url>` line (`asana_tracking.py:14-15`), host checked against the platform, then completes the subtask | host allowlist from `asana_tracking.py:99` |
| `complete_subtask(subtask_gid)` | except `verify` | `verify` is only ever completed by the Mac (`asana_tracking.py:16-17`) |

Deliberately **absent**: delete task, complete/move a parent, move section, change due date, edit the manifest block.
A hard limit: the PAT is Chad's personal one (`ASANA_PAT`), and the default profile also has a terminal, so this wall
constrains the model's tool use, not a determined shell user (see section 9).

## 4. LinkedIn and Buffer (item 4)

- Carousels today: `linkedin_post.py` (source unknown, not in infra repo) and composio LinkedIn OAuth
  (`init-tools.sh:49-51`, `HERMES-DEPLOYMENT.md:259`). Whether that OAuth identity is the company page, the personal
  profile or both is **unknown**, and composio's video support is unverified. I would not extend it: it is a second
  mechanism with a different dedup story.
- Buffer already covers exactly the needed channels. The 2026-12 live smoke found 3 channels: linkedin profile (named
  ctindel), youtube, linkedin page (recorded in the session context for the buffer client), and the code resolves them
  by key (`buffer_publish.py:39`, `publish_clip_socials.py:CHANNELS`). Per-clip video posts per variant and channel, YouTube
  Short for vertical <= 180 s (`publish_clip_youtube.py:SHORT_MAX_S=180`). **Go: Buffer for LinkedIn + YouTube clips.**
- Reaching her: `buffer_client.load_key` reads `BUFFER_API_KEY` from the process env first, else `.env` (`buffer_client.py:79-80`).
  Today it is in this repo's `scripts/podcast_lib/.env`, never in infra. Two paths:
  (a) add `BUFFER_API_KEY` to `maggie/.env` -> gateway process env (`HERMES-DEPLOYMENT.md:112`): visible to every tool and
  terminal command of the agent; (b) put it in `/opt/data/.env` and hand it only to a dedicated `buffer-sib` MCP server /
  `sib_jit` through the profile `env:` (`HERMES-DEPLOYMENT.md:113`, `README.md:100`). (b) is the better of the two, but the
  agent's terminal can still read `/opt/data/.env`, so neither is a hard boundary. Buffer key scope (read-only vs write,
  organization limits) is unknown; use a key for this Buffer organization only.

## 5. Browser egress through residential exit nodes (new requirement)

How exit nodes work today (read-only findings):
- **Not machine-wide.** The kernel-mode `maggie-tailscale` node only serves the dashboard (`docker-compose.yml:66-126`).
  Egress is **per-process via a SOCKS5 relay** `maggie-tailscale-proxy:1055` on `maggie-network`, built from
  `tailscale-proxy/relay.py` (`docker-compose.yml:454-536`). Behind it, three userspace sidecars each run
  `tailscale --exit-node=<ip>`: raspi (100.126.14.105, gmail tailnet), router-1 (100.100.28.79) and homeassistant
  (100.100.146.18) (both evogyms tailnet, **same site and same public IP**, `docker-compose.yml:133-135,149-153`).
  So there are really two independent exit IPs even though there are three sidecars.
- Selection: **strict priority raspi > router-1 > homeassistant**, hysteresis (fail over after 2 bad checks, fail back after
  5 good) (`tailscale-proxy/README.md:257-290`). One "active" upstream serves **all** clients. A failover changes the exit IP
  for everyone and breaks IP-bound sessions (`docker-compose.yml:278-281`).
- **Fails closed already**: never falls back to the container route; returns SOCKS general failure
  (`docker-compose.yml:272-275`); leak guard blocks a sidecar whose canary reports a deny-set address
  (`docker-compose.yml:230-249`). Ports 80/443 only, no private IPs, DNS by DoH through the exit
  (`docker-compose.yml:208-215`). `RELAY_EXPECTED_EXIT_IPS` can pin each sidecar to its expected exit
  (`docker-compose.yml:250-255`).
- Existing users: FreshDirect MCP (`FD_EGRESS_PROXY` default `socks5://maggie-tailscale-proxy:1055`) and Instacart
  (`IC_EGRESS_PROXY`, Chromium `--proxy-server=socks5://maggie-tailscale-proxy:1055`, hostnames resolved by the relay; curl
  needs `socks5h://`). Sidecars are not reachable from the gateway, so a compromised agent cannot pick an exit
  (`docker-compose.yml:160-164`).

Requirements and how each is met:

| Req | Design | Status |
|---|---|---|
| (a) fail closed | Launch every SIB browser with an explicit SOCKS proxy to a SIB relay and **no direct fallback**; on connect failure the runner aborts and alerts. Relay is already fail-closed. Add `--force-webrtc-ip-handling-policy=disable_non_proxied_udp` (WebRTC/STUN UDP is not carried by SOCKS CONNECT-only). Whether Chromium never goes direct on SOCKS failure with `--proxy-server` is expected but **unverified**; test by killing the relay mid-session. | needs spike S2 |
| (b) record observed IP, abort on datacenter | **No user input needed.** At each session the runner derives the server's own egress IP **at runtime**: a direct lookup (`curl https://api.ipify.org`, no proxy) from the gateway container gives the address it really egresses from (the compose comment warns the instance public IP can be the wrong value behind NAT, `docker-compose.yml:228-229`), then the same lookup **via the relay** (`--socks5-hostname`, `tailscale-proxy/README.md:357`) and once more **inside the browser context** about to be used. Abort if via-relay equals direct, equals `RELAY_DENY_DESTS`, or is outside the pinned /24 (`RELAY_EXPECTED_EXIT_IPS`, prefer the ISP /24, `tailscale-proxy/README.md:436`). The exit IP used is **logged on every upload** (and on the Asana comment). ASN lookup is optional (ipify has no ASN). | go |
| (c) which calls use the exit | **Through the exit**: YouTube Studio, accounts.google.com sign-in, Spotify for Creators/Anchor, and every host those pages load. **Direct**: Buffer API (mcp.buffer.com), Asana, Drive/gws API and the 10 GB download, Discord/ntfy. All via 80/443, matching the relay's port filter. | go |
| (d) priority, sticky, failover | **Decision (user):** same priority as the current relay: **raspi first, then homeassistant/router-1** (EvoGyms site, same public IP) second (`tailscale-proxy/README.md:259`). Nothing new in selection. Each profile records its last-good exit IP; if the observed IP differs (a failover happened) the runner **alerts on Discord #maggie at the first failover, logs it, and proceeds**. Residual Google risk: a changed IP on a signed-in profile may trigger a challenge (`docker-compose.yml:278-281`); optional hardening is one single-upstream relay per profile (open question 5 in section 11). If no exit is up: fail closed, alert, stop. | go |
| (e) 10 GB over Verizon FIOS | Uplink is not the concern. Check: is the Tailscale path to the exit **direct or DERP-relayed** (`tailscale ping`/`status` inside the sidecar; I cannot run it), because relayed paths throttle; sidecars are userspace-networking (`TS_USERSPACE: "true"`, `docker-compose.yml:335`), `mem_limit` 256m, relay `RELAY_IDLE_S` default unknown (`relay.py`), and the relay caps per-IP connections. Use a detached runner with generous timeouts (release engine uses `timeout_s=3*3600` for youtube_publish, `steps.py:904-905`) and a chunk-resume policy: Studio uploads cannot be resumed after the page closes, so a failed upload restarts the 10 GB; measure first. | spike S3 |

Risks the exit node removes: Google/Spotify datacenter-IP blocking and the "unusual sign-in from a new location" class of
challenge, partially (the IP now looks like a home). Risks that remain: Google device/profile challenge on **first** login
of a new profile, Spotify 2FA (see below), unverified UI selectors in `youtube_studio.py`/`spotify_cloak.py`, browser
fingerprint on a Linux container (Mac profile cannot be copied), and cloakbrowser licence/binary availability on
linux/arm64 or amd64 (host arch unknown).

Which two nodes are "the two"? Unknown: the compose has three (two share an IP). Open question.

## 6. Feasibility of browser automation from the server (item 5)

| Item | Finding | Verdict |
|---|---|---|
| Datacenter IP | Removed by exit node (section 5). | go |
| Google sign-in challenge | First login needs a human in a real browser. Headed login over VNC is possible in principle (xvfb/x11vnc/novnc packages, `init-tools.sh:26`), but no start script or reachable port exists. Cookies must then be re-checked for IP binding: failover changes IP (`docker-compose.yml:278`). A profile cannot be copied from the Mac (different OS/keychain, fingerprint). | risky |
| Persistent profile | Needs a profile dir on EFS (persistent across container recreate), e.g. `/opt/data/sib/profiles/{youtube,spotify}`. The code paths are `youtube_studio.py:65` (`PROFILE_DIR`) and `spotify_cloak.py:25` (`~/.cloak-profiles/spotify-creators`). EFS (NFS) with Chromium profile locks and SQLite is a known pain; use local disk with periodic copy, unverified. | risky |
| Spotify 2FA | The stack has `otp-mcp/` (Gmail-based login-code lookup, `otp-net` internal, only the gateway and otp-mcp; compose comment `docker-compose.yml:41-45`) and `maggie-totp` (`totp/app.py`, volume `.../totp`, port 8900; `docker-compose.yml:51-64`). I have **not read their code**, only the compose comments. Whether Spotify uses email code or TOTP, and whether either service supports it, is unknown. | unknown |
| 10 GB transfer | Mac -> Drive `Software_in_Blue` (owner ctindel@elastic.co, `drive_share.py:39-41`) -> server needs a gws account for elastic.co, which `gws-maggie.sh` lacks. Alternatives: Mac -> Drive of an account she already has (tindelmg/chadsname, mapping unknown), or the Mac pushes straight to EFS (it is NFS in AWS, not reachable from the Mac without a tunnel). Download is direct (not through the exit). Download size and EFS write time: unmeasured. | risky |
| Tailscale | Covered in section 5; `tailscale-proxy/README.md` is 793 lines; only the first findings above were read. | go |

## 7. Approval model and data contract (item 6)

**Decision (user):** there is **no approve command**. Approval = the user moves the clip task into the Asana section
`Scheduled` (a gesture). The design below makes that gesture safe without the user computing anything.

Rules: Maggie acts only on a parent task that is in `Scheduled`, whose first-seen content she has **snapshotted** and
announced, and whose content **still hashes the same** at her arming window. Anything else is reported and left alone.

### 7.1 Who writes what

| Writer | What |
|---|---|
| Mac `podcast arm-clip EP CLIP` (not an approval) | uploads the clip files to Drive (existing `drive_share`), measures each file with ffprobe (duration, bytes) on the Mac, writes the **manifest block** into the parent task notes, leaves the task in `Needs approval` (new clip tasks are created there; `asana_tracking.py`) |
| User | moves the parent task to `Scheduled`. That is the whole approval. |
| Maggie / `sib_jit` | first sighting in `Scheduled`: reads the story log, computes the hash, writes the **snapshot comment**, posts the **preview to Discord #maggie**. Arming window: re-hashes, then refuses or creates the Buffer posts. Writes only comments, subtask completions and URLs. Never edits notes, never moves sections, never completes a parent. |
| Mac `verify` | completes the parent after URLs are recorded (`asana_tracking.py:16-17`) and moves it to `Posted` |

**Approval points (SEC-M7).** The Drive upload is the point where the content becomes fixed: the Mac writes the manifest only
after each file is uploaded, its Drive id, bytes and seconds are read back, and the manifest matches those files. The user's
move to `Scheduled` then approves **that** manifest. A clip with no manifest, or whose manifest does not match its Drive files,
is refused by the Mac and is not approvable.

**Notes and manifest must agree (SEC-M2).** Before writing the manifest, the Mac checks that the visible post text in the notes is
byte-identical to `manifest.text`, and refuses otherwise. The Discord preview prints the hashed manifest text. That preview is the
**only** approval surface: the user approves what the preview shows, and Maggie refuses if the notes text and the manifest text
disagree at any point.

### 7.2 Manifest (written by the Mac, in the task notes)

`<sib-manifest v1>` ... `</sib-manifest>`, JSON, canonical form = UTF-8, sorted keys, no whitespace:
```json
{"v":1,"episode":46,"clip":3,"due_at":"2026-12-09T12:00:00Z",
 "text":"...post text, rendered once on the Mac...",
 "yt":{"title":"...","description":"...","category_id":"22","privacy":"public"},
 "files":{"H":{"drive_id":"...","url":"https://drive.usercontent.google.com/...","bytes":123,"seconds":58.4},
          "V":{"drive_id":"...","url":"...","bytes":123,"seconds":58.4}},
 "channels":["linkedin_page","linkedin_profile","youtube"],
 "posts":{"li_page_H":{},"li_page_V":{},"li_profile_H":{},"li_profile_V":{},
          "yt_H":{"kind":"regularVideo"},"yt_V":{"kind":"short"}}}
```
`yt.title`, `yt.description`, `yt.privacy`, `files.*.bytes` and `files.*.seconds` are **mandatory** in the hash (7.3).
The YouTube kind for V is decided from the ffprobe **duration**: short if <= 180 s, else `regularVideo`; H is always
`regularVideo`. ffprobe is run on the Mac (it has the file; the container's ffprobe is unverified, section 1), and the measured
`seconds` is part of the manifest, so the decision is covered by the hash. Maggie re-checks `kind` against `seconds` and
refuses an inconsistent manifest. Code reference for the current YAML-based check: `publish_clip_youtube.py:SHORT_MAX_S`.

### 7.3 Content hash

`hash = sha256(canonical(subset))` where `subset` = `{text, files.*.drive_id, files.*.bytes, files.*.seconds, due_at, channels,
posts kinds, yt.title, yt.description, yt.privacy}`. The `yt` fields and `bytes`/`seconds` are **mandatory** (SEC-M2): a changed
title, description or privacy setting is a change of what goes public, and bytes/seconds bind the hash to the files actually
uploaded. The hash function and field list live in `sib_jit` and are versioned (`v`). The hash is computed from the notes
**as read at that moment**, never from a cached copy.

### 7.4 Flow

1. **Daily wake (9 AM ET `/maggie-todos` or a no-agent script).** `list_scheduled_clip_tasks` returns open parents in the
   **pinned `Scheduled` section GID** of project 1221196209514380 (SEC-M2).
2. **First sighting (no snapshot comment newer than the latest move into `Scheduled`):**
   a. Read the story log (7.6). The mover must be the user's gid and never Maggie's gid (SEC-H2, 7.9). If the mover cannot be
      verified: do **not** snapshot, alert, stop (fail closed).
   b. Compute `H0`. Write a Maggie-owned comment (append-only): `sib-snapshot v1 H0=<sha256> due=<utc> moved_by=<gid>
      moved_at=<ts> manifest_len=<n>`.
   c. Post the **preview to Discord #maggie** now: episode/clip, due time (ET and UTC), channel set, per-post list
      (6 posts: page H, page V, profile H, profile V, YouTube H, YouTube V with kind), the full post text, Drive file
      ids and sizes, `H0`, and "move the task out of Scheduled to cancel". Nothing is armed yet.
3. **Arming window (SEC-M4).** Arming happens on the **arming poll right before `due_at`**: the first poll with
   `0 < due_at - now <= 2 h` (Buffer needs a future `dueAt`), **and** the snapshot is at least 1 h old (so the user has had a
   chance to read the preview). Polls run every 30 minutes from 2 h before each clip's due time; the 9 AM daily wake only does
   steps 1-2. A task first seen inside the 2 h window is refused and alerted, not rushed. This replaces the earlier
   36 h window, which left a day in which an edit or a revoked approval could land unobserved.
4. **At arming:** recompute `H1` from the current notes. `H1 != H0` -> **refuse**, alert (Discord, Asana comment
   `sib-refused v1 H0 H1 reason=content-changed`), post nothing. `H1 == H0` and still in `Scheduled` and not moved out since
   -> per-post sequence in 7.5.
5. The user re-approves a changed task by moving it out of `Scheduled` and back in: that is a new move event, so a new
   snapshot (a new `H0` and a new preview). The latest snapshot after the latest move wins; earlier ones are void.
6. If the task is moved **out** of `Scheduled` before arming: nothing is armed, a `sib-void` comment is written. If it is moved out
   **after** arming, Buffer posts already exist; there is no delete tool (section 3), so Maggie alerts and a human removes
   them in Buffer.

### 7.5 Per-post statuses and idempotency (Buffer pending-marker and dedup rules)

Each of the six posts has key `ep/clip/post_key/H0`. Statuses (Maggie's comments, first line
`sib-status v1 <post_key> <state> <attempt>`): `pending | scheduled <post_id> | failed <reason> | unknown | published`.

**Protocol comments are trusted only if authored by Maggie (SEC-M3).** `sib-snapshot`, `sib-status`, `sib-refused` and `sib-void`
count as state only when `created_by.gid` is Maggie's gid, and only when the structured form is the first line. Any other comment,
or a comment with that prefix from another author, is ignored and reported.
1. Write `pending` **before** the Buffer call. If that write fails, abort the post: nothing is sent to Buffer.
2. `check_not_duplicate` against Buffer: same channel, same text, and `dueAt` within **±2 minutes** of this post's due time
   (`buffer_client.py:53` `DEDUP_WINDOW`; match rule `buffer_client.py:376-382`, which also requires the same media URL;
   query window `buffer_client.py:549`), 30-day lookback (`buffer_publish.py:126`).
3. `create_post` with the video asset (`buffer_client.linkedin_video_assets` for LinkedIn; YouTube metadata for YouTube).
4. Write `scheduled <post_id>`; complete the matching subtask (`li-co-h`, `li-co-v`, `li-me-h`, `li-me-v`, `yt-h`, `yt-v`).
5. A `pending` with no result is `unknown` (the code has `OutcomeUnknown`, `buffer_client.py:75`): **never retried
   automatically**; she reconciles by `list_posts` once and, if Buffer has it, records it; otherwise alert and wait for a human.
6. Re-runs are safe: a post with `scheduled`/`published` is skipped; `failed` posts are retried only when the failure is a
   pre-write refusal (`BufferRefused`: nothing was created) and at most once per wake.
Later (a second daily pass) she reads `get_post`; when Buffer reports it published she records `URL:` on the subtask via
`record_url` (host allowlist, `asana_tracking.py:14-15`). `verify` stays Mac-only.

### 7.6 What Maggie must verify from the Asana story log (if available)

Asana's `GET /tasks/{gid}/stories` returns system stories (section/membership changes) with `created_by` and `created_at`.
Required checks before she snapshots, all fail-closed:
- the most recent story that moved the task into `Scheduled` exists and names section `Scheduled` (not just the current
  membership: `memberships` shows where it is, not who put it there);
- `created_by.gid` is the user's gid `1206293605468052` (`RECURRING-TASKS.md:13`) and **not** Maggie's own or an automation/rule actor;
- `created_at` is later than the last manifest write, if Asana records that edit as a story (note edits are not always logged:
  unverified);
- no `Scheduled -> elsewhere -> Scheduled` flapping inside the last N minutes (treat a rapid back-and-forth as unstable and wait);
- record `moved_by`, `moved_at` in the snapshot comment.
Whether the PAT can read these stories with those fields, how Asana labels rule-driven moves, and whether a move made through
the API by the Mac session is distinguishable from the user's own gesture are **unverified** (spike S1b). Expectation: **not
distinguishable**, because the Mac session uses the same user and PAT.

### 7.7 Failure reporting

Discord #maggie (home channel, `HERMES-DEPLOYMENT.md:466-470`) is the alert channel. No ntfy path from the container was found
(ntfy exists in the infra repo, and `HERMES-DEPLOYMENT.md:364` says an alert must not depend on the ntfy server), so Discord
only. Every refusal, unknown outcome, failover, and skipped task alerts and also leaves an Asana comment; nothing is silently
skipped.

### 7.8 What this does NOT defend

- **Edits before the move.** Whatever is in the manifest when the task first appears in `Scheduled` becomes the approved content.
  A changed text made at 08:55 and moved at 09:00 is approved by the move. The Discord preview is the only check, and it works
  only if the user reads it.
- **Anything that holds the Asana key.** The Mac session, the PAT in Maggie's env, and any script with it can edit the manifest
  and move the task, and the story log shows the same user. A compromised Mac or a leaked PAT approves anything. Snapshot,
  comments and hash are all in Asana, so the same key can also forge or delete the snapshot comment.
- **Drive content swapped under the same file id** (the hash covers ids, not bytes). Closing this needs a Drive md5 read, which
  needs a Drive account for Maggie (section 11); until then it is not defended.
- **Tampering with Buffer or Discord directly** (a key to Buffer can post without any task).
- A wrong-but-consistent task (typo the user approves).
- The window between the Discord preview and arming if the user does not look.

**Accepted risks (review 2026-12-05).** Each is accepted by design and is not a defect to fix later without a new decision:
- (a) The arming window is the 2 h before `due_at` (SEC-M4). A withdrawn approval inside that window is seen only if Maggie polls
  in it; a move out after arming cannot be undone by Maggie (no Buffer delete tool).
- (b) The Mac session and the user share one Asana gid, so a move made by the Mac session cannot be told apart from the user's own
  gesture (7.6, SEC-H2 in 7.9). This is a limit of a single user, and is not closed by a separate Maggie user.
- (c) A changed text made before the move is approved by the move (see the first bullet above).
- (d) Drive content replaced under the same file id until a Drive md5 read exists (section 11).

What it **does** defend: edits to the task between the user's gesture and arming (VA/collaborator edits, injected text), model
mis-transcription of the post text (she posts the hashed text, not text she regenerates), double-posting after a restart, a task
moved by someone else (story check) and a task that was never moved.

### 7.9 Requirements from the security review (2026-12-05)

- **SEC-H2 (REQUIRES USER ACTION: creating the Asana user).** Maggie gets her own Asana user and PAT, scoped to the SIB project.
  The current PAT is the user's personal one, so anything holding it acts as the user. With a separate user, an approval is
  accepted only when the story-log mover's gid equals **the user's gid** (`1206293605468052`) and **never Maggie's gid**. Until
  that user exists, the mover check above is the only defence, and 7.8 (b) applies in full.
- **SEC-M2.** Pin the project gid and the `Scheduled` section GID (section 3, the sections bullet); the YouTube title, description and privacy,
  and the file bytes and seconds, are mandatory in the hash (7.3); the Discord preview of the hashed manifest text is the only
  approval surface, and the Mac refuses when the notes text and the manifest text disagree (7.1).
- **SEC-M3.** Protocol comments are trusted only from Maggie's gid, in structured form, with `pending` written first and an
  abort if that write fails (7.5).
- **SEC-M4.** The arming window is the poll right before `due_at` (7.4 step 3). The dedup rule is ±2 minutes against the
  `DEDUP_WINDOW` in `buffer_client.py:53` (matching at `buffer_client.py:376-382`, query at `:549`), not the earlier description.
- **SEC-M7.** The Drive upload is the approval point for content (7.1).

## 8. Polling and release engine handoff (item 7)

Release engine steps (`release/steps.py:892-924`). The Mac keeps all polling and deploying; Maggie only uploads.

| STEP | Today | Phase 2 change |
|---|---|---|
| transcribe, clips, social_drafts, thumbnails, guest_page | Mac | none |
| `youtube_publish` (external, approval `_youtube_inputs`, `timeout_s=3h`) | Mac Studio browser | **Handoff 1.** Mac uploads the master video to Drive and writes an episode manifest (video fingerprint, title, description, thumb, visibility, publish_at) ; the user's move into `Scheduled` plus the section 7 snapshot gate it; Maggie runs the Studio upload via the relay and comments `sib-status youtube_publish done <video_id>`. Mac step becomes "wait for Maggie status", with a long `timeout_s`. |
| `youtube_wait_public` (6h, `not_before`) | Mac polls | stays on Mac (it polls the public page; no login needed) |
| `spotify_publish` (external, `_spotify_inputs`, 2h) | Mac cloak browser | **Handoff 2.** Same pattern, Spotify profile and its pinned exit; Maggie reports the episode id. |
| `wait_anchor_feed` (24h, `not_before` publish_at) | Mac polls RSS | stays on Mac (public RSS) |
| `episode_page`, `site_deploy`, `wait_amplify_build`, `verify_podtrac_feed` | Mac | none (site deploy stays on Mac) |
| `episode_socials` (A, Buffer) | Mac | **removed** (done): the stated scope has no episode announcement. The step, its helpers and the Asana `announce-*` subtasks are gone from the code. |

The Mac loop reads Maggie's status from Asana (via the existing PAT) instead of from a child process. Two wait states are
new: "upload requested, not yet picked up" (Maggie wakes once a day, so up to 24 h of latency unless a sub-daily cron exists;
a daily wake means Phase 2 is only usable if the Mac approves a day ahead, or a dedicated 15-minute no-agent cron script is
proven in spike S4), and "upload running" (heartbeat comment every N minutes, so a stalled runner is visible).
`approval` digests (`advance.py:89-105`) keep gating the Mac side; Maggie's side uses the snapshot hash of section 7. Full episodes go to YouTube and Spotify only; no announcement posts exist anywhere.

## 9. Security (item 9)

Credentials Maggie would hold: Buffer API key; Asana PAT (already has one, the user's whole workspace); a read-only GitHub
token that now reaches this repo; for Phase 2 a way to read the SIB Drive folder; the persistent Google and Spotify browser
sessions on EFS (the real crown jewels: a Google session can act on the whole YouTube channel). She cannot choose exit
nodes (`docker-compose.yml:160-164`).

Blast radius if the agent is prompt-injected or compromised: it can read `/opt/data/.env` and the process env (the default
profile has a terminal and AWS/GitHub/Discord tokens: `_common.py:29-33`), so Buffer, Asana, GitHub and browser sessions
are all exposed. Buffer: post anything to the company page and profile, publicly, at any time. Asana: edit or delete any
workspace task through the raw API, regardless of the MCP wall. A checked-out repo on EFS is editable by the agent unless the
checkout is verified clean at a pinned SHA before each run (section 2).

What the snapshot/re-hash defends and does not: see section 7.8 (it does not defend edits before the move, nor anything that
holds the Asana key, including the Mac session).

Recommended limits: a Buffer key used only by `sib_jit`; read-only repo token pinned to a SHA; rate cap of 6 posts per task and
a per-wake cap; no episode code path in Phase 1; a dry-run mode that prints the payloads and the hash without calling Buffer.

## 10. Phased plan (item 8)

Scope, fixed by the user:
- **Clips only in Phase 1.** LinkedIn **video** on the company page and the personal profile, horizontal and vertical as separate
  posts (4 LinkedIn posts), plus YouTube: H as a regular video, V as a Short if the ffprobe duration is <= 180 s, else a
  regular video. All through Buffer.
- **Full episodes: YouTube (long video) and Spotify for Creators only.** No announcement posts anywhere, so `episode_socials`
  and the Asana announcement subtasks are removed.

### Phase 1: clips, just in time (no browser, no exit node)

Changes in **softwareinblue.com** (branch `sib-automation`, never `main`):
- (done) the `episode_socials` step, its helpers and its `ATTEMPT_GUARDED` entry are removed; the Asana `announce-*` subtasks are
  removed from `asana_tracking.py`;
  update the tests that name them;
- `podcast arm-clip` (manifest writer: Drive upload through the existing `drive_share`, ffprobe on the Mac, notes block);
  no approve command, no signature;
- `scripts/podcast_lib/sib_jit/` (run as `python3 -m scripts.podcast_lib.sib_jit run [--dry-run] [--task GID]`): list `Scheduled`
  tasks, story check, snapshot, preview, re-hash, per-post sequence, status comments; reads only `BUFFER_API_KEY` and
  `ASANA_PAT` from the environment, never a `.env` file; no import of the Mac-only browser modules;
- tests (each encodes why): changed text/Drive id/time/channel set after the snapshot is refused; first sighting
  does not arm; task moved out then back re-snapshots; mover other than the user is refused; `pending` without result is
  not retried; Short vs regular video from `seconds`.

Changes in **ctindel-infra**:
- `maggie/skills/maggie-sib-clips/SKILL.md` (daily 9 AM: run `sib_jit`, relay its output to Discord, never improvise a post);
- `maggie/mcp-servers/asana-sib/` plus boundary test; `mcp_servers` entry in `profiles/default/config.yaml`;
- `RECURRING-TASKS.md` row dispatched by `maggie-todos` name prefix (`RECURRING-TASKS.md:82-87`), or a no-agent daily
  cron script; deploy the skill and server with `deploy_to_efs.py`; `check_skill_drift.py` "in sync";
- repo checkout on EFS at a pinned SHA; `BUFFER_API_KEY` in `/opt/data/.env` (section 4).

Spike tasks and acceptance:
- **S0** From the container, `git ls-remote` of the SIB repo prints a SHA, and the checkout can be fetched for branch
  `sib-automation` after the user approves the push. Accept: clean checkout at a recorded SHA.
- **S1** Buffer from the container: `list_channels` returns the 3 channels. Accept: names printed, key not in logs.
- **S1b** Asana story log: for a test task moved by the user into `Scheduled`, the PAT reads a story naming the section and
  `created_by` = the user; and what the Mac session's API move looks like. Accept: the fields exist, or the doc records that the
  mover check is not possible.
- **S2** Buffer fetches a ~100 MB .mov and a small one from the Drive link (`drive_share.py:17-19` says large files are
  unverified). Accept: a scheduled **private** YouTube test post and a test channel post, deleted afterwards.
- **S3** Hash flow end to end on a test task: snapshot + preview appear on the first wake; unchanged arms; an edited note
  refuses and alerts; moving out and in re-snapshots.
- **S4** Idempotency: kill after `create_post`; rerun; exactly one Buffer post.
- Phase acceptance: three consecutive clips scheduled by Maggie with no manual step after the move, one refused edited task
  alerted on Discord, no duplicate posts.

### Phase 2: episode uploads (YouTube + Spotify only), after a spike

- **P2-S1** Install cloakbrowser and ffmpeg in the container (`init-tools.sh`), check arch, launch headless through the relay,
  load `https://api.ipify.org`. Accept: the residential IP; with the proxy stopped it fails closed.
- **P2-S2** Headed Google login for a **new** profile over noVNC on a Tailscale-only port, once, by the user. Accept: Studio is
  signed in headless the next day and after a container recreate, with no challenge.
- **P2-S3** Transfer and upload timing: 10 GB Drive -> EFS, then Studio upload (private) through the exit. Accept: completes,
  measured throughput, direct-vs-DERP stated, restart policy decided.
- **P2-S4** Spotify login including the 2FA delivery path (otp-mcp or totp); the code must not enter the agent's context.
- **P2-S5** One real episode on a private/unlisted setting end to end; then the handoffs in section 8.
- Infra: per-profile pinned relays if wanted (section 5), `.env.relay` pins, a Drive path for the master video, a noVNC start
  recipe, a detached runner (`terminal.timeout: 180`).

## 11. Open questions for the user (what remains)

1. **Branch push:** approve pushing branch `sib-automation` only (local `main` is ahead 146 / behind 1; no `main` change)?
   The code Maggie runs does not exist on the remote until then.
2. **Drive access for Maggie** (Phase 2, and the Drive md5 check): which gws account can read `Software_in_Blue`
   (owned by `ctindel@elastic.co`; none of her six accounts is elastic)? Phase 1 does not need it.
3. **Mover check policy:** if the Asana story log cannot show who moved the task, should she (a) refuse (design default), or
   (b) accept and warn?
4. **Mac session = same Asana key:** is it acceptable that approval cannot be told apart from a Mac-side API move?
5. **Failover on a signed-in Google profile:** the design alerts at the first failover and proceeds (as decided). Do you want
   Phase 2 Google/Spotify upload sessions to abort instead when the exit IP differs from the profile's last-good exit?
6. **Buffer key scope** (this organization only?) and whether Buffer's YouTube channel may post public videos/Shorts.
7. **Phase 2 latency:** is up to 24 h pickup after the Mac hands off acceptable, or do you want a 15-minute no-agent cron?

Resolved by the user's decisions and therefore removed from this list: approval UX, exit node choice and priority, server
public IP source, repo access route, alert channel, scope of Phase 1, whether episode announcements exist.

## 12. Unverified (nothing here was run)

- Container python version, ffmpeg/ffprobe (not needed in Phase 1: the Mac measures), cloakbrowser, host disk and arch, EFS throughput.
- `cron/jobs.json` contents, whether sub-daily jobs work, the timezone Hermes uses for cron.
- `linkedin_post.py` source and the composio LinkedIn identity (page vs profile, video).
- That the GitHub token really reaches the SIB repo (user's statement, not tested); that Hermes venv has the repo's imports.
- Asana story log fields and how rule-driven or API moves look (S1b).
- Whether Chromium never goes direct when the SOCKS proxy fails; WebRTC leak policy; `RELAY_IDLE_S` effect on a long upload.
- Direct versus DERP path of each exit node; real userspace Tailscale throughput.
- Buffer fetching large Drive files; Workspace external sharing for the elastic.co owner (`drive_share.py:14-16`).
- Spotify 2FA mechanism and otp-mcp/totp behaviour (code not read).
- Whether a Discord #maggie channel is the one the cron "Discord home" delivers to (assumed from `HERMES-DEPLOYMENT.md:466-470`).

