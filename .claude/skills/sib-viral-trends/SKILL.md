---
name: sib-viral-trends
description: Use when it is time (about monthly) or the owner asks to survey the web and other sources for new short-form video virality trends and propose updates to the SIB virality table, or to compare how our recent clips performed against the V-rules.
---

# sib-viral-trends

Keeps `.claude/skills/sib-viral-clips/references/virality-table.md` current. The table is the single source of truth for clip rules; `sib-viral-clips` references it. This skill finds new evidence, scores it, and proposes changes. **It never edits the table on its own.**

## When to use

- Periodically, about once a month.
- When the owner asks, or when clips under-perform and the cause may be a changed platform behavior.

## Where to look

- Platform creator blogs and help centers (YouTube, LinkedIn, Instagram, TikTok).
- YouTube Creator Insider and LinkedIn creator posts.
- Research from reputable tool vendors: OpusClip, Submagic, Descript, Riverside, Spotify for Podcasters.
- Newsletters on social video.
- The owner's own post analytics, when available (see "Check our own results").

## How to search

1. WebSearch in extended mode (the tool's deeper multi-query mode if the session has one; otherwise run many specific queries, at least one per table area and per platform) for recent items; restrict to the last 90 days (state the date window in the proposal). Run searches per area of the table (hook, length, captions, framing, pacing, illustrations, audio, export, copy), plus "algorithm change" per platform.
2. WebFetch each promising source and read it in full. Do not score from a search snippet.
3. Record URL, publication date and the exact figure or statement.

## Score the evidence

- **strong**: a platform statement, or a data study that shows its method.
- **weak**: a vendor blog or single source with unsourced numbers.
- **reject**: no source, or cannot be traced. Do not propose it.

A claim that contradicts an existing rule is marked conflicting on both sides; do not silently pick a winner.

## Check our own results

When analytics exist (Buffer `get_aggregated_post_metrics` and per-post data, YouTube Studio, LinkedIn analytics), compare recent clips on views, completion or average percentage viewed, and shares. Group clips by which V-rules they used (each draft's log, see `sib-viral-clips` retro, records the rules and variants applied). Report which rules correlate with better results and the sample size; with few clips say it is anecdotal. Do not fill the Our result column without the owner's approval.

## Propose changes (never edit silently)

1. Write a dated proposal file, `.claude/skills/sib-viral-clips/references/proposals/YYYY-MM-DD-trends.md`, with:
   - new rules (proposed row: area, rule, evidence strength, source URL and date);
   - rules to change or retire, with the evidence for each;
   - our-results findings;
   - rejected claims and why.
2. Show it to the owner and **wait for approval**, item by item.
3. Only after approval: update `virality-table.md` for the approved items, append a changelog line (date, change, why), and set Last verified on every rule re-checked. Commit through a normal PR.

**Owner-directed changes.** When the owner directs a rule change outside a survey (a layout or style decision), add or change the row directly with the owner's request as the source, mark the evidence `untested` unless a source was read in full, set status `testing`, and append a changelog line with the owner's reason. New rules take the next free V number; IDs are never reused and retired rows stay in the table with status `retired` and the reason.

Rules not re-checked keep their old Last verified date; a rule not verified for 6 months is flagged in the proposal.

## Do not

- Edit the table, retire a rule or change a status before approval.
- Cite a source you did not read in full.
- Copy numbers from vendors without marking them weak.
