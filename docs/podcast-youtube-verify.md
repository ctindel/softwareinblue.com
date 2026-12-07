# Pre-publish YouTube sanity check (`verify-youtube`)

After a video is uploaded as a draft (private or scheduled) and before you click Publish, this command reads the
video's real settings back through the YouTube Data API v3 and compares them with the episode metadata.

```bash
python3 podcast.py verify-youtube 46 --video-id <11-char id> [--expect-visibility private|unlisted|public] \
    [--expect-publish-at 2026-12-08T10:00:00-05:00] [--allow-unchecked FIELD ...] [--thumbnail PATH] [--json]
```

Output: one `PASS` / `FAIL` / `UNCHECKED` line per field, the list of settings only Studio can show, and a final
`READY TO PUBLISH` or `NOT READY: <fields>` banner. Exit codes: 0 ready; 1 not ready (or the video could not be
fetched); 2 bad arguments or metadata; 75 no usable token (the setup steps are printed).

It is **read-only**. Every request goes through a guard that only lets through `GET videos.list`,
`GET commentThreads.list`, `GET i.ytimg.com/...` (thumbnail, no token sent) and the OAuth token-refresh
`POST https://oauth2.googleapis.com/token`. There is no write endpoint in the code. It does not unblock or block
anything else: the release engine does not call it yet (see "Follow-up").

## One-time setup (owner, about 10 minutes)

1. Create a Google Cloud project at <https://console.cloud.google.com/> (any name).
2. APIs & Services > Library: enable **YouTube Data API v3**.
3. APIs & Services > OAuth consent screen: user type External, publishing status **Testing**, add your own Google
   account (the one that owns the channel) as a **test user**.
4. APIs & Services > Credentials > Create credentials > OAuth client ID, application type **Desktop app**.
   Download the JSON. Keep it outside the repository.
5. `export SIB_YOUTUBE_OAUTH_CLIENT=/absolute/path/to/client_secret.json` (add it to your shell profile; never commit it).
6. In a terminal you are sitting at: `python3 -m scripts.podcast_lib.youtube_verify login`. A browser opens the
   consent page for the read-only scope `https://www.googleapis.com/auth/youtube.readonly`; approve it. The command
   never prints a code or a token.

The token lives in `~/.config/sib-youtube-api/token.json` (mode 0600, written atomically). The verifier refuses a
token file that is a symlink, owned by someone else, or readable by group/others (`chmod 600` it), and a token directory that is a symlink or accessible to group/others (`chmod 700` it; saving tightens a directory you own to 0700). It refreshes the
access token automatically. While the consent screen is in Testing mode Google expires the refresh token after
7 days: run `login` again when the verifier says so. No dependency was added for auth: stdlib `urllib` does the three
calls. Pillow (already used by `design/`) is needed for the thumbnail comparison and is now listed in
`requirements.txt`; without it the thumbnail check is UNCHECKED, not PASS.

Why not the earlier API module: the repository has no history of one (`git log --all -- '*youtube_api*'` is empty);
the release plan only records that a YouTube Data API module was deleted when the upload moved to Studio browser
automation, with no reason beyond "nothing imported it". Nothing was reusable; this module is new and is limited to
the read-only scope, so the upload risk that motivated the browser route (write access to the channel) does not apply.

## What is checked, and where the value comes from

| Field | API source | Expected from | Rule |
|---|---|---|---|
| `channel` | `snippet.channelId` | `SIB_YOUTUBE_CHANNEL`, else `UC8qfPUKO_rPmtvuB4nV87rg` | exact |
| `title` | `snippet.title` | `youtube.title`, else `episode.hugo_title` | NFKC + whitespace collapsed |
| `description` | `snippet.description` | the same text the upload builds (`long_description`, chapters, links, footer) + `youtube.description_extra` | NFKC, CRLF to LF, per-line blanks trimmed; paragraph breaks kept; first differing index with context is printed |
| `category` | `snippet.categoryId` | `youtube.category` via the id table (Science & Technology = 28 ...) | exact id; unknown category name is UNCHECKED |
| `language` | `snippet.defaultLanguage` and `snippet.defaultAudioLanguage` | `youtube.language` | both must be set. `en-US` matches `en-US`, `en`, `EN_us`; `en` matches `en-US`; two different regions (`en-US` vs `en-GB`) and different primary tags (`en` vs `eng`) do not |
| `tags` | `snippet.tags` | `youtube.tags`, else `episode.topics` | set compare, case-insensitive; an empty expected list requires none on the video |
| `recording_date` | `recordingDetails.recordingDate` | `episode.recorded_on` | exact UTC date, no timezone slack: Studio stores the chosen day as midnight UTC, so a one-day slack would hide the very off-by-one this catches. Both values are printed on a mismatch |
| `made_for_kids` | `status.selfDeclaredMadeForKids` and `status.madeForKids` | `youtube.made_for_kids` | both must equal; either missing is UNCHECKED |
| `age_restriction` | `contentDetails.contentRating.ytRating` | `youtube.age_restricted` | restricted iff `ytAgeRestricted` |
| `ai_disclosure` | `status.containsSyntheticMedia` | `youtube.altered_content` | missing is UNCHECKED |
| `paid_promotion` | top-level part `paidProductPlacementDetails.hasPaidProductPlacement` (requested as its own `part=`) | `youtube.paid_promotion` | the part is either absent (false, only when `snippet`, `status` and `contentDetails` came back) or an object with a real boolean. Any other shape (list, string, `true`, `{}`, a null or non-boolean flag, a flag under `status`) is UNCHECKED |
| `license` | `status.license` | `youtube.license` | `youtube` / `creativeCommon` |
| `embeddable` | `status.embeddable` | `youtube.allow_embedding` | exact |
| `public_stats` | `status.publicStatsViewable` | true | exact |
| `privacy` | `status.privacyStatus` | `--expect-visibility` (default `private`) | exact |
| `publish_at` | `status.publishAt` | `--expect-publish-at`, else `youtube.publish_at`, else none | same instant; an unexpected schedule fails |
| `upload_status` | `status.uploadStatus` | `processed` | exact |
| `processing_errors` | `status.failureReason`, `status.rejectionReason` | absent | any value fails |
| `definition` (info) | `contentDetails.definition` | `hd` | informational, never blocks |
| `duration` | `contentDetails.duration` | `episode.duration` | within +/- 3 s |
| `live_broadcast` | `snippet.liveBroadcastContent` | `none` | exact |
| `thumbnail` | largest URL in `snippet.thumbnails`, fetched from `i.ytimg.com` | the d1 thumbnail file | **approximate same-image check**, see below. UNCHECKED when the image is not 16:9 (a 4:3 `hqdefault` has letterbox bars), when the YouTube image has black bars (more than 5% of height or width) the local one lacks, when it cannot be fetched or decoded |
| `comments` | `commentThreads.list?part=id&videoId=ID&maxResults=1` | `youtube.comments` | `off`: HTTP 403 `commentsDisabled` is PASS, HTTP 200 (items or not) is FAIL; `on`: the reverse; `hold` and any other error are UNCHECKED |

UNCHECKED on a required field means "could not read it" and blocks READY unless you pass `--allow-unchecked FIELD`
(the line is still printed). `--allow-unchecked` never forgives a FAIL.

`--skip-thumbnail` is the one owner override for a FAIL: the thumbnail comparison is approximate, so when it FAILs, compare
the thumbnail by eye in Studio and, if it looks right, re-run with `--skip-thumbnail`. The check is then shown as
`SKIPPED by owner` and the banner reads `READY TO PUBLISH (thumbnail skipped by owner)`. A FAIL on any other field can
never be skipped or allowed.

**Type strictness.** Every field is read through one typed accessor (exact type or INVALID). A value of the wrong type
(tags as an object, `ytRating` as a list, a number for a boolean, a falsey `failureReason`) is UNCHECKED, never PASS;
absent or null passes only where absence means "no problem" (no failure reason, no schedule, no age rating, no tags).
`failureReason`/`rejectionReason` must be absent or non-empty text. A thumbnail URL on any host other than exactly
`https://i.ytimg.com` makes only the thumbnail check UNCHECKED.

Known data note: the Studio upload does not set tags yet (the upload plan says so), so `tags` will FAIL on a video
uploaded that way until the follow-up applies them, or until you add the tags in Studio.

## How the thumbnail check works, and its limit

It detects **the same image**, tolerant of YouTube's re-encoding; it does not judge design. YouTube stores the uploaded
thumbnail as a JPEG at 1280x720 (or smaller), so the same file differs from the local PNG by a few levels. Both images
are reduced to 64x36 with the same filter and ALL of these must hold (nothing is skipped for flat images):

| Sub-check | Max |
|---|---|
| mean absolute difference, grayscale (of 255) | 6 |
| mean absolute difference, each of R, G, B | 8 |
| largest difference of any block mean on an 8x8 grid | 24 |
| horizontal dHash distance and vertical dHash distance (of 64; a bit needs a brightness step of more than 2) | 6 each |

A thumbnail of another episode built from the same template (text blocks moved 100 px, another face tone, an extra text
line, the head moved 80 px) fails; a flat picture against a structured one fails. Measured with a synthetic stand-in for
the d1 thumbnail (the real PNGs are gitignored): the same image re-encoded as JPEG at quality 70, 80, 95 and sized 1280x720
or 640x360 differs by at most gray 0.1, channel 2.1, block 1, dHash 0; the sibling pairs differ by block 38 to 86. The real
Episode 46 d1 PNG re-encoded the same way measured gray at most 0.5, channel at most 1.2, block at most 2, dHash at most 3.

**Limit:** a small change (a word or a logo, about 20 px of a text bar) moves the pixels less than the thresholds and is
not detected. Hence the READY text always adds "confirm the thumbnail by eye in Studio" when this check passes, and an
incomplete check (bars, 4:3, not fetchable, not decodable) is UNCHECKED, never PASS.

## Assumed field locations

Written from the YouTube Data API v3 reference as remembered; there was no network access to re-read it and no
real response has been seen. Treat these as assumed until the first live run: `snippet.{channelId,title,description,tags,categoryId,defaultLanguage,defaultAudioLanguage,liveBroadcastContent,thumbnails}`,
`status.{privacyStatus,publishAt,uploadStatus,failureReason,rejectionReason,license,embeddable,publicStatsViewable,madeForKids,selfDeclaredMadeForKids,containsSyntheticMedia}`,
`recordingDetails.recordingDate`, `contentDetails.{duration,definition,contentRating.ytRating}`, and the top-level `paidProductPlacementDetails.hasPaidProductPlacement`.
The least certain are `status.containsSyntheticMedia` and `paidProductPlacementDetails`. A field missing from the response is
UNCHECKED (never PASS) for the boolean flags, license and made-for-kids; for the string fields it is a FAIL.

## What the API cannot show (verify by eye in Studio)

Printed as a fixed list on every run: publish to subscriptions feed / notify subscribers, automatic chapters,
automatic places, automatic concepts, Shorts remixing, and the comments "hold potentially inappropriate" mode (only
on versus off is visible). The Studio readback is the check for these.

## Follow-up (not done here)

Wiring `youtube_verify` as an optional release-engine step after `youtube_publish` and before the public publish is
offered is not implemented: the step table, probes and approval digests in `release/steps.py` would all change. When
it is added it must only report (status names the failing fields) and never unblock or block another step.
