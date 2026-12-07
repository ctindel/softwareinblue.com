# Per-episode metadata file

One file per episode holds everything the post-processing needs:
`episodes/Episode<NN>/SIB_E<NN>_metadata.yaml`. Channel-wide YouTube settings live once in
`episodes/_defaults.yaml` and are merged **under** each episode's values (the episode wins; an empty value
`''`, `null` or `[]` counts as missing and falls back; `false` is a real value).

- Machine check: `scripts/podcast_lib/episode_schema.py` (`validate_metadata`), enforced by
  `episode_meta.load_episode_meta`, which raises `EpisodeMetaError` naming every offending key.
- Typed accessor for the YouTube follow-up: `episode_meta.youtube_settings(meta) -> YoutubeSettings`
  (all fields resolved, defaults merged).
- Missing facts are **asked for, never guessed**: `python3 -m scripts.podcast_lib.release intake <EPISODE>`.
  The facts that cannot be defaulted (the recording date, the guest, the posting date, ...) are intake items; the
  `youtube:` block has defaults and is edited in the file.

YAML gotcha: bare `off` / `on` / `no` are booleans in YAML 1.1. Quote them (`comments: 'off'`); the schema
rejects an unquoted one with a message instead of guessing. Booleans must be real booleans (`false`, not `"false"`).

Writers: **intake** = `release answer` (the only code path that stores an owner answer), **pipeline** = a release
step or command, **owner** = edited by hand. Readers are the code that consumes the key.

## `episode:` (existing keys, unchanged)

| Key | Meaning | Written by | Read by / needed for |
|---|---|---|---|
| `number` | Episode id (`46`, `23.5`) | intake/skeleton | loader, every step |
| `posting_date` | Site date, `YYYY-MM-DD` | intake `posting_date` | guest page, episode page, calendar lookup window |
| `duration` | `H:MM:SS` of the master video | intake `episode_folder` (ffprobe) | episode page |
| `hugo_title` | Episode and YouTube title | intake `youtube_title` | youtube_publish, wait_public, episode page |
| `tagline`, `tagline_highlight` | Thumbnail headline and the words painted (pipe-separated list ok) | intake | thumbnails (`design/gen_sib_exports.py` via the loader) |
| `long_description` | YouTube description and page body | intake / drafting | youtube_publish, episode page |
| `topics` | Topic tags | intake `youtube_tags` | YouTube tags (when `youtube.tags` is empty), site |
| `hosts` | Host names | intake | episode page |
| `guest.*` | `slug, full_name, full_title, short_title, company, headshot_original, headshot_bg_removed, twitter_handle, twitter_title, linkedin, bio, bio_source` | intake `guest_*`, pipeline (`headshot_bg_removed`) | guest page, thumbnails, posts |
| `links.*` | `youtube_full, spotify, apple_podcasts, posted_*` | pipeline (wait_public, publish) | episode page, clip posts |
| `links_mentioned`, `show_notes` | Links in the episode | owner / drafting | YouTube and Spotify description, episode page |
| `twitter_topic` | Topic phrase for the episode post template | drafting | posting templates |
| `images.balloon_no_overlay`, `images.balloon_with_overlay`, `images.podcast_cover_canonical` | Repo-relative image files | pipeline (thumbnails) | thumbnails, site |

Top level also has `clips:` (clip definitions: timestamps, quote, `description`, `overlay_text`, `links`) written by
the clips step, and `templates:` (generic post text copied from the previous episode).

## `episode:` (new)

| Key | Meaning | Written by | Read by / needed for | Example |
|---|---|---|---|---|
| `recorded_on` | Recording date `YYYY-MM-DD`. **No default.** Resolution: already set (revalidated: a past date, not after `posting_date`), else the owner gives it; optionally `release lookup-recorded-on <EPISODE>` fetches calendar suggestions (explicit, cached 24h in `~/.config/sib-release/`, never run by intake/advance/status) that the owner must confirm. An unquoted YAML date is accepted and read as `YYYY-MM-DD`. | intake `recorded_on` | `youtube_publish` (Studio "Recording date"); accessor `YoutubeSettings.recorded_on` | `recorded_on: '2026-11-20'` |
| `images.thumbnail_youtube` | Repo-relative YouTube thumbnail (d2, 1920x1080). Empty = the generated `design/generated/Episode<NN>/d2/thumbnail-youtube-1920x1080-blue.png` | pipeline / owner | `youtube.thumbnail` resolution | `hugosite/static/img/episode/Episode46/d2/thumbnail-youtube-1920x1080-blue.png` |
| `images.site_images` | Extra site image files for the episode page | pipeline / owner | site deploy | `[hugosite/static/img/episode/Episode46/w1/a.png]` |

## `youtube:` (new; every key optional, defaults in `episodes/_defaults.yaml`)

Unknown keys inside `youtube:` and `social:` are an error (a typo like `comment:` must not be silently ignored). Unknown top-level and `episode:` keys are allowed on purpose (the file carries pipeline-private keys), so a typo there is NOT caught.

| Key | Allowed values | Default | YouTube Studio field (video details) |
|---|---|---|---|
| `visibility` | `public`, `unlisted`, `private` | `public` | Visibility (Save or publish) |
| `publish_at` | ISO datetime **with offset**, e.g. `2026-12-08T10:00:00-05:00` | none (episode only) | Visibility > Schedule date and time |
| `comments` | `'off'`, `'on'`, `'hold'` | `'off'` | Comments and ratings > Comments: Off / On / Hold potentially inappropriate |
| `made_for_kids` | bool | `false` | Audience > Made for kids |
| `age_restricted` | bool | `false` | Audience > Age restriction |
| `category` | text, a Studio category name | `Science & Technology` | Category |
| `language` | BCP-47 tag | `en-US` | Studio "Title and description language" (set by the Studio step under Show more; tags without a known Studio label, see `STUDIO_LANGUAGE_LABELS` in `youtube_studio.py`, are refused before a browser opens) |
| `altered_content` | bool (AI disclosure) | `false` | Altered content |
| `paid_promotion` | bool | `false` | Paid promotion |
| `license` | `youtube`, `creative_commons` | `youtube` | License |
| `allow_embedding` | bool | `true` | Allow embedding |
| `notify_subscribers` | bool | `true` | Publish to subscriptions feed and notify subscribers |
| `automatic_chapters` | bool | `true` | Automatic chapters |
| `automatic_places` | bool | `true` | Automatic places |
| `automatic_concepts` | bool | `true` | Automatic concepts |
| `shorts_remixing` | `allow`, `audio_only`, `'off'` | `allow` | Shorts remixing |
| `tags` | list of text | `[]` (then `episode.topics`) | Tags |
| `thumbnail` | repo-relative path | none (then `images.thumbnail_youtube`, then the generated d2 path) | Thumbnail |
| `title` | text | none (then `episode.hugo_title`) | Title |
| `description_extra` | list of paragraphs appended after the long description | `[]` | Description |
| `thumbnail_badge` | optional short text, 1-12 printable ASCII characters (the thumbnail font cannot draw others), no leading or trailing space (for example `NEW` or `EP 46`) | empty = **no badge** | none: it is drawn as a red top-left pill on the D2 thumbnails (`design/gen_sib_exports.py`) and on the clip quote cards (`design/gen_clip_thumbnails.py`). `''`, null and `[]` count as unset, like every optional key. Per episode only (no channel default; setting it in `_defaults.yaml` is an error). Already published thumbnails are untouched until regenerated |

### Description parts (`youtube:`; rendered by `scripts/podcast_lib/youtube_description.py`)

The YouTube description (and the Hugo episode page body) is the published show template (Ep41-45) filled with the
episode's own parts. These keys have no channel default; unknown keys are still errors.

| Key | Meaning | Falls back to |
|---|---|---|
| `intro_hook` | one teaser question; optional | first paragraph of `episode.long_description` when it ends with `?` and more text follows |
| `guest_bio` | 1-3 paragraphs and an optional plug. **Required**: the build fails naming the key | the rest of `episode.long_description` |
| `links_mentioned` | list of `'Label: URL'` text or `{label, url}`; empty = no links block | `episode.links_mentioned` |
| `include_chapters` | bool, default `false`; chapters are printed (before the links) only when true AND `chapters:` exists | none; no published description has chapters |
| `description_override` | the complete description text; skips the template | none |

Mapping decision (evidence: Ep43-45 pages and descriptions): `episode.long_description` already holds hook + bio as
one field and feeds the Hugo page, Spotify and intake, so it stays the fallback; the explicit `youtube.*` keys win
when present. `youtube.description_extra` is not read by the description builder.

Show-wide text lives in the top-level `youtube_description:` block of `episodes/_defaults.yaml`: `template`
(placeholders `{intro_hook} {guest_bio} {boilerplate_intro} {social_block} {chapters_block}
{links_mentioned_block}`), `boilerplate_intro` (`{episode_number}`), `social_block`, `links_mentioned_header`.
`social_block` takes `{youtube_url}`, chosen by the render target: `youtube_url.youtube` (the channel URL, published YouTube descriptions) or `youtube_url.hugo` (`@softwareinblue`, the tracked Hugo pages); that one line is the only difference between the YouTube description and the Hugo page body. Edit them there, once. An unknown placeholder or a missing key is an error, a malformed link or chapter is an error naming its key, and a YouTube description over 5000 UTF-16 units (Studio counter; an emoji is 2) or 5000 UTF-8 bytes (Data API) is an error with the count (`text_limits.py`, shared with the Studio upload check). Line endings are normalized to LF. A question hook may end with a closing quote or bracket (`?"`, `?)`, `?”`). The site step (`episode_page`) refuses to fill the video id into an existing page whose body differs from the Hugo render unless `advance --keep-page-body` is given. Spotify gets this same description (`youtube` target) as HTML paragraphs with linked https URLs (`to_spotify_html`); the upload is refused before a browser opens when EITHER the text (breaks counted, entities decoded) or the HTML exceeds 4000. Editing a published episode uses the same text and also refuses to drop a `show_notes` link. The dry run of
`publish-episode-youtube` prints the full text and, per block, whether it is show-wide or which episode key
supplied it. Intake item `youtube_links_confirmed` (`yes` | `none`) makes the owner confirm the links; it is asked,
never guessed. The Hugo front-matter `Description` is a separate summary and is not generated from this.

`episode.recorded_on` maps to Studio "Recording date" (it is under `episode:`, not `youtube:`, because it is a fact
about the recording). Studio labels are as of writing: the follow-up that applies them must check the live UI.
Writers: **owner** (by hand) or a future intake item; the accessor is the only reader the automation should use.
Needed by: `youtube_publish`. `youtube_studio.py` and `commands/publish_episode_youtube.py` do not read the block
yet; that follow-up only has to apply `YoutubeSettings`. Note: intake's `youtube_visibility` and
`youtube_publish_at` facts still decide the run today; `youtube.visibility` / `youtube.publish_at` are the stored
episode-level equivalents and are to be reconciled in that follow-up.

## `social:` (new; every key optional)

Post copy per platform. Platforms: `linkedin_company`, `linkedin_personal`, `youtube_community` (optional).

```yaml
social:
  episode:
    linkedin_company: "Episode 46 is out: ..."
    linkedin_personal: "I sat down with Jenny White ..."
    youtube_community: ""
  clips:                      # cross-reference clips[] by number; the clip's own text stays in clips[]
    - number: 1
      linkedin_company: "..."
```

`social.clips[].number` must be the `number` of an existing entry in `clips:`; the clip's `description` and
`overlay_text` stay where they are. Writers: drafting (`sib-social-drafts`) or owner. Readers: social/Buffer
publishing (not yet wired to this block; today posts are rendered from `templates:` by `posting.py`).

## Example

See `episodes/Episode46/SIB_E46_metadata.yaml` (youtube block filled; `recorded_on` empty pending owner confirmation).
