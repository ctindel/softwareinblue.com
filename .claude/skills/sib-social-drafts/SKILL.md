---
name: sib-social-drafts
description: SIB atomic step: produce LinkedIn and social post drafts for an episode and its clips. Use when only the social drafts step of a release should run or be checked.
---

# sib-social-drafts

All logic lives in `scripts/podcast_lib/release/`. This skill never reimplements it, never edits the metadata YAML or the state file by hand, and relays command output verbatim.

## Command

```bash
python3 -m scripts.podcast_lib.release advance <EPISODE> --only social_drafts --json
```

## What it does

The drafting command belongs to the `podcast-postprocessing` skill and is not wired into the engine yet (exit 4). After the drafts exist, record it: `python3 -m scripts.podcast_lib.release mark <EPISODE> social_drafts --note "<where the drafts are>"`.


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

Social posts use the same hook, bio and links (`long_description`, `links_mentioned`); do not write different guest facts in a post than in the description. A fact the owner has not confirmed is a question for the owner, not post copy.

## Writing and checking the drafts

What each post contains (formats, grounding rules, critique checklist, hand-off): the `sib-social` skill.

## Asana: linkedin-text

When this step is done, tick its Asana release subtask (dry run first, then `--apply`):

```bash
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/linkedin-text --approved-by owner            # dry run: runs the check, writes nothing
python3 -m scripts.podcast_lib.asana_tracking complete-step --key ep<EPISODE>/release/linkedin-text --approved-by owner --apply
```

The tool completes the subtask only when its gates are complete in Asana and its own check passes, and writes an `Evidence:` line. On `refused:` relay the message verbatim; do not tick the subtask by hand. Only after the owner approved `episodes/Episode<N>/LINKEDIN-POST-TEXT.md` (on origin/main) in this conversation. Never pass `--approved-by owner` on your own judgment. See `sib-asana-tracking`.

## Next step

`sib-thumbnails`

## SIB LinkedIn page post (full episode)

The full-episode post on the SIB LinkedIn showcase page uses the same text as the episode's YouTube description (hook, guest paragraphs, show blurb, social block, subscribe links, links mentioned), exactly like earlier full-episode posts (the VA sheet's "Full Episode" rows). Check it in as the "SIB LinkedIn page post" section of `episodes/EpisodeNN/LINKEDIN-POST-TEXT.md`, next to the personal-profile post.

## Clip posts per platform

The clip post text comes from the metadata YAML templates (`clip_long` for LinkedIn, Instagram and Facebook; `clip_twitter` for X). `publish-clip-socials` checks each platform's limits before posting (`scripts/podcast_lib/platform_limits.py`, sources cited there): X 280 weighted characters (URLs count 23), Instagram captions 2200 characters, plus the video length, size and shape limits. A platform whose limit a clip breaks is skipped for that clip with the reason printed. Nothing rewrites the text to fit: when a platform is skipped, tighten the copy for that platform and rerun the dry run.
