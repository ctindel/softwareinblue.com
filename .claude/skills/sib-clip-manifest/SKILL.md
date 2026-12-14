---
name: sib-clip-manifest
description: SIB atomic step: record finished clips (V and H files) of an episode, upload the finals to Drive, push the clip manifest and create their Asana tasks; or heal missing Asana clip tasks from the manifests. Use as the last step of any skill that produces clips, when the editor delivers clip files, or when clip todos are missing from Asana.
---

# sib-clip-manifest

All logic lives in `scripts/podcast_lib/clip_manifest.py`. Run the commands and relay their output; do not upload, commit to `clip-manifests` or create clip tasks by any other route.

## After producing clips (the producer's last step)

1. Write a spec JSON in a scratch folder. Draft the copy with `sib-social`. Guest fields default to the episode metadata YAML.

```json
{"clips": [{"clip": 1, "title": "...", "description": "...", "thumbnail": "SIB_E46_clip1_thumbnail.png",
            "copy": {"youtube": {"title": "...", "text": "..."}, "linkedin_page": {"text": "..."},
                     "x": {"text": "..."}, "instagram": {"text": "..."}, "facebook": {"text": "..."}}}]}
```

`thumbnail` and `post_date` are optional. There is no personal LinkedIn profile copy: clips never go there.

2. Dry run, then run for real:

```bash
python3 -m scripts.podcast_lib.clip_manifest publish 46 --spec SPEC.json                    # prints the manifest
python3 -m scripts.podcast_lib.clip_manifest publish 46 --spec SPEC.json --go
```

`--go` does four things in order: upload V, H and thumbnail to Drive `Software_in_Blue/Episode<N>` (never shared); push `episodes/Episode<N>/SIB_E<N>_clips_manifest.json` to the `clip-manifests` branch; create the missing Asana tasks in Needs approval. Every step is safe to repeat: rerun the same command after a failure.

Options: `--media-dir` (default `~/Documents/Business/Software_in_Blue/Episode<N>`), `--start YYYY-MM-DD` (give undated clips Mon/Wed dates), `--skip-from`/`--skip-to`.

## Healing missing todos (needs no input)

```bash
python3 -m scripts.podcast_lib.clip_manifest reconcile            # lists MISSING tasks, writes nothing
python3 -m scripts.podcast_lib.clip_manifest reconcile --apply    # creates them
```

It reads every manifest on `origin/clip-manifests` and creates only what Asana lacks: YouTube and LinkedIn page subtasks for V and H, X, Instagram and Facebook for V only (none where the V file is over that platform's limit, printed as SKIPPED). It never edits an existing task. A clip with no usable date takes the next free Mon/Wed slot.

It cannot see clips that never got a manifest. If `publish --go` failed before the manifest push, rerun it.

## Setup and limits

- `scripts/podcast_lib/.env`: `ASANA_PAT`, and for publishing `SIB_CLIP_GWS_CONFIG` (the one work gws config dir name; a personal mail account is refused).
- The repo is public. The manifest holds no Drive links or ids, media URLs, tokens or emails; validation refuses them. Do not work around a refusal by editing the manifest.
- A re-rendered file whose name is already in Drive with other content is refused. Remove or rename the Drive copy by hand, then rerun.
