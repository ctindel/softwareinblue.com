---
name: sib-youtube-publish
description: SIB atomic step: upload and publish the episode's master video to YouTube Studio through browser automation (the CLI is dry-run unless --upload; the release engine starts it only after a go). Use when only the YouTube publish of a release should run.
---

# sib-youtube-publish

All logic lives in `scripts/podcast_lib/release/` and `scripts/podcast_lib/youtube_studio.py`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim. The video's settings come from the episode's `youtube:` block merged over `episodes/_defaults.yaml` and its `episode.recorded_on` (`episode_meta.youtube_settings`; see `docs/podcast-episode-metadata.md`); `recorded_on` is asked at intake, never defaulted.

## Mandatory: the DRAFT READY block

MANDATORY: whenever a draft is ready for the owner's click, the assistant MUST print the DRAFT READY block (the review URL, the checklist, what to click, and what happens next) and must not ask the owner to find the link. Copy the block from the command's output as it is. `publish-episode-youtube` prints it after a private upload or a private resume; the same text comes from `scripts/podcast_lib/publish_handoff.py`.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only youtube_publish --json
```

## What it does

Starts `podcast.py publish-episode-youtube <N> --visibility=… --video=… --thumbnail=… --upload` detached. The upload is YouTube Studio browser automation (cloakbrowser, Playwright), not the YouTube API and not Buffer. Without a go grant the step only prints a preview: the exact command with `--upload`, the title, the visibility, the publish time (`now` or the scheduled time), the video path, the video root (when one is passed), the thumbnail path, the start of the description and the chapter count. When the master video is outside `episodes/`, the command also carries `--video-root=<episode folder>`, taken from the validated `episode_folder` intake answer; the approval digest binds that root. A go approves that preview. A go is for one start only and is spent when the start is recorded.

Before a go can be given, `youtube_logged_in` (the intake item) runs `check-login`. It must pass.

The child command:

- Opens Studio in its own profile (`~/.config/sib-youtube/profile`, 0700) and uploads the file, title, description, thumbnail and "not made for kids", sets "Title and description language" under Show more from the metadata's `youtube.language` (a small explicit tag-to-label map; an unknown tag is refused before any browser opens; if no language can be resolved at all the step is skipped with a loud `language NOT set` line and the handoff says to set it by hand; a box that already shows the label is not clicked; the box's whole text must equal the label on read-back; the option labels are unverified against a live Studio page), then sets visibility (or schedules), then clicks Done.
- Reads the video id from the share link.
- Verifies it: oEmbed must answer 200 for a public video; for private, unlisted or scheduled videos the title is read back on the Studio video page.
- Only after verification writes the id to `episode.links.youtube_full` in the metadata YAML and to the Hugo episode page. If verification fails it records nothing and prints the id, so the upload is not lost.
- Does not set tags yet. The plan prints them and says they are not applied.

Skipped automatically when the title is already on the channel.

## Sign-in (a human, once)

The one step only a person can do:

```bash
python3 -m scripts.podcast_lib.youtube_studio login
```

A headed window opens at studio.youtube.com. Sign in there. The script never types, stores or reads Google credentials, and it never reads cookies from the profile. `check-login` is the headless check. When it fails, intake shows `youtube_logged_in` as invalid with that command. Relay the message to the user and stop.

## Channel

If the Google account has several channels, set `SIB_YOUTUBE_CHANNEL` in `scripts/podcast_lib/.env` to the channel id (`UC…`). Without it the upload goes to the account's default channel. Studio's channel chooser is detected and stops with exit 76. A multi-channel account that Studio does not show a chooser for is not detected, so set the variable for those accounts.

## Exit codes

| Exit | Meaning | What to do |
|------|---------|------------|
| 0 | done | report the printed lines; go to the next step |
| 3 | waiting / running; also a selected step queued behind a wait outside the selection, or another release command holds the lock (`wake_in` 60) | run the same command again after `wake_in` seconds |
| 5 | needs the user; also `youtube_logged_in` (child exit 75 or 76) | relay the message; for 75 the user runs the `login` command in a terminal, then runs `sib-intake`, then this command again |
| 4 | blocked (integration pending) | relay the printed message verbatim; stop |
| 1 | failed | relay the printed message verbatim. It names the step that failed and, for a browser failure, a snapshot folder under `~/.config/sib-youtube/snapshots/EpisodeNN/` (screenshot and redacted text; folders older than 14 days are deleted on each run). Check YouTube Studio for a copy of the upload before any retry |
| 2 | no state file, bad arguments, or a refused `go` | read the printed message. Only if it says `No release state` run `python3 -m scripts.podcast_lib.release init <EPISODE>`; otherwise fix the arguments. `refused: ... needs a human` means the user must run that command in a terminal (see `sib-intake`) |

A step that started and then failed is not retried by `retry` unless `--force` is given (after checking YouTube Studio for a duplicate). A go is revoked by any start, so the user approves again.

## Risk: ToS and bot detection

Automating YouTube Studio is against YouTube's Terms of Service and Google's sign-in policies. This step drives the show's own channel from one machine, with a persistent profile, the same stealth Chromium as the Spotify batch, and a headed human login. Even so:

- Google may block or challenge the sign-in. A signed-out result (exit 75) is the expected outcome after a challenge, not a script bug.
- The Studio UI changes without notice. The labels are in one `SELECTORS` table in `youtube_studio.py`; a missing element is a failure with a snapshot, never a retry with another selector.
- Keep the upload rate low: one upload per episode, no batch loops.
- If the account gets a warning or a restriction, stop using this step. The YouTube Data API module was removed; choosing another route is a human decision.

## Times, gates, and limits

- `--publish-at` without an offset is America/New_York, the show's zone. The browser runs in that zone too. The exact time is confirmed by the "Video scheduled" dialog. The read-back then needs the edit page sidebar to say Visibility / Scheduled and the video's Content-list row (its id and exact title) to read Scheduled with the planned date (Eastern); a Public, Private, Unlisted or Draft row, another date, or no row fails. The thumbnail label is waited for up to 60 s. The plan prints the instant in Eastern and in UTC.
- A public or scheduled upload needs a person at a terminal (`human_gate`), unless the release engine started the command (`SIB_RELEASE_CHILD`). The CLI checks only the shape of that marker and does not read the engine's state. Anyone who sets it by hand gets past the gate. The gate stops unattended runs, not deliberate ones.
- An episode that already has a YouTube id (`episode.links.youtube_full` or the Hugo `youtube` field) is refused with exit 2 before any upload.
- `--video` must be an `.mp4` under `episodes/`, with no symlink in the path. The thumbnail must be a `.png` or `.jpg`, 2 MB at most.
- `--video-root DIR` (or `SIB_VIDEO_ROOT`; the option wins) allows one more folder for the video, for a master kept outside the repo (for example `~/Documents/...`). The video must be a `.mp4` or `.mov` with `Final` in its name, a regular file, not a symlink, and its real path under the root's real path. The root must be an absolute path to an existing directory that is not a symlink, is owned by you, is not `/`, `/Users`, `/tmp`, `/private/tmp` or your home folder itself, and has at least three path components. It must not be or contain the repo (the repo itself, its parent, `~/src`), and must not be inside the repo unless it is the repo's `episodes/` folder (which needs no option). These folder rules compare by identity (device and inode), so a case alias (APFS) or a `/System/Volumes/Data/...` spelling of the repo, a folder in it, or your home folder is refused too; the string comparison is a second layer. A root path with `..` is refused. It must not be writable by its group or by others: `0o755` or `0o700` is fine, `0o775` and `0o777` are refused (`chmod 755 <folder>`). The engine applies the same root rules to the intake `episode_folder` and refuses it before any command is built if it is the repo or inside it. Upload: the checked path is resolved, and the file's device, inode and size are re-checked immediately before the path is given to the browser; a change refuses the upload with nothing uploaded. Limits: the browser opens the path after that re-check, so a swap in that short window is not closed (bounded; the owner-only root limits who can do it); the re-check compares identity and size, not content; setgid and sticky roots are accepted; a hard link inside the root to a file outside it is accepted (same user only). The root does not change the gates: a public or scheduled upload still needs a person (or the engine's one-time token), and `--video-root` does not discover the video, so pass `--video` too.
- The Studio labels, the visibility text, the schedule text, and the thumbnail element are unverified until the first live run. A mismatch is a failure with a snapshot.
- Announcement dialogs over the upload (for example "You're all set / Got it", seen in the Episode 46 live run) are closed and logged as `[youtube] dismissed-interstitial: <heading>`, but only when every visible button is one of Got it, Dismiss, No thanks, Not now, Close and no Publish, Save, Delete or similar word is in the dialog; the Upload dialog is never closed. Any other dialog fails the step with a snapshot and no click. If the file was not accepted, it is chosen again once, and only when no upload has started. Each dismissal is printed, so a run that needed one shows it in its output.

## Watching an upload (--headed)

`--headed` (or `SIB_YOUTUBE_HEADED=1` in the environment; the option wins) shows the Studio browser window while the upload runs, so the owner can watch it. It changes the launch mode only: the same steps, clicks and checks run, and no gate, video-root rule, dialog allowlist or wizard rule is relaxed. A loud line says the window is visible. Do not click in the window while the upload runs. The window stays open until the command returns. `--headed` with `--dry-run` does nothing extra. The release engine never passes `--headed` and never gives its child the `SIB_YOUTUBE_HEADED` variable; a run started by the engine ignores both and stays headless. Without `--headed` nothing changes.

## Finish an existing draft (--resume-video-id, no upload)

Use this when the video is already in Studio as a private draft and the automation did not finish it. It uploads nothing and chooses no file, so the large master is not sent again. `<VIDEO_ID>` is the 11 characters in the video's Studio URL. `SIB_YOUTUBE_CHANNEL` (`UC...`) must be set, because the page's channel is checked against it.

```bash
# plan only: opens nothing, changes nothing
python3 podcast.py publish-episode-youtube <EPISODE> --resume-video-id <VIDEO_ID> --dry-run

# (a) private, fill only: title, description, thumbnail, audience, language, Private, Save. Records nothing.
python3 podcast.py publish-episode-youtube <EPISODE> --resume-video-id <VIDEO_ID>

# (b) public, unlisted or scheduled (--publish-at): the same gate as the upload. Run it in a normal terminal window
# (not a Claude `!` command). Only a verified public or scheduled result is recorded.
python3 podcast.py publish-episode-youtube <EPISODE> --resume-video-id <VIDEO_ID> --visibility public
```

- Refused before any browser opens: an id that is not 11 characters; `--video`, `--video-root` or `--upload` with it; an unlisted, public or scheduled run without a terminal (stdin and stdout must be TTYs and `SIB_UNATTENDED` not `1`); a second video id already recorded for the episode. The gate is a terminal check only; no typed confirmation is required. Nothing is typed for the public run.
- The draft proof is structural and comes before any edit. The Content list at `studio.youtube.com/channel/<SIB_YOUTUBE_CHANNEL>/videos/upload` must load at exactly that channel's path, and exactly one row must link this video (an anchor whose path is `/video/<ID>/edit`), whose cells, other than the title (the first cell), are: exactly one cell reading `Draft`, and the rest empty, a date or a duration, with no published-like word (Public, Unlisted, Private, Scheduled, Premiere, Published, views, subscribers). Every `/video/` link in the row must be this video, on a relative or `studio.youtube.com` address. Titles and descriptions are never evidence. The list is waited for (up to 60 s) before it is judged. If the list is not as expected (no rows, two rows for the id, a row reading `Draft • Scheduled`, the wrong channel, a redirect to another video) the run stops before any edit, with a snapshot. Before the proof the only click allowed is a strict announcement.
- On the edit page, a readable Visibility line that says Public, Unlisted, Scheduled, Premiere or Published refuses before any change. If the Visibility wording cannot be read, a WARNING is printed and the Content list stays the only proof.
- Clicks are a fixed list (each must match exactly one element on the page): Save, the thumbnail upload control, the audience radio, Show more and the language box and its option, the visibility radio and its Done, and the title, description and schedule fields. Nothing else is clicked (no Delete, Discard, Publish or the wizard's final button). No file input is touched.
- Announcements are closed only after the channel and status are verified, and only the strict kind (see the upload section). Save, the audience and visibility radios, and the visibility editor's Done must each match exactly one element; otherwise the run stops before clicking.
- `--headed` or `SIB_YOUTUBE_HEADED=1` shows the window for resume too (the option wins). A run started by the engine refuses resume.
- After Save the page is loaded again and read back. One `[youtube] OK <field>` or `FAIL <field>` line is printed for title, description, visibility or schedule, and thumbnail. The language is read back when it is set, not after Save; the API check (`verify-youtube`) confirms it on the saved video. A FAIL stops the run and records nothing.
- Only a public or scheduled result that is verified is written to the metadata and the episode page (the same record as the upload). A private or unlisted run writes nothing.
- The release engine never uses this mode (a test asserts it), and a run started by the engine refuses it.
- Unverified until the first live run, and each one refuses safely if it is not as assumed: that the Content list shows its rows within 60 s; the cells are `role=cell`, a date reads like `Dec 6, 2026`, a duration like `0:09`, and an empty cell is empty or `-`; a count such as `0` is unknown text and refuses; that the Content list at `/channel/<id>/videos/upload` keeps the channel id as its path; that each video is a `role=row` element with an `a[href]` anchor to `/video/<ID>/edit` (not text); that the status is a `role=cell` whose text is exactly `Draft` (the case and spelling are assumed); that the title is in the first cell (live check 2026-12-22: it is NOT; cell 0 is the empty checkbox cell and the title is the second line of cell 1, so resume refuses with `unexpected cell text` until `_draft_row_problem` is changed to match; it fails safe); that Save, Done and the radios are role-named buttons and radios, each unique; that the edit page keeps its path `/video/<ID>/edit`.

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

The dry-run plan prints the full rendered description and, above it, `description blocks (block: where it came from)` (show-wide vs which episode key). Review that text before any go. A description over 5000 UTF-16 units (an emoji counts as 2) or over 5000 UTF-8 bytes (the Data API limit) is refused at render and again at the upload check, with the count and which limit.

## Next step

`sib-youtube-wait-public`
