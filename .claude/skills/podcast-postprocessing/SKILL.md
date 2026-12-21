---
name: podcast-postprocessing
description: Post-production tasks for the "Can I Get That Software in Blue?" podcast — transcription, subtitle generation, speaker labeling, plus design-pipeline outputs (BG-removed headshots, AI-balloon scenes with wordmark, full thumbnail variant set A/C/W/D — a1/a2/a3, a1w/a2w/a3w, c1/c2/c3, w1/w2, d1/d2 — across all standard sizes). Use when the user asks to transcribe an episode, regenerate subtitles, label speakers, generate per-episode design assets, or run any other podcast post-production step.
---

# Podcast post-processing

Post-production for the SIB podcast — both the audio pipeline (transcribe → align → diarize → render) and the design pipeline (BG removal → AI balloon scene → wordmark overlay → thumbnail compositor). All real work lives in scripts at the repo root and under `design/`. This skill never reimplements logic — it runs preflight, dispatches to the right script, and surfaces errors verbatim.

## Mandatory: the DRAFT READY block

MANDATORY: whenever a draft is ready for the owner's click, the assistant MUST print the DRAFT READY block (the review URL, the checklist, what to click, and what happens next) and must not ask the owner to find the link. Copy the block from the command's output as it is. `publish-episode-youtube` prints it after a private upload or a private resume; the same text comes from `scripts/podcast_lib/publish_handoff.py`.

## STEP 0 — Preflight (mandatory, every invocation)

Before running any pipeline command, run the preflight check. It verifies: brand assets, fonts (`design/fonts/Futurama-Bold.ttf`), reference cover, host photos, system tools (ffmpeg, headless Chrome), Python packages (Pillow, rembg, etc.), and per-episode inputs (Hugo metadata, guest source photo, BG-removed headshot, AI balloon PNG).

```bash
# Audio pipeline preflight (ffmpeg, whisperx, .env, etc.)
./scripts/setup.sh   # one-time install if not already done

# Design preflight — episode-aware. Pass the episode number you're working on.
python3 design/preflight.py <EPISODE_NUM>
```

If preflight reports any items marked `✗`, **stop and surface the checklist verbatim to the user.** Ask them to provide the missing inputs (e.g., "drop the guest's headshot at `hugosite/static/img/guest/<slug>.jpg`", or "follow `design/balloon-prompt.md` to generate the no-overlay balloon"). Never silently substitute.

The file is named `<firstlast>.jpg` and must be a real JPEG: convert PNG or other formats, never rename.

Items marked `!` are warnings — pipeline can run but will skip optional steps. Mention them but proceed.

## When to use

Use whenever the user asks to:
- Transcribe a podcast episode
- Regenerate subtitle files (SRT/VTT) from an existing transcript
- Label speakers (`SPEAKER_00` → "Chad")
- Check status of artifacts for an episode
- Generate per-episode design assets (BG-removed headshot, balloon cover, wordmark overlay, thumbnails)
- Clip sheets, clip quotes, clip/episode social drafts, thumbnails (episode and clip), episode descriptions, chapters, or publish to YouTube/Spotify

## SIB Drive (root of all show assets)

Per-episode assets live on Google Drive under one root:
https://drive.google.com/drive/folders/1-sRbmHH6_S_fGJnATlMspUPs2OX9RaJR
(folder id `1-sRbmHH6_S_fGJnATlMspUPs2OX9RaJR`). Each episode is a folder
`Episode_NN/` containing `Episode_NN_clips` (the clip-definition Google Sheet),
the prep doc, and the raw audio. `podcast clips` reads the sheet through the
`gws` CLI with the `gws-gmail-ctindel` config dir (OAuth; if it reports an
expired token, ask the user to run `! GOOGLE_WORKSPACE_CLI_CONFIG_DIR=~/.config/gws-gmail-ctindel gws auth login`).

## File conventions

- Episodes live in folders named `EpisodeN/` (e.g., `Episode43/`).
- Master video filename contains the word `Final`, extension `.mp4` (e.g., `SIB_E43_Final.mp4`).
- Discovery rule: glob `EpisodeN/*Final*.mp4` (case-insensitive). Zero matches or multiple matches → CLI exits 2 with a clear error.
- Episodes may live locally, on NAS, network mounts, or S3. **Before invoking the CLI, ask the user where the episode lives.** If it's not local, copy/rsync the file into `/tmp/EpisodeN/` first, then point the CLI at that path.

## Subcommands

```
podcast transcribe EPISODE [--model large-v3] [--min-speakers 2] [--max-speakers 4]
                            [--backend whisperx|mlx|deepgram|aws] [--force] [--file PATH]
                            [--progress-file PATH]
podcast subtitle EPISODE       # regenerate SRT/VTT from transcript.json
podcast label EPISODE SPEAKER_00=Chad SPEAKER_01=Steve   # update speakers.json + re-render MD
podcast status EPISODE         # show which artifacts exist
podcast posts EPISODE          # render post bodies from metadata YAML
podcast release EPISODE ...    # end-to-end release engine; see the sib-release-episode skill

# Distribution (uses metadata YAML; Spotify and YouTube Studio are browser automation; socials use Buffer, clip files are hosted on Drive):
podcast publish-episode-spotify EPISODE [--video PATH] [--cover PATH] [--publish-at ISO] [--test-login]
podcast publish-episode-youtube EPISODE [--video PATH] [--video-root DIR] [--thumbnail PATH] [--visibility public|unlisted|private] [--publish-at ISO] [--upload]   # dry run unless --upload; --video-root (or SIB_VIDEO_ROOT) admits one folder outside episodes/ for a Final .mp4/.mov
podcast publish-clip-youtube    EPISODE CLIP --publish-at ISO [--privacy P] [--post]   # dry run unless --post (Buffer, YouTube Short)
podcast publish-clip-socials    EPISODE CLIP --publish-at ISO [--variants V,H] [--post] # dry run unless --post (Buffer: LinkedIn, X, Instagram)
podcast top-up-clip-socials EPISODE [--start DATE] [--time HH:MM] [--post]  # fill free Buffer slots; idempotent; dry run unless --post
podcast publish-episode-socials EPISODE --publish-at ISO [--channels x,instagram,facebook] [--post]  # announcement: image + link, no video; not LinkedIn, not YouTube
python3 -m scripts.podcast_lib.drive_share plan|share|unshare|probe ...     # Drive hosting; share needs --share

# Clips, copy, thumbnails, and episode text (see "Clip and copy pipeline" below):
podcast clips EPISODE                       # sheet -> clip definitions + transcript slices
podcast quotes EPISODE [CLIP] [--prompt-only]
podcast linkedin EPISODE [CLIP] [--prompt-only]   # all platform drafts; drafts only, never posts
podcast posts EPISODE [--drafts]            # shows pending drafts, descriptions, chapters, quotes; records your review (needs a terminal)
podcast posts EPISODE --drafts --show       # read-only: displays pending text (quote source spans too); records nothing; exit 0
podcast posts EPISODE --promote [--clip N] [--replace] [--yes-new]  # promotes reviewed pending text (needs a terminal); prints what it applies
podcast thumbnail EPISODE [--yes-new] [--main-only]  # D1/D2 episode thumbnails + clip quote cards; --main-only skips the cards; --yes-new needs a terminal
podcast clip-thumbnail EPISODE [CLIP] [--yes-new]  # quote cards only; refuses quotes not reviewed with `posts --drafts`; --yes-new needs a terminal
podcast describe EPISODE [--prompt-only] [--force]  # writes episode.long_description_pending; already pending -> exit 3 unless --force (archives the old artifact)
podcast chapters EPISODE [--prompt-only] [--force]   # writes chapters_pending; already pending -> exit 3 unless --force (archives the previous chapters.json)

# Exit codes: 0 done; 1 failed or something still pending or not reviewed; 2 refused (human gate,
# bad input, unsafe artifacts base); 3 already pending, nothing written (use --force to replace).
```

> `moments` is intentionally not implemented and never will be (see below).

> **`moments` is intentionally not implemented and never will be.** The
> user always pre-cuts clips outside this pipeline and provides them in
> two formats per clip (see "Source files" below). The CLI is read-only
> with respect to clip generation.

## Source files (user-provided, never generated)

The episode dir (`/Volumes/Public/Backup/Chad/Business/Software_in_Blue/Episode<N>/`
on Joanna's machine; staged into `/tmp/EpisodeN/` for runs that need it
locally) contains:

| File | Format | Purpose |
|------|--------|---------|
| `SIB_E<N>_Final.mp4` | 16:9 H | Master episode video — fed to Spotify + YouTube long-form |
| `SIB_E<N>_clip<I>H.mp4` | 16:9 H | Clip horizontal — backup / archive (not posted by default) |
| `SIB_E<N>_clip<I>V.mp4` | 9:16 V | Clip vertical — posted to YT Shorts + LinkedIn + X + IG Reel + TikTok + FB |

Naming is exact (e.g. `SIB_E38_clip5V.mp4`). The `H`/`V` suffix has no
underscore. Numbers in the filename match `clips[].number` in the
metadata YAML.

## Clip and copy pipeline

Run in this order. Everything deterministic (sheet parsing, transcript
slicing, validation, rendering) is plain code. Only copy and quote picking
call the model, through headless `claude -p` with tools disabled.

1. `podcast clips EPISODE` fetches `Episode_NN_clips` from the SIB Drive
   folder, parses rows 1..N (skipping placeholder rows with nothing in columns
   B-E), caches the clips into the YAML first, then slices the transcript using
   the merged YAML values, so a hand edit beats the sheet. It snaps each clip to the transcript. The start and end quotes
   are fuzzy-matched near the sheet timestamps (rapidfuzz, threshold 80, ±90 s).
   A quote that does not match keeps the sheet time and prints a warning.
   Output: `<run>/clips/clips.json` and `<run>/clips/clip<I>/transcript.txt`,
   where `<run>` is the latest transcribe run (`/tmp/sib/artifacts/EpisodeNN/<ts>/`).
   Needs a transcript run and the metadata YAML.
2. `podcast quotes EPISODE [CLIP]` asks for three quotes per clip. Each quote
   is at most 90 characters and has a `highlight` of at most 6 words that
   must be copied verbatim from the quote and from the clip transcript, and each quote is a contiguous excerpt of ONE turn spoken by the guest (the speaker label names
   the turn; a host line is refused for a guest card). Filler words (um, uh, you know) may be
   left out; `…` may join at most two excerpts of three words or more, and no negation may sit
   in the words between them. Rewrite the quote if the check names an excerpt.
   An empty clip transcript is an error for that clip. An existing `quotes.json` is
   kept unless `--force`, which moves the old file aside to `quotes.<time>.json`.
   Output: `<run>/clips/clip<I>/quotes.json`.
3. `podcast linkedin EPISODE [CLIP]` writes drafts for every platform
   Buffer ships to (LinkedIn). With no CLIP it also writes the episode drafts, including
   `youtube_description` (YouTube long form). Per-platform limits, checked after
   link substitution (for `x`, each link counts 23 characters and emoji count 2):

   | Key | Limit |
   |---|---|
   | `linkedin`, `linkedin-page` | 3000 chars |
   | `x` | 280 chars |
   | `instagram`, `tiktok` | 2200 chars |
   | `facebook` | 2000 chars |
   | `youtube_short_title` | 100 chars |
   | `youtube_short_description` | 5000 chars |
   | `youtube_description` (episode) | 4000 chars (publisher appends footer and chapters) |

   Every draft also gets: at most 5 hashtags, at most 2 em-dashes, no raw
   URLs, and no curly braces. Links are written as `{LINK:key}` tokens. The
   code substitutes them from the YAML. Only keys whose YAML value is set are
   offered to the model. `guest_linkedin` comes from `episode.guest.linkedin`,
   and `clip_youtube` comes from `clips[].links.youtube`. A token whose value is empty
   fails, so a TBD link is never published.
   Model drafts are stored under `drafts_pending:` (`episode.drafts_pending` and
   `clips[].drafts_pending`), merged per platform. Nothing pending is published.
   Review and promotion need a person at a terminal (`SIB_UNATTENDED=1` refuses them).
   **What the human gate protects.** It stops accidental unattended runs (a cron job, a script,
   an agent shell with no terminal). It is **not** a security boundary: a pseudo-terminal wrapper
   (`script`, `expect`) passes it, and editing the metadata YAML directly records no review at all.
   The digests only bind a review to the exact text that was shown. Run review commands
   (`posts --drafts` without `--show`, `--promote`, `--yes-new`) in a **normal terminal window**.
   A Claude Code `!` command usually has piped stdio, so the gate refuses it.
   `--show` needs no terminal and records nothing.
   Quotes must be **contiguous excerpts** of one guest turn, in the order spoken. Only filler
   words (um, uh, you know) may be left out, and `…` may join at most two excerpts of three words or
   more, with no negation between them. Each quote's source span (with the speaker, and left-out words
   in brackets) is shown by `posts --drafts`; a line you do not recognise is a reason to reject the quote.
   (the transcript it came from, with left-out words in brackets) is shown by `posts --drafts`.
   A human reviews them with `podcast posts EPISODE --drafts` (this records the review)
   and promotes them with `podcast posts EPISODE --promote [--clip N]`, which prints the
   exact text, then moves reviewed text into `drafts:`. Promotion refuses text that was not
   reviewed or changed after review, unless `--yes-new`. It never overwrites a live draft
   unless `--replace`, which keeps the old one under `drafts_previous_<UTC time>`, one key per
   replacement, so nothing kept is overwritten. Anything kept pending
   is reported and the command exits nonzero. An existing draft (judged from the YAML) is
   kept unless `--force`, which moves the old drafts.json aside. Run artifacts go to `<run>/clips/clip<I>/drafts.json` and
   `<run>/clips/episode/drafts.json`, each with a `slice_sha256` so a changed transcript
   slice is flagged on rerun.
   **The current publishers do not read `drafts`.** They build copy from the
   shared `templates.*` strings, so wiring them to per-clip drafts is a
   separate change. `publish-clip-youtube` titles every clip (16:9 and Short)
   `Episode N | Clip M | Guest Name | Title at Company` (`posting.clip_youtube_title`), never from
   `clips[].overlay_text`; the drafts prompt pins `youtube_short_title` to the same string.
4. `podcast thumbnail EPISODE` renders D1 (red) and D2 (blue, the only one published) for the episode through
   `design/gen_sib_exports.py` (loaded via `design/gen_clip_thumbnails.py::load_exports`),
   then the clip quote cards for every clip whose quotes were reviewed (see step 5). Neither the D1/D2
   thumbnails nor the clip cards carry a red pill by default; to draw one on both, set
   `youtube.thumbnail_badge` in the metadata YAML (printable ASCII, 1-12 characters). A clip that fails
   (missing or bad `quotes.json`, or a render error) is reported, the other clips still render,
   and the command exits 2 for an unsafe base or corrupt file (see step 5).
5. `podcast clip-thumbnail EPISODE [CLIP]` renders only the clip quote cards. Quotes are pending
   until a person reviews them with `podcast posts EPISODE --drafts`, which records a digest of that
   exact `quotes.json` content. Changed quotes need a new review. `--yes-new` renders unreviewed quotes
   and needs a terminal. Exit 0 when rendered; 1 when a clip failed to render or quotes are unreviewed;
   2 for a refusal or bad data (unsafe artifacts base, unreadable `quotes.json`).
   `thumbnail` runs the main-episode job first, then the clip cards. It exits 0 when there is nothing
   to render yet (no run dir or no `clips.json`; it prints `clip cards skipped: <reason>`), 1 when quotes
   exist but are unreviewed or a card failed to render, and 2 for an unsafe base or a corrupt
   `clips.json`/`quotes.json` (the other clips still render first). `--main-only` skips the clip cards.
   Design tool: `design/gen_clip_thumbnails.py` renders a `quotes.json` by hand. It refuses a file that
   is not marked reviewed: pass `--i-reviewed-these`, or put a top-level `"reviewed": true` in the file.
   This is a guard against a careless run, not a security boundary.
6. `podcast describe` writes `episode.long_description_pending` and `podcast chapters` writes
   `chapters_pending`. Live `episode.long_description` and top-level `chapters:` change only when
   `podcast posts EPISODE --promote` applies reviewed text (`--replace` to overwrite a live value).
   Pending text is replaced only with `--force`, which archives the previous artifact first.
   Both re-read the YAML at write time, so a hand edit made during the model call is kept.
   Chapters must start at 00:00:00, increase strictly, be at least 10 s apart, and fall inside
   the episode. The YouTube publisher reads both fields.

`--prompt-only` writes the prompt packet to `<run>/clips/.../prompts/` and does not call the model.

Model output is parsed as JSON and checked by the validators above. A rejected
output gets one retry with the errors appended. If the second output is also
rejected the command exits 1 and writes nothing for that item.

YAML caching (`podcast clips`): fields the publishers already read
(`clips[].timestamp_start/timestamp_end`, `quote_starts_with/quote_ends_with`,
`description`, `overlay_text`). Empty fields are filled from the sheet. A
non-empty YAML value is kept and a warning prints if it differs, so hand edits are never overwritten.
Writes go through one atomic helper (temp file, fsync, rename; the original file's mode is kept,
and a symlink target is replaced in place) shared with `fetch_show_notes`. Read-modify-write
sections hold an exclusive lock on `<file>.lock`. PyYAML drops comments, as before.
Clip definitions are cached as top-level `clips:`, not under `episode:`,
because `_publish_helpers.clip_meta` and `posting.py` read them there.

## Two-phase publishing

Episode and clips publish on independent schedules. Within each phase,
the upload-the-asset commands are split from the social-announcement
commands so the producer can stagger them as needed.

### Phase A — Episode launch (day 0)

| Step | Command | What it does |
|------|---------|--------------|
| A0 | (manual) | **Reverse-engineer the show notes** — see below |
| A1 | `publish-episode-spotify <N>` | Browser-uploads master video → Spotify for Creators (host). Spotify auto-distributes to Apple/Amazon/iHeart via RSS. |
| A2 | `publish-episode-youtube <N>` | YouTube Studio (browser, not Buffer) uploads the master video with the D2 thumbnail. Dry run unless `--upload`. Its id is recorded only after verification. See `sib-youtube-publish`. |

A typical day-0 flow: A1 first (waits up to 10 min for transcode →
saves Spotify URL into metadata YAML), A2 next (saves YT URL into
metadata YAML), then A3.

### Step A0 — Capture show notes BEFORE editing Spotify (mandatory, automated)

**The Spotify dashboard description field is destructive on save** — the
edit script replaces the entire description with whatever it renders
from the metadata YAML. There is no version history, no undo. If
`episode.show_notes` is empty when the script runs, all existing show
notes / links in Spotify are gone after the save.

`publish-episode-spotify` (and the underlying `spotify_cloak.py`) hard-
**gate on this**: if `episode.show_notes` is empty in the YAML when the
script starts, it:

1. Reads the `youtube` id from the matching Hugo `episode<N>.md` and
   fetches the YouTube video description (extracts
   `ytInitialPlayerResponse.videoDetails.shortDescription`).
2. Parses the description's "Show Notes and Links Mentioned" section
   (or the block after the Stitcher subscribe link, for episodes that
   skipped the header) into `{heading, urls: [...]}` entries.
3. Writes the parsed entries back into the YAML under
   `episode.show_notes:`.
4. If parsing finds **zero** show notes, the script ABORTS with a
   clear error. Every SIB episode is expected to have show notes; an
   empty result is almost always a parser miss, not a real empty.

Library: `scripts/podcast_lib/fetch_show_notes.py` — `populate_show_notes(num)`
is the entry point. CLI for ad-hoc use:

```bash
python3 -m scripts.podcast_lib.fetch_show_notes 2          # auto-populate
python3 -m scripts.podcast_lib.fetch_show_notes 2 --force  # overwrite existing
```

Override (rare): pass `--allow-empty-show-notes` to `publish-episode-spotify`
when an episode genuinely has no links. Default is to refuse.

**Spotify description and its ~4000 ceiling.** The upload and the edit script (`spotify_cloak.py`, also run by
`spotify_batch.py`) send the same text as YouTube (`youtube_description.spotify_html`): `<p>` paragraphs with
`<a href>` links. Spotify silently ignores a save over about 4000, and the markup is taken to count, so the run is
refused when EITHER the text (breaks counted) or the HTML exceeds 4000. Shorten the guest bio or the links.

The edit script also refuses, before it opens the episode, when the description cannot be built (no
`youtube.guest_bio` or `episode.long_description`; this is the case for Episodes 0 to 43 today) or when a URL of
`episode.show_notes` would not be linked in it. Add the missing parts to the metadata; do not work around it.

**Episode art (the per-episode square Spotify cover) uses the D2
variant — `design/generated/Episode<NN>/d2/podcast-cover-3000x3000-blue.png` (gitignored render).**
The script uploads that file as Spotify's "show art" on each episode
to match the D-series (DOAC-style) branding used on YouTube thumbnails.
Hugo's `episode_image` front-matter still points at the W1 variant for
the website — only Spotify gets D2. The video thumbnail (1920×1080) is
the D2 variant too: `design/generated/Episode<NN>/d2/thumbnail-youtube-1920x1080-blue.png`, on YouTube and on
Spotify. Every thumbnail and cover uses the blue highlight, never red.

### Phase B — Clip drip (6–12 months later, per-clip)

| Step | Command | What it does |
|------|---------|--------------|
| B1 | `publish-clip-youtube <N> <CLIP> --publish-at ISO` | Buffer posts the vertical clip (`SIB_E<N>_clip<I>V.mov`, hosted on Drive) as a YouTube Short (≤ 3 min, categoryId 22 unless the YAML says otherwise, not made for kids). |
| B2 | `publish-clip-socials <N> <CLIP> --publish-at ISO [--variants V,H]` | Each clip variant (`…V.mov` and `…H.mov`) → a video post on each connected social channel: the LinkedIn company page only (Buffer account a; the personal profile is posted by hand and is never a clip target), X and Instagram (account b), Facebook once connected. A variant that breaks a platform's length, size, aspect or text limit is skipped for that platform with the reason (`scripts/podcast_lib/platform_limits.py`). |

B1 and B2 can run on different `--publish-at` dates — e.g. YT Shorts
Monday, social cross-post Wednesday — or both at the same time. Each
command is independent.

Phase A does **not** require any clip files on disk; the publish-clip-*
commands only check for `SIB_E<N>_clip<I>V.mov` / `…H.mov` when they're invoked.
An episode can launch at month 0 even when its clips won't be cut for
half a year.

## Distribution prerequisites (`publish-*`)

Before any `publish-*` command will work:

1. **Buffer keys and channels** (clips B1/B2): two accounts, one key each, in
   `scripts/podcast_lib/.env` (see `.env.example`). Account a: `CHAD_TINDEL_NET_BUFFER_API_KEY`
   (`BUFFER_API_KEY` is a legacy fallback). Account b: `CHAD_SOFTWAREINBLUE_COM_BUFFER_API_KEY`.
   Account a's channels must be connected in Buffer: YouTube `softwareinblue`, LinkedIn page
   `softwareinblue`, The LinkedIn personal profile is not a clip channel. Account b's: X `softwareinblue` and
   Instagram `softwareinblue`. Facebook (account b) is optional: when it is not connected the run
   says "not connected" and carries on. Channels are matched by service, type and name, never by a
   hard-coded id; a missing required or ambiguous channel refuses that account and names it. Check
   with `python3 -m scripts.smoke_buffer_readonly --run` (two read-only calls on account a, prints names only).
2. **Drive hosting** (clips B1/B2 only): the `gws` CLI; the account chain is `SIB_DRIVE_GWS_CONFIGS` (default gmail, then elastic; the next one only with `--allow-fallback-account`)
   (`~/.config/gws-elastic-ctindel`) must be signed in. Clip files go to the `Software_in_Blue`
   folder, owned by ctindel@elastic.co, under `Episode<NN>/`. Sharing makes a file public for good.
3. **`.env` populated**: copy `scripts/podcast_lib/.env.example` →
   `scripts/podcast_lib/.env` and fill the two Buffer keys, `SPOTIFY_EMAIL`, `SPOTIFY_PASSWORD`.
4. **Spotify profile logged in** (Spotify only): the uploader uses cloakbrowser and the saved profile
   `~/.cloak-profiles/spotify-creators`. Check with
   `python3 podcast.py publish-episode-spotify <N> --test-login` (headless); if it says the profile is not
   logged in, the owner runs `python3 podcast.py publish-episode-spotify <N> --login` in a terminal with a
   display, logs in (2FA included) and presses Enter.
5. **Per-episode metadata YAML** exists at
   `episodes/Episode<NN>/SIB_E<NN>_metadata.yaml` and is filled out (see
   ep45 for the canonical shape — `posting.py` reads from there).

### YouTube Studio sign-in (A2, browser automation)

`publish-episode-youtube` uploads through YouTube Studio
(`scripts/podcast_lib/youtube_studio.py`), not the YouTube API and not Buffer.
It uses its own browser profile at `~/.config/sib-youtube/profile` (0700).

1. Sign in once, by hand: `python3 -m scripts.podcast_lib.youtube_studio login`.
   A headed window opens at studio.youtube.com; sign in there. The script never
   types, stores or reads Google credentials or cookies.
2. `python3 -m scripts.podcast_lib.youtube_studio check-login` exits 0 when
   signed in, 75 when not (run `login`), 76 when Studio needs a channel
   (set `SIB_YOUTUBE_CHANNEL` in `scripts/podcast_lib/.env` to the channel id,
   `UC...`, for an account with several channels).
3. Risk: YouTube's Terms of Service and Google's sign-in policies restrict
   automated access. The Studio UI can change without notice and the account
   can be restricted. The `sib-youtube-publish` skill has the full note.

### Buffer client and Drive hosting

`scripts/podcast_lib/buffer_client.py` is the Buffer MCP client (JSON-RPC over httpx). Reads
(`get_account`, `list_channels`, `list_posts`, `get_post`) back off on HTTP 429 by `Retry-After`.
`create_post` is the only write and is never retried. Before a write, the flow checks the
gate, the channels, whether the YAML already holds an id, the scheduled-post cap, and
duplicates. An id is written to the YAML only after Buffer returns one, and an existing id is
never overwritten. The key never leaves the process.

Each Buffer account is a separate client with its own key, plan cap and channels. `publish-clip-socials`
runs them one after the other (`buffer_publish.execute_accounts`): a refusal on one account is reported and the
other still runs; a failure with an unknown state (a write that may have happened, or an error after a write began)
stops the accounts after it, which are reported as not attempted. Ledger keys are per channel and variant: account a keeps the names
recorded before (`linkedin_page_V`), account b is prefixed (`b_x_V`), and each entry records its account.
A rerun skips every recorded post on both accounts; a pending marker stops only the account it belongs to.
`drive_share` checks scheduled posts on both accounts before it unshares a file.

`scripts/podcast_lib/drive_share.py` hosts clip files. `plan` lists what would be uploaded and
made public (dry run). `share EPISODE --clips N --variants V,H --share` uploads and makes them
public (needs a person at the terminal). `unshare FILE_ID` removes the public link. `probe URL`
checks that a direct link returns `video/*` and not an HTML page. Every share is recorded in
`~/.config/sib-buffer/shares.json` (0600).

**Caveats:** a shared file stays public. Whether Buffer fetches a `.mov` through the direct
link (large files can return an HTML interstitial) is unverified until a real post is tested
with `probe` first.

### Generated assets sync (`sync-assets`)

`scripts/podcast_lib/asset_sync.py` copies an episode's generated tree (`design/generated/Episode<NN>/`)
one way to the local archive (`~/Documents/Business/Software_in_Blue/Episode<NN>/generated/`) and to
`Software_in_Blue/Episode<NN>/generated/` on the Elastic Drive. `sync-assets EPISODE | --all
[--local-only|--drive-only] [--go]`. Dry run is the default and calls nothing and writes nothing.
`--go` runs; a second run is refused while one holds the lock. The same sync is the `sync_assets` release step: it runs with no go, after thumbnails and the site images, and nothing waits for it. A failure names its link and fails only that step.

Drive copies are private: the sync never changes a permission. Each upload is checked against the
size and md5 Drive stores, and a file is recorded in `~/.config/sib-buffer/asset-ledgers/` (0600)
only after that check. A rerun uploads only files whose sha256 changed. Nothing is ever deleted on
either side. A failure stops the run and names the link (`local_copy`, `drive_auth`,
`drive_folder`, `drive_upload:<path>`, `verify:<path>`, `ledger`; `plan` for a refusal while planning, with no absolute path in the message); rerun after fixing it. The first real sync of an episode is run by hand, `python3 podcast.py sync-assets <N> --go`, before the release engine's `sync_assets` step is relied on: a long first upload holds the episode's release lock while it runs, so every other release command for that episode waits (exit 3) until it finishes.

**Caveats:** the initial full sync is about 6,900 files and 2.8 GB. It is resumable (the ledger is
written after each file), but the dry run counts Drive work from the ledger only, not from Drive.
Real gws upload, update and md5 behaviour is unverified until the first `--go` run.

### Spotify for Creators upload (browser automation)

`scripts/podcast_lib/spotify_cloak_upload.py` drives `https://creators.spotify.com` with cloakbrowser and the
saved login profile (the old agent-browser uploader `spotify_browser.py` is stale and unused). There is no Spotify upload API. **Spotify ToS prohibits automated access**; do not fan this out.

`python3 podcast.py publish-episode-spotify <N> --video V --cover C [--publish-at ISO]` runs:
1. Open the show's Episodes page with the profile; not logged in: exit 2 with the `--login` instruction.
2. Click New episode, upload the master video through `#uploadAreaInput`, wait for upload and transcode (polls
   every 15 s, progress at most once a minute, gives up after 90 minutes).
3. Fill title (Hugo page title, else `episode.hugo_title`), description (the YouTube description as HTML
   paragraphs with links, refused when the text or the HTML exceeds 4000), episode number, season (if present), explicit
   off, cover (D2), and the 16:9 video thumbnail (D2, the same file as YouTube; `--thumbnail`). A stored image in
   the thumbnail list is deleted and replaced. If the thumbnail cannot be set the run stops before Next
   (`--allow-no-thumbnail` saves without it and prints `THUMBNAIL NOT SET`).
4. With `--publish-at` (Eastern wall time; an offset in the value is honored) set Schedule, filled in the
   zone the form reports (it says "All times are local") and print `SCHEDULED FOR: ...`; without it, Save as draft.
5. Read back title, description and schedule, re-check that the time is at least 10 minutes ahead right now,
   click the final button, print one JSON line with `episode_url`.

Never clicked: anything that deletes or publishes, with one exception (the stored image in the wizard's thumbnail
list and its confirm dialog). The final button must read exactly `Schedule` or `Save as draft`. Any unexpected screen stops the run (exit 1) with the page text and a screenshot in
`--stop-dir` (default `/tmp/spotify_upload_stops`). If the final click happened but was not confirmed, the
message says so: check Spotify for Creators before re-running.

## How to invoke

Run from repo root with `python3 podcast.py <subcommand> ...` (or `./podcast.py` after `chmod +x`).

Examples:

```bash
# Default backend (whisperx, CPU on Apple Silicon — slow)
python3 podcast.py transcribe Episode43

# GPU-accelerated transcribe on Apple Silicon via mlx-whisper.
# Only the transcribe stage runs on MLX/GPU; alignment + diarization
# fall back to the WhisperX backend (those already use MPS).
python3 podcast.py transcribe Episode43 --backend mlx

# Backgrounded run with explicit progress file (skill polls this path).
python3 podcast.py transcribe Episode43 --backend mlx \
  --progress-file /tmp/sib_transcribe_progress_episode43.txt \
  > /tmp/sib_transcribe_episode43.out 2>&1 &

python3 podcast.py status Episode43
python3 podcast.py label Episode43 SPEAKER_00=Chad SPEAKER_01=Steve
python3 podcast.py subtitle Episode43
```

### Multi-episode batches — RUN SERIALLY

Running multiple `transcribe` jobs in parallel on the same workstation
will exhaust RAM/GPU memory and can hard-lock the box (this has bitten
us — five concurrent runs took the machine down). For a batch like
"transcribe Episodes 41–45":

1. Stage all source MP4s locally first (e.g. into `/tmp/EpisodeN/`).
2. Loop one at a time. Block on each before starting the next:
   ```bash
   for n in 41 42 43 44 45; do
     python3 podcast.py transcribe Episode$n --backend mlx \
       --progress-file /tmp/sib_transcribe_progress_episode$n.txt
   done
   ```
   Or, if backgrounding so you can monitor: launch one, poll the
   progress file until the run exits, then launch the next.
3. Never `&`-fan-out the whole loop. One in flight at a time.

## Watching progress on a backgrounded transcribe

`podcast transcribe` is long-running (≈30 min wall time per hour of audio
on CPU; longer under contention from parallel runs). Whisper itself emits
no per-chunk log output, so when a run is backgrounded the .output file
stays static between stage transitions.

To make progress observable, the CLI auto-creates a single-line progress
file at:

    /tmp/sib_transcribe_progress_episode<N>_<pid>.txt

Override with `--progress-file PATH`. The path is printed at run start so
the user (and the skill) can copy it. Each WhisperX progress callback
atomically rewrites the file with one line of the form:

    transcribe   42.0%  elapsed 20m34s  ETA 28m20s  pid=12345  updated=2026-05-07T19:01:32

When dispatched as a background task, the skill MUST:

1. **Print the progress-file path** to the user immediately after launch
   so they can `cat` or `watch -n5 cat …` it from any other shell.
2. **Poll it periodically** (e.g. every minute or two) and surface the
   current line to the user — `cat /tmp/sib_transcribe_progress_episode<N>_<pid>.txt`
   is enough; one line out, no parsing needed.
3. Treat absence of the file as "stage hasn't reached its first
   progress callback yet" — don't error out; report "warming up" and
   try again shortly.

The same data also lands in `metadata.json` under `transcribe_progress`
and `align_progress` keys (with `fraction`, `elapsed_s`, `eta_s`,
`updated_at`). `python3 podcast.py status <Episode>` reads those keys
and prints a friendly progress line, so it's a higher-level alternative
when you don't have the PID handy.

### MLX backend caveat — progress file stays empty during transcribe

`mlx-whisper` does not expose a per-chunk progress hook, so when running
`--backend mlx` the **progress file remains absent for the entire
transcribe stage**. The progress file *does* get written during the
alignment stage (which runs through WhisperX). For MLX, the live signal
is the tqdm bar mlx-whisper writes to stdout/stderr — capture the run
log and tail-strip carriage returns to read the latest line:

```bash
tail -c 800 /tmp/sib_logs/episodeN.out | tr '\r' '\n' | grep -v '^$' | tail -1
```

Without `tr '\r' '\n'`, plain `tail -1` returns the *first* tqdm line
(everything is one big "line" terminated only by `\r`). Always pipe
through `tr` when surfacing tqdm progress.

### Monitor pattern — polling a backgrounded transcribe

Combine the progress file (when populated), the tqdm log tail
(MLX), and the on-disk artifact state. Drive it with a Monitor task
that ticks every 60s and exits naturally when the worker PID dies:

```bash
PID=<pid_from_launch>
PROG=/tmp/sib_transcribe_progress_episodeN.txt
LOG=/tmp/sib_logs/episodeN.out
ART=/tmp/sib/artifacts/EpisodeN
while kill -0 $PID 2>/dev/null; do
  sleep 60
  ts=$(date +%H:%M:%S)
  if [ -f "$PROG" ]; then p=$(cat "$PROG")
  else p="(progress-file empty — mlx transcribe stage has no callback)"
  fi
  l=$(tail -c 800 "$LOG" 2>/dev/null | tr '\r' '\n' | grep -v '^$' | tail -1 | cut -c1-180)
  stage=$(ls "$ART"/*/transcript*.json 2>/dev/null | xargs -I{} basename {} | tr '\n' ',' | sed 's/,$//')
  echo "[$ts] EPN prog: $p"
  echo "       last_log: $l"
  echo "       artifacts: ${stage:-audio.wav only}"
  grep -E "Traceback|Transcription failed|Alignment failed|Diarization failed|Killed|OOM|Error" \
    "$LOG" 2>/dev/null | tail -1
done
echo "[$(date +%H:%M:%S)] EPN PID $PID exited"
tail -c 1500 "$LOG" | tr '\r' '\n' | tail -8
echo "EPN_DONE"
```

Hand that to the `Monitor` tool with a 1-hour timeout. Each `echo`
becomes a chat notification on its own ~60s schedule. The grep
alternation must cover **failure signatures**, not only success — a
crashed worker should still emit a line. When the loop exits the
sentinel `EPN_DONE` is emitted, signaling "safe to launch the next
episode" for serial batches.

## Error handling — STRICT

**On any non-zero exit code from `podcast.py`:**
1. Surface the full error message to the user verbatim.
2. Ask the user how they want to proceed.
3. **Never invent filenames.** Never silently retry with different paths or arguments.
4. If the error is about a missing `*Final*.mp4`, ask the user to confirm the path or pass `--file`.
5. If the error is about a missing `HF_TOKEN`, point them to `.env.example`.
6. If the error is about ffmpeg, point them to `brew install ffmpeg` (Mac) or `apt install ffmpeg` (Linux).

## Outputs

The CLI writes audio artifacts to `/tmp/sib/artifacts/Episode<N>/<YYYYMMDD-HH:MM:SS>/`:
- `audio.wav` — 16kHz mono extract
- `transcript.json` — canonical source of truth (WhisperX-shaped: language + segments + word-level timestamps + speaker labels)
- `transcript.srt`, `transcript.vtt`, `transcript.txt`, `transcript.md` — derivatives
- `transcript.raw.json`, `transcript.aligned.json` — stage checkpoints (resume-friendly)
- `speakers.json`, `metadata.json`

Design inputs are committed under `hugosite/static/img/episode/Episode<N>/`:
- `headshots/<slug>-nobg.png` — BG-removed guest headshots
- `illustrations/SIB_E<N>_Balloon_no_overlay.png` — AI-generated balloon scene (from ChatGPT)
- `illustrations/SIB_E<N>_Balloon_with_overlay.png` — same with the wordmark added by `design/add_wordmark_overlay.py`

Renders are not committed. They go to the gitignored `design/generated/Episode<N>/<variant>/<size>.png` (D1 and D2 names end in `-red.png` / `-blue.png`; clip cards under `clips/`). Only the two images the site links are copied into the tracked tree, to `hugosite/static/img/episode/Episode<N>/w1/` (`podcast-cover-3000x3000.png` and `profilepic-instagram-320x320.png`) by `python3 podcast.py publish-site-assets <N>`, which the release's `publish_site_assets` step also runs. `episode_image` in the front matter points at `img/episode/Episode<N>/w1/profilepic-instagram-320x320.png`.

## Design pipeline scripts

```bash
# Run BG removal on a guest photo (only if rembg-bg-removed PNG missing)
python3 -c "from rembg import remove; \
  open('hugosite/static/img/episode/EpisodeN/headshots/<slug>-nobg.png','wb').write( \
    remove(open('hugosite/static/img/guest/<slug>.jpg','rb').read()))"

# Add wordmark overlay to a no-overlay AI balloon scene
python3 design/add_wordmark_overlay.py <EPISODE_NUM>

# Render every (variant × size) for one episode.
# `gen_sib_exports.py` renders ALL variants in one pass — no flag needed.
# Variants the script always emits (see VARIANTS tuple in the script):
#   A-series face-forward:        a1, a2, a3
#   A-series face-forward + balloon overlay: a1w, a2w, a3w
#   C-series magazine split:      c1, c2, c3
#   W-series whimsical balloon:   w1, w2  (skipped if balloon assets missing)
#   D-series diary:               d1, d2  (file names end -red / -blue; only blue is published; red top-left pill only if youtube.thumbnail_badge is set; default none)
# All twelve variants are produced unless their inputs are missing — never
# pass a flag to "just generate c1/c3" and skip d1/d2; if the user reports a
# missing variant, check the per-variant skip messages in the script log
# rather than re-running with restricted args.
python3 design/gen_sib_exports.py <EPISODE_NUM> <GUEST_SLUG>
```

The balloon-cartoon recipe (ChatGPT prompt + image attachments) is in `design/balloon-prompt.md`. Surface it to the user when they need to produce the AI scene.

## YouTube description (published show template)

The description is the template the channel already shows on Ep41-45, rendered by `scripts/podcast_lib/youtube_description.py` (the Hugo episode page body is the same text from the same renderer, so the page and YouTube cannot drift). Block order, a blank line between blocks, empty blocks skipped:

1. `intro_hook`: one teaser question (optional). Episode-specific.
2. `guest_bio`: 1-3 paragraphs, plus an optional plug (book, donate link). Episode-specific; required.
3. `boilerplate_intro`: `Episode #N of “Can I get that software in blue?”, ...`. Show-wide.
4. `social_block`: website, Twitter, LinkedIn showcase, subscribe line, YouTube, Apple Podcasts, Spotify. Show-wide.
5. `links_mentioned_block`: `Links mentioned in the episode:` then one `Label: URL` (or bare URL) per paragraph. Episode-specific; omitted when there are none. Always last.

No chapters, TikTok line or sponsor text in a published description (`youtube.include_chapters` is false unless set).

Show-wide text (template, boilerplate, social block, links header, and the two `youtube_url` values) is edited ONCE, in the `youtube_description:` block of `episodes/_defaults.yaml`; never in an episode file or a skill. The one line that differs per target is `Youtube:`: the YouTube description uses the channel URL, the Hugo page body the `@softwareinblue` URL (both stored under `youtube_url`). Episode-specific parts come from the episode's metadata: `youtube.intro_hook` / `youtube.guest_bio` (else the paragraphs of `episode.long_description`; its first paragraph is the hook when it is a question) and `youtube.links_mentioned` (else `episode.links_mentioned`). `youtube.description_override` is the full-text escape hatch. Fields: `docs/podcast-episode-metadata.md`.

Copy the previous published episode's description as the structural reference and change only the episode-specific parts.

Ask the owner for missing episode-specific inputs (links mentioned, guest plug, confirmation of bio facts); never invent them. A missing `youtube.guest_bio` makes the build fail naming the key; intake asks `youtube_links_confirmed` (`yes`, or `none` for an episode with no links).

`podcast describe` drafts `episode.long_description_pending` (hook + bio); only the reviewed text is promoted. The drafted bio must be confirmed by the owner before it is published.
