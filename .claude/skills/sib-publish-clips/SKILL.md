---
name: sib-publish-clips
description: SIB sub-workflow: publish cut clips of an episode through Buffer (YouTube Shorts and LinkedIn), hosting the clip files on Drive. Use when the editor has delivered clip files and the user wants clips scheduled or posted.
---

# sib-publish-clips

Thin wrapper over the clip commands of `podcast.py` (see the `podcast-postprocessing` skill, "Phase B"). Clip publishing is **not tracked in the release state file yet**; say so when reporting.

## Steps

1. Check the clip files: `python3 -m scripts.podcast_lib.release intake <EPISODE> --scope clips --json`. The `clip_files` row names every missing file. Stop and tell the user if any is missing. A clip file is `SIB_E<N>_clip<I>V.<ext>` or `SIB_E<N>_clip<I>H.<ext>`, where `<ext>` is any video container. Buffer takes only mp4, mov, m4v, avi and webm; anything else must be transcoded first and is refused before any upload. Size is at most 1 GiB.
   - **Drive-only mode:** when there is no local file, the clip is taken from the file already in Drive under `Software_in_Blue/Episode<NN>`. The refusal names what is missing. Exactly one Drive file must match per variant.
2. Per clip, always dry-run first and show the output (it prints the exact payloads, the file names with sizes and md5 or Drive ids, and the Drive plan: folder and owner `ctindel@elastic.co`). The YouTube type (short or regularVideo) comes from the file's own width, height and duration: ffprobe for a local file, Drive's video metadata for a Drive-only one. If neither is available it fails loud and posts nothing:

```bash
python3 podcast.py publish-clip-youtube <EPISODE> <CLIP> --publish-at <ISO>
python3 podcast.py publish-clip-socials <EPISODE> <CLIP> --publish-at <ISO> [--variants V,H]
python3 -m scripts.podcast_lib.drive_share plan <EPISODE> --clips <CLIP>
```

3. Only after the user's explicit yes for that clip **and** that the files becoming public on Drive is acceptable, run the same command with `--post`. A person at a terminal is required; this skill cannot pass that gate. The dry run prints a confirmation digest (8 hex digits) for the exact plan (text, time, file names, sizes, md5s). The person types that digest, not the episode number. A file that changed after the dry run changes the digest and is refused. Tell the user to run it in a normal terminal window.

## Things to know

- **Files stay public.** Sharing a clip makes it anyone-with-the-link for good. Nothing revokes it after posting. `drive_share unshare <FILE_ID>` is the only way back. It deletes the permission with the **same gws account that created it**, which the ledger records. A ledger entry without an account is refused, not guessed.
- **Account chain.** `SIB_DRIVE_GWS_CONFIGS` is a comma list of gws config dir names under `~/.config`, default `gws-gmail-ctindel,gws-elastic-ctindel`. The first account shares. The approval names it. A 403 from it stops the run unless the person passes `--allow-fallback-account`, which then tries the next account and prints which one did it.
- **Unshare.** `drive_share unshare <FILE_ID>` refuses while scheduled Buffer posts use the file, and when Buffer cannot be asked, unless `--i-know`. With no recorded permission id it removes each anyone-permission with the account that lists it. `drive_share sweep` lists ledger entries whose Buffer posts are all published (dry run; `--apply` unshares them).
- The YouTube Short is only a vertical or square V file of 3 minutes or less. Every H file is a regular video. A file over 15 minutes is refused.
- Each `--variants` entry is its own LinkedIn post on each channel. Whether LinkedIn and YouTube get both variants is not decided; the default posts both.
- Posts are recorded under `clips[].links.buffer`. A clip already recorded is skipped with a notice (`skipped ...: already recorded`), never posted twice. `--force` reruns after a run that may have created a post; check Buffer first.
- Options: `--channels linkedin_page,linkedin_profile` narrows the channels, `--variants V` or `--variants H` narrows the variants, and `--variant V|H --privacy public` are the YouTube options.

## Checking a shared link

`probe` is read only. It fetches the first chunk of a direct URL and reports status, content-type, content-length and filename. It flags an HTML page (Drive's virus-scan interstitial) as a failure. Run it in your own terminal:

```bash
python3 -m scripts.podcast_lib.drive_share probe 'https://drive.usercontent.google.com/download?id=<FILE_ID>&export=download'
```

Only the `drive.usercontent.google.com` form is used. `drive.google.com/uc` returned HTML in testing.

## Exit codes

0 = posted/scheduled, or a dry run. 2 = refused (nothing created; the message says why, including a missing person at the terminal). 1 = failed; relay the output verbatim and stop. Needs `BUFFER_API_KEY` in `scripts/podcast_lib/.env`, a gws config in the chain signed in (the gmail one by default), and the channels connected in Buffer.

## Next step

None; repeat per clip on the user's schedule.
