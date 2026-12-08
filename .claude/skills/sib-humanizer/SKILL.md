---
name: sib-humanizer
description: Use when a SIB post, description, guest bio or other draft reads machine-written, generic or robotic, when asked to "humanize" SIB copy or remove AI tells from it, and as the last pass of the sib-social critique checklist.
---

# sib-humanizer

Find and remove the patterns that make text read as machine-written, in SIB social copy and show text. The pattern list follows Wikipedia's "Signs of AI writing" (WikiProject AI Cleanup) and the open-source blader/humanizer, adapted to SIB. The before/after lines below are illustrative rewrites, not quotes from an episode.

## What this pass may not touch

- **Fixed template text**: the show-wide description blocks, the clip footer, the `In this short clip, ...` sentence frame, titles (`Episode N | ...`). These are rendered from `episodes/_defaults.yaml` and the metadata templates; their quote marks and wording stay as they are.
- **Verbatim quotes** from the transcript. A quote that sounds awkward stays exact or is dropped; it is never smoothed.
- **Facts**. A rewrite may not add a figure, a claim or an opinion the episode does not support (see grounding in `sib-social`). "Add a point of view" means Chad's reaction in his own personal post, never new facts.

So in practice the pass applies to the episode-specific parts: the personal LinkedIn post, its alternative hooks, `intro_hook`, `guest_bio`, `clip_description`.

## Process

1. **Scan** the draft for every pattern below. List each hit with its text.
2. **Rewrite** each hit. Keep the meaning and the grounding; change only the wording.
3. **Read it as a seller would.** Does it sound like Chad talking to a peer in sales? Vary sentence length, use first person in the personal post, react to what the guest said where Chad actually would.
4. **Audit**: ask "what still makes this read as machine-written?", list the remaining tells briefly, and fix them.

Output: the scan list, the rewrite, the remaining-tells list, the final text.

## Patterns

### Content

1. **Inflated significance**: *testament, pivotal/crucial/vital role, underscores, reflects broader, setting the stage, evolving landscape, indelible mark.* State the plain fact.
   Before: "Jenny's story is a testament to the transformative power of second chances."
   After: "Jenny started as an SDR inside a prison call center and is now a Strategic Account Director."
2. **Superficial -ing tails**: *highlighting, underscoring, showcasing, reflecting, fostering, contributing to.* Cut the tail or make it a sentence with a source.
3. **Promotional words**: *groundbreaking, renowned, world-class, vibrant, profound, game-changing, must-listen.* Use a neutral, specific description.
4. **Vague attributions**: *experts say, industry reports show, many believe.* Name who said it (the guest, with the number they gave) or cut it.
5. **Formulaic challenges/outlook lines**: *despite these challenges, the road ahead, future outlook.* Replace with something specific from the episode or cut.
6. **Generic positive endings**: *the future looks bright, exciting times ahead, a step in the right direction.* End on a specific point or the watch/listen links.

### Language

7. **AI vocabulary**: *additionally, align with, delve, enhance, foster, garner, highlight (verb), interplay, intricate, key (adjective), landscape (abstract), leverage (verb), navigate (abstract), robust, seamless, showcase, tapestry, unlock, valuable.*
8. **Copula avoidance**: *serves as, stands as, boasts, represents.* Use "is", "are", "has".
9. **Negative parallelisms**: *not only ... but, it's not just about X, it's Y.* Say the point directly.
10. **Forced threes**: list as many items as there really are.
11. **Binary contrast as rhythm**: repeated "X, not Y". Keep one only where the contrast carries meaning.
12. **Staccato fragments**: three or more one-clause sentences in a row ("Prospect. Qualify. Close."). Join them into a sentence.
13. **Matched sentence lengths**: three similar sentences in a row. Mix a short one with longer ones.
14. **Synonym cycling**: "the guest ... our guest expert ... the sales leader". Use one term (usually the name).
15. **False ranges**: "from cold calls to closed deals" when it is not a real scale. List the items.

### Style

16. **Em dashes**: none. Use a comma, period, semicolon or a new sentence.
17. **Hook plus colon**: "Here's the thing: ..." / "The truth about SDRs: ...". State the content directly.
18. **Opening with what others get wrong** before saying what the episode offers. Lead with the guest's point.
19. **Pull-quote sentences**: short lines written to be screenshotted ("Trust is the real quota."). Fold into the paragraph. A real guest quote used as the hook is fine.
20. **Bold, emoji and inline-header bullets** (`**Pipeline:** pipeline matters ...`): LinkedIn posts are plain text; bullets are plain sentences. Exception: the three marker emojis `sib-social` puts on the personal post (🎙️ is-live line, ▶️ YouTube, 🎧 Spotify); leave those, remove any other.
21. **Title Case headings** in docs: use sentence case.

### Communication

22. **Chatbot residue**: *I hope this helps, certainly, here is a, let me know if.* Cut.
23. **Cutoff disclaimers**: *as of my last update, while details are limited.* Cut or state what is known.
24. **Sycophancy**: *great question, absolutely right.* Cut.
25. **Filler**: "in order to" -> "to"; "due to the fact that" -> "because"; "it is important to note that" -> cut; "has the ability to" -> "can".
26. **Stacked hedging**: "could potentially perhaps". Commit, or state the real uncertainty once.

## Checklist

- [ ] No fixed template text, verbatim quote or fact changed by the pass.
- [ ] No AI vocabulary, promotional words or inflated significance.
- [ ] No em dashes, hook-plus-colon openers, or openings about what others get wrong.
- [ ] No "X, not Y" rhythm, staccato chains, or three matched sentences in a row.
- [ ] No pull-quote lines except real, attributed guest quotes.
- [ ] No bold, emoji or inline-header bullets in a post; no emojis beyond the three `sib-social` markers.
- [ ] No filler, stacked hedges, chatbot residue or sycophancy.
- [ ] Specific details instead of vague claims; reads naturally aloud as Chad.
