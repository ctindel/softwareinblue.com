---
name: sib-social
description: Use when writing, rewriting or reviewing LinkedIn posts or YouTube titles and descriptions for "Can I get that software in blue?" (SIB), for a full episode or a clip/Short, or when asked to critique a SIB social draft.
---

# sib-social

How to write and check SIB social copy: LinkedIn (SIB showcase page and Chad's personal profile) and YouTube (full episodes, 16:9 clips, vertical Shorts). The release engine's `sib-social-drafts` step says *when* drafts are made; this skill says *what* they contain and how to check them.

Worked examples, all from SIB's own published posts: `references/examples.md`.

## The show and its audience

"Can I get that software in blue?" is a podcast hosted by Chad Tindel and Steve Mayzak for people in technology sales: presales, solution architecture, sales, support and professional services.

Write for that reader: someone who carries a number or supports someone who does. Before drafting, name in one sentence what that reader gets from this episode or clip (a tactic, a career lesson, a view of a market). If you cannot, read more of the transcript before writing.

## Formats

Fixed formats are kept exactly. Only the parts marked *episode-specific* are written per episode.

### 1. YouTube full episode

- **Title:** `Episode N | Guest Name | Title at Company` (from `episode.hugo_title`, e.g. `Episode 46 | Jenny White | Strategic Account Director at Televerde`). Max 100 characters.
- **Description:** rendered by `scripts/podcast_lib/youtube_description.py` from the metadata YAML. Never hand-write the show-wide blocks (boilerplate sentence, social block, subscribe links); they live in `episodes/_defaults.yaml` `youtube_description:`. Block order and rules: `sib-social-drafts` "YouTube description". Episode-specific parts:
  - `intro_hook`: one question a seller would want answered. Optional.
  - `guest_bio`: 1-3 plain paragraphs: role, company, what the company does, why this guest. Facts the guest or the owner confirmed only.
  - `links_mentioned`: links actually mentioned in the episode, confirmed by the owner.
- **Thumbnail:** the D2 blue design (`thumbnail-youtube-1920x1080-blue.png`). No badge: leave `youtube.thumbnail_badge` empty (no NEW pill) unless the owner asks for one.

### 2. YouTube clip / Short

- **Title:** `Episode N | Clip M | Guest Name | Title at Company` (the channel's published format, e.g. `Episode 42 | Clip 4 | Tanya Bragin | VP of Product and Marketing at ClickHouse`). Same for 16:9 clips and vertical Shorts. `publish-clip-youtube` builds it from the metadata YAML (`posting.clip_youtube_title`: `episode.number`, `clips[].number`, `guest.full_name`, `guest.short_title`) and refuses a title over 100 characters; shorten `guest.short_title` rather than cutting the title.
- **Description:** the `templates.clip_long` text: `In this short clip, {guest_name}, {guest_title}, joins Chad Tindel and Steve Mayzak to discuss {clip_description}.`, then the full-episode link, then the clip footer. Render it with `podcast posts EPISODE`; do not retype the footer.
- **The only episode-specific part is `clip_description`**: one lowercase clause that completes "to discuss ...", ends with a period, and says what the guest actually says in the clip (e.g. "how she allocates investments between inbound marketing and outbound marketing.").

### 3. LinkedIn clip post

The VA posts the same clip text to YouTube, TikTok and LinkedIn (VA sheet column "YouTube / TikTok / LinkedIn Text"). So a LinkedIn clip post is format 2's description, unchanged, with the clip video attached. Posted Mon/Wed through Buffer (`sib-publish-clips`), tracked in Asana (`sib-asana-tracking`). X gets the short `clip_twitter` text instead (`render_clip_post(..., short=True)`): X counts it in weighted characters, 280 at most, and Instagram captions are at most 2200 characters. A text over a platform's limit is skipped for that platform, not shortened by the tool, so the copy is the one to fix.

### 4. LinkedIn full episode, SIB showcase page

The episode's YouTube description, with one addition: `Watch the full episode: <youtu.be link>` right after the episode-specific paragraphs, so the YouTube link is the first link in the post. The show blurb names both hosts ("a podcast hosted by Chad Tindel and Steve Mayzak for people engaged in technology sales.", owner, 2026-12-08, in the YouTube description template too); after pasting, turn both names into @-mentions in the LinkedIn composer. Episodes published before that date still show the old "by and for people" sentence on YouTube and Spotify (back catalog not updated). Checked in as the `## SIB LinkedIn page post` section of `episodes/EpisodeNN/LINKEDIN-POST-TEXT.md` (Date, Time, Timezone, Channel, Attachment lines, then the text between `---` lines). Never write a separate page post.

### 5. LinkedIn full episode, Chad's personal profile

The one free-form post. Layout of `episodes/EpisodeNN/LINKEDIN-POST-TEXT.md` (same file as format 4, which follows it):

```
## Scheduled post (personal profile)
- Date / Time / Timezone / Channel lines
## Attachment
YouTube link preview for <youtu.be URL> (episode thumbnail: <file>)
## Post text
Note: retype `@Guest`, `@Company` and `@Steve Mayzak` in the LinkedIn composer ...
---
<post>
---
## Alternative hooks
1. ...
2. ...
```

The post, in first person as Chad:

- **Hook (first 1-2 lines, before "see more"):** a verbatim guest quote or a specific figure the guest gave, attributed. Not a question about "the future of sales", not "I'm excited to share".
- **Context:** "Episode N of Can I Get That Software in Blue? is live." plus 2-3 sentences: who the guest is, what the company does, the guest's path.
- **What we covered:** "What @Steve Mayzak and I talked through with her/him/them:" then 3-5 bullets. Each bullet is one concrete point from the episode, with the speaker's own numbers and short quotes. Use the guest's stated pronouns, else their name.
- **Links:** `Watch on YouTube: <youtu.be>` and `Listen on Spotify: <episode URL>`.
- **Hashtags:** 5-8 on one line, sales-audience first (`#Sales #SalesCareers ... #Podcast`).
- **Alternative hooks:** two more openings, each built on a different quote or figure.
- `@` tags are written as `@Name` and the note tells the owner to retype them so LinkedIn links them. Plain text only: no markdown bold, no emoji bullets.
- **Emojis (owner rule):** exactly three, each marking something: 🎙️ at the start of the "Episode N ... is live." line, ▶️ before `Watch on YouTube:`, 🎧 before `Listen on Spotify:`. None in the hook, on bullets, in hashtags or in the alternative hooks. The SIB page post and clip posts use their templates and get no emojis.

### LinkedIn paste order (formats 4 and 5)

The YouTube link must be the first link in the post. The owner pastes in two parts so LinkedIn builds the preview image and main link from it: part 1 ends with the YouTube link line, then a line `--- PART 2: paste after the YouTube preview appears ---`, then part 2 (everything after it). Scheduling happens natively in LinkedIn (not Buffer) because @-mentions are added by hand there.

## Grounding (every format)

1. **Quotes are verbatim** from the episode transcript (`transcript.txt`/`.json` of the episode's transcribe run). Check each one against the transcript text before it goes in a draft. Trimming is allowed only at the ends; a word left out in the middle needs an ellipsis or a rewrite as paraphrase.
2. **Every figure is attributed** to the person who said it ("she puts the national rate at 45 to 60%"), never stated as fact in the show's voice.
3. **No invented facts.** Titles, company descriptions, tenure, links and guest plugs come from the metadata YAML or the owner. Anything else is a question for the owner, not copy.
4. **Mark inference.** If a draft line is your reading rather than something said, mark it `[inferred]` in the draft and list it for the owner; it is removed or confirmed before posting.
5. **Same facts everywhere.** Posts use the same hook, bio and links as the YouTube description; never different guest facts on different channels.

## Critique checklist

Run this on every draft, your own or someone else's, and report it as a table: item, pass/fail, the failing text, the fix.

**Format**
- [ ] Fixed formats (1-4) match the rendered template exactly; only episode-specific parts differ.
- [ ] Titles match `Episode N | Guest | Title at Company` / `Episode N | Clip M | Guest | Title at Company`; 100 characters or less.
- [ ] YouTube description within the 5000-character limit (the renderer checks this).
- [ ] Personal post has exactly the three marker emojis (🎙️ is-live line, ▶️ YouTube, 🎧 Spotify) and no others.
- [ ] Personal post has every section of the layout, the retype note lists every `@` tag, the post is between `---` lines.
- [ ] Links resolve to this episode: the youtu.be id, the Spotify show URL, the links mentioned.

**Grounding**
- [ ] Each quote found verbatim in the transcript (state where).
- [ ] Each number attributed to its speaker.
- [ ] Each guest fact traceable to the metadata YAML or the owner.
- [ ] No `[inferred]` marks left unresolved.

**Writing (personal post and `clip_description`)**
- [ ] The hook would stop a seller scrolling: concrete quote or figure, in the first 2 lines.
- [ ] Each bullet is specific to this guest; swap the guest's name for another and the bullet should no longer be true.
- [ ] Plain sales-floor language. No hype words (game-changer, unlock, revolutionize, delve, leverage as a verb), no "In today's fast-paced world", no rhetorical triple-adjective lists.
- [ ] Correct guest name, title, company spelling and pronouns everywhere.
- [ ] No AI or tool attribution anywhere in the text.

**Humanize pass (last)**
- [ ] Run the `sib-humanizer` pass on the episode-specific text and its checklist passes. It never changes template text, verbatim quotes or facts; re-run the grounding items if it changed a sentence that carries a quote or figure.

For a rewrite request: list the failures first, then give at most 2-3 alternatives that differ in approach (different hook source, different angle), and say which you recommend and why.

## Hand-off

- Drafts are checked into the repo (`episodes/EpisodeNN/LINKEDIN-POST-TEXT.md`, or the metadata YAML for clip descriptions) on a branch with a PR. Clip drafts from the clips pipeline go through `podcast posts EPISODE --drafts` review and `--promote` (needs a human at a terminal).
- **Nothing is posted, scheduled or uploaded without the owner's explicit approval of that exact text.** Approval of a draft is not approval to post; the publish steps (`sib-publish-clips`, `sib-publish-episode`) have their own gates.
- After an edit to a published description, re-render it from the YAML rather than patching the live text, so YouTube, Spotify, the site and the SIB page post stay identical.

## Related skills

`sib-social-drafts` (release step, YouTube description block rules), `sib-humanizer` (the last critique pass), `podcast-postprocessing` (`podcast posts`, clip drafts and quote review), `sib-publish-clips`, `sib-asana-tracking`, `sib-thumbnails`.
