---
name: sib-spotify-publish
description: SIB atomic step: upload and publish the episode to Spotify for Creators (dry-run unless --go). Use when only the Spotify publish of a release should run.
---

# sib-spotify-publish

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only spotify_publish --json
```

## What it does

Runs `podcast.py publish-episode-spotify <N> --video <master> --cover <d2 cover> --thumbnail <d2 16:9> --publish-at <ISO>` detached (it drives Spotify for Creators with cloakbrowser and the saved profile `~/.cloak-profiles/spotify-creators`: `scripts/podcast_lib/spotify_cloak_upload.py`; the upload and transcode wait can take up to 90 minutes; the final button is only ever `Schedule`, nothing that deletes or publishes is clicked, with one exception: the stored image in the wizard's thumbnail list) (the video, cover and thumbnail are passed explicitly, so the file the grant hashed is the file that is uploaded). Skipped automatically when the Anchor feed already has the episode. Needs `publish_at` (without it Spotify only saves a draft, which never reaches the RSS), the show-notes confirmation, and a go grant on the user's explicit yes, given by the user in a terminal (see `sib-intake`). Just before starting it re-checks that `publish_at` is still in the future, otherwise it asks for a new time. The attempt is recorded before the process starts: if the session dies in between, the next tick reports `never confirmed` and does not start a second upload; check Spotify for Creators, then `mark` or `retry --force`. `retry` without `--force` is refused once an attempt was recorded, and every retry revokes the old yes. **Logged-out profile:** the child exits 75 before touching Spotify; the engine turns that into exit 5 with the message `run: python3 podcast.py publish-episode-spotify <EPISODE> --login` (intake item `spotify_login_confirmed`). The owner runs that in a terminal with a display, logs in (2FA included), answers `yes` through intake, and then gives a new go (the old one was spent by the start). **Unexpected screens:** any unexpected Spotify screen stops the child (exit 1) with the page text (scrubbed of emails and credentials) and a screenshot under `~/.config/sib-spotify/stops` (0700); relay the message and do not retry before looking at it. **Result UNPROVEN:** after the final click the child needs positive evidence (the episode id in the URL, or the episode list showing the title once as Scheduled/Draft). If it cannot prove that it exits 1 with `final click done, result UNPROVEN: check Spotify before retrying`: the click happened, so look in Spotify for Creators first and never retry blindly (a retry can create a second episode); use `mark` if the episode is there. **Draft mode:** without `--publish-at` the wizard's Next already saves the draft (live-verified 2026-12-07: the Review step is `Review and publish` with only Back and Publish, and the Episodes list then shows the title as Draft); the driver reads the Review summary back, clicks nothing further and proves the draft from the list. The schedule path (Review step controls, the `Schedule` button) is still unverified live, so inspect a draft before scheduling. A run that dies after the upload started leaves an Untitled draft (with the media attached): continue it with `--resume-draft <id>` instead of starting again; `--allow-no-cover` saves the draft even if the cover cannot be set, and `--allow-no-thumbnail` does the same for the 16:9 video thumbnail (otherwise a thumbnail that cannot be set stops the run before Next). The 2FA path no longer exists: the uploader never reads a code. Only one Spotify browser script can use the profile at a time (a lock names the other one if it is busy). When the upload succeeds, the Spotify episode URL the child prints is recorded in `episode.links.spotify`.


## Exit codes

| Exit | Meaning | What to do |
|------|---------|------------|
| 0 | done | report the printed lines; go to the next step |
| 3 | waiting / running; also a selected step queued behind a wait outside the selection, or another release command holds the lock (`wake_in` 60) | run the same command again after `wake_in` seconds |
| 5 | needs the user | run the `sib-intake` skill, then this command again |
| 4 | blocked (integration pending) | relay the printed message verbatim; stop |
| 1 | failed | relay the printed message verbatim (it names the broken link); stop |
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

Spotify gets the same description as YouTube (the template above, `youtube` target), as HTML paragraphs with linked https URLs. When the text (breaks counted) or the HTML exceeds 4000 the upload is refused before a browser opens; shorten the guest bio or the links. A change to the description parts after a go voids that go.

## Next step

`sib-wait-anchor-feed`
