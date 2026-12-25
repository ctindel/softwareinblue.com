---
name: sib-site-deploy
description: SIB atomic step: write the episode page, commit and push the site content, trigger the Amplify build and wait for it (dry-run unless --go). Use when only the website deploy of a release should run.
---

# sib-site-deploy

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only episode_page --only site_deploy --only wait_amplify_build --json
```

## What it does

1. `episode_page`: renders `hugosite/content/episode/episode<N>.md` with the YouTube id (never overwrites a page with a different id).
2. `site_deploy`: commits only this episode's site files (episode page, guest page, images and the transcript VTT with its manifest from `publish_transcript`), refuses unless the current branch is `main`, local `main` is not behind `origin/main` (checked before committing), nothing else is unpushed, HEAD is the commit the release itself made and the push contains only this episode's site paths (never `.env`, credentials, `.pem` or state files), pushes, then adopts the Amplify auto-build of that commit or starts one with `aws amplify start-job`. The GitHub workflow and its webhook are not used. Needs the user's explicit yes, given by the user in a terminal (`go_*` answers are refused for an unattended session; see `sib-intake`). After a failed build the retry is `python3 -m scripts.podcast_lib.release retry <EPISODE> site_deploy --force`, which skips the failed build, also resets `wait_amplify_build` and `verify_podtrac_feed`, and needs a fresh yes (human only).
3. `wait_amplify_build`: polls the job until SUCCEED or FAILED (45 minute timeout).

It will not run before `wait_anchor_feed` is done: the build copies the Anchor feed into the Podtrac feed.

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

The episode page body written by this step is that same rendered text (hook, bio, boilerplate, social block, links), so the page and the YouTube description are identical by construction. The page's front-matter `Description` is a separate short summary (the `short_description`, else the hook) and is not part of that.

If the episode page already exists, this step compares its body with that render (trailing spaces and blank edges ignored) and REFUSES on a difference, naming the file and the first differing body line; the page's `youtube = ""` id is filled in only when the body matches. Fix or delete the page (it is then regenerated), or run `advance <EPISODE> --keep-page-body` to keep an existing body on purpose. Never pass the flag to get past an error you have not read.

## Asana: episode-page

When this step is done, tick its Asana release subtask (dry run first, then `--apply`):

```bash
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/episode-page            # dry run: runs the check, writes nothing
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/episode-page --apply
```

The tool completes the subtask only when its gates are complete in Asana and its own check passes, and writes an `Evidence:` line. On `refused:` relay the message verbatim; do not tick the subtask by hand. Before the push. The check reads the working tree: `hugosite/content/episode/episode<N>.md` with the metadata's YouTube id and the `/<N>` alias. The local Hugo build and `hugo server` checks are still yours to do first. See `sib-asana-tracking`.

## Asana: site-deploy

When this step is done, tick its Asana release subtask (dry run first, then `--apply`):

```bash
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/site-deploy            # dry run: runs the check, writes nothing
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/site-deploy --apply
```

The tool completes the subtask only when its gates are complete in Asana and its own check passes, and writes an `Evidence:` line. On `refused:` relay the message verbatim; do not tick the subtask by hand. After the push. The check repeats the page and guest checks on origin/main and names the commit. See `sib-asana-tracking`.

## Asana: amplify-build

When this step is done, tick its Asana release subtask (dry run first, then `--apply`):

```bash
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/amplify-build            # dry run: runs the check, writes nothing
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/amplify-build --apply
```

The tool completes the subtask only when its gates are complete in Asana and its own check passes, and writes an `Evidence:` line. On `refused:` relay the message verbatim; do not tick the subtask by hand. The check needs the live `/episode<N>/` page to embed the YouTube id and `/<N>/` to redirect to it. See `sib-asana-tracking`.

## Next step

`sib-verify-podtrac-feed`
