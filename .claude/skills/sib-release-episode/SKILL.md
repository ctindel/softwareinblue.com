---
name: sib-release-episode
description: Main SIB python3 -m scripts.podcast_lib.release workflow: runs every step from transcript to live Podtrac feed check for one episode by calling `python3 -m scripts.podcast_lib.release advance`, and keeps polling under /loop until done or failed. Use when the user says to release, ship or publish a Software in Blue episode end to end, or asks for the status of a release.
---

# sib-release-episode

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

Start it as `/loop /sib-release-episode <EPISODE>` (dynamic mode, no interval) so waits survive: YouTube processing, the Anchor RSS and the Amplify build can each take from minutes to hours.

## Mandatory: the DRAFT READY block

MANDATORY: whenever a draft is ready for the owner's click, the assistant MUST print the DRAFT READY block (the review URL, the checklist, what to click, and what happens next) and must not ask the owner to find the link. Copy the block from the command's output as it is. `publish-episode-youtube` prints it after a private upload or a private resume; the same text comes from `scripts/podcast_lib/publish_handoff.py`.

## Order (the engine checks dependencies; listed for orientation)

`sib-intake` -> `sib-prepare-content` (transcribe, clips, social drafts, thumbnails, guest page) -> `sib-publish-episode` (YouTube, wait public, Spotify, wait Anchor feed) -> `sib-publish-site` (episode page, transcript files, deploy, Amplify build, Podtrac feed check) -> `sib-retrospective`.

The site is deployed only after the Anchor RSS has the episode, because the site build copies that feed into `https://www.softwareinblue.com/anchor_podtrac_rss.xml`, which Apple Podcasts and others poll.

## Each tick

1. First tick only, when the user is present: run `sib-intake` until nothing is open (or the user stops).
2. Run exactly:

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --json
```

   Unattended loop sessions should run with `SIB_UNATTENDED=1` set once for the whole session (the user's settings.json `env` block, see the plan doc), not as a prefix on each command. Under it a bare `yes` or `--go` is refused even on a terminal; only a valid one-time token the user minted in their own terminal (`status <EPISODE> --token --for go_<step>`, then pasted into the chat and passed as `SIB_CONFIRM_TOKEN`) is accepted. Never set or unset it yourself.

3. Read `exit`, `wake_in`, `needs_user`, `notify` from the JSON and act by this table. Do not interpret step messages, do not retry on your own, do not run a step's command yourself.

| Exit | Meaning | Action |
|------|---------|--------|
| 0 | every step is done | report the step lines, run `sib-retrospective`, **do not schedule a wake** |
| 3 | waiting / running (also exit 3 `busy`: another release command holds the lock; `wake_in` 60) | `ScheduleWakeup` with `delaySeconds = wake_in` and prompt `/sib-release-episode <EPISODE>`. If `needs_user` is not empty: user present -> run `sib-intake`; unattended and `notify` is true -> one PushNotification naming the keys |
| 5 | only the user can unblock | user present -> run `sib-intake`, then step 2 again. Unattended -> if `notify` is true send one PushNotification with the `needs_user` keys and their prompts (it repeats every 4 hours while they stay open); if `wake_in` is null (blocked on the user for more than 24 hours; `note` says so) do NOT schedule a wake and tell the user once; otherwise `ScheduleWakeup` with `delaySeconds = wake_in` (1800); run `sib-retrospective` once when this state is first reached |
| 4 | blocked, integration pending | tell the user the `blocked` step messages verbatim, run `sib-retrospective`, do not schedule a wake |
| 1 | a step failed | **Exception: `sync_assets` alone.** When the only `failed` row is `sync_assets`, the release is not stopped. Relay its message verbatim (it names the broken link), tell the user `python3 -m scripts.podcast_lib.release retry <EPISODE> sync_assets` once the link is fixed, then act on the other rows as the loop would: a waiting row -> `ScheduleWakeup` with `delaySeconds = 300` and the same prompt; `needs_user` not empty -> handle it as exit 3 or 5 does; nothing waiting and nothing needed -> run `sib-retrospective` and stop. Otherwise tell the user the failed step's message verbatim (it names the broken link: Spotify publish, Anchor feed, Amplify build, xsltproc, ...) and the command `python3 -m scripts.podcast_lib.release retry <EPISODE> <STEP>`. For `youtube_publish` and `spotify_publish` that command is refused once an attempt was recorded, because the step may already have acted outside: tell the user to check YouTube / Spotify for Creators / Buffer first, then `retry <EPISODE> <STEP> --force` (it needs a fresh `go_<STEP>` from the user; a go is spent by one start, so a Spotify 2FA re-run needs a new go too) or `mark <EPISODE> <STEP>` if it did happen (`mark` works on a failed step and needs the user's terminal or a token for `mark:<STEP>`). A failed `site_deploy` build is retried with `retry <EPISODE> site_deploy --force` (human only; it also resets `wait_amplify_build` and `verify_podtrac_feed`, skips the failed build and needs a fresh `go_site_deploy`). Send a PushNotification if unattended; run `sib-retrospective`; do not schedule a wake |
| 2 | no state file, bad arguments, or a refused go | read stderr. If it starts with `No release state`: run `python3 -m scripts.podcast_lib.release init <EPISODE>`, then step 2 again. If it says `refused: ... needs a human`: tell the user the exact command to run in their own terminal; do not retry. Any other text is a usage error: fix the arguments, never run `init` for it |

## Asana release checklist

The Asana release task (`sib-asana-tracking`, "Release order") mirrors this release. Steps 1, 2 and 10 are ticked by `record-url` with their URL. Steps 3 to 9 are ticked by `python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/<step> [--apply]`, called by each step's skill once its check passes. `linkedin-text` also needs `--approved-by owner`, which is passed only after the owner approved the text. Step 11 is `verify`. Leftover subtasks of the old template are closed with `complete-step --key ep<EPISODE>/release/<old-step> --legacy-obsolete --apply`. Nobody ticks these by hand.

## Rules

- Outward-facing steps (`youtube_publish`, `spotify_publish`, `site_deploy`) run only after the user said yes to that step in `sib-intake`. Never pass `--go` on your own initiative, never run `answer go_*` yourself, never use a token (`SIB_CONFIRM_TOKEN`, `--confirm-token-stdin`) that did not come from the user's own message. The code refuses an approval unless it comes from an interactive terminal or a valid one-time token the user minted (a token also works under `SIB_UNATTENDED=1`; a bare `yes` or `--go` never does), and a grant only counts for the exact command and inputs it was shown. That is a guard against an unattended session approving itself by accident. It is NOT a security boundary: anything that can run commands as the user can get around it. Following this rule is what keeps it safe.
- `init` exit 1 means the Anchor feed could not be read, so no baseline was recorded. That is not a step: wait a few minutes and run `init` again; do not use `retry`.
- A scoped run (`--only publish-site`) queued behind a wait outside its selection exits 3, not 4; keep waiting.
- Nothing is lost if the session ends: the state is in `episodes/Episode<NN>/SIB_E<NN>_release_state.json`. Starting this skill again resumes; every step checks the outside world before acting.
- Status only: `python3 -m scripts.podcast_lib.release status <EPISODE>` (first line, and `recorded_on` in `--json`, shows the stored recording date or that it is not set; `intake` asks for or confirms it).

## Exit codes

| Exit | Meaning | What to do |
|------|---------|------------|
| 0 | done | report the printed lines; go to the next step |
| 3 | waiting / running; also a selected step queued behind a wait outside the selection, or another release command holds the lock (`wake_in` 60) | run the same command again after `wake_in` seconds |
| 5 | needs the user | run the `sib-intake` skill, then this command again |
| 4 | blocked (integration pending) | relay the printed message verbatim; stop |
| 1 | failed | **Exception: `sync_assets` alone.** When that is the only failed row, keep the loop going: a waiting row -> `ScheduleWakeup` with `delaySeconds = 300` and the same prompt; `needs_user` not empty -> handle it as exit 3 or 5 does; nothing waiting and nothing needed -> run `sib-retrospective` and stop. Otherwise relay the printed message verbatim (it names the broken link); stop |
| 2 | no state file, bad arguments, or a refused `go` | read the printed message. Only if it says `No release state` run `python3 -m scripts.podcast_lib.release init <EPISODE>`; otherwise fix the arguments. `refused: ... needs a human` means the user must run that command in a terminal (see `sib-intake`) |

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

The `youtube_links_confirmed` intake item (`youtube_publish`) must be answered by the owner before the YouTube go.

## Next step

`sib-retrospective` (always the last step of a run).
