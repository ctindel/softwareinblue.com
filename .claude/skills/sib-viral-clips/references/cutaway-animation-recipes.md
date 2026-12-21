# Cutaway animation recipes

Style bible, prompt pattern and Fusion recipes for the full-frame cutaways in `sib-viral-clips` section d (V-29, V-34, V-35). Source: the art-director cutaway plan for Episode 46 clip 1 (2026-12-09). The Ep 46 numbers below (windows, positions as fractions, sizes used in the plan) are a worked example only; positions are fractions of the video rectangle, not of the whole frame. **The Ep 46 clip 1 layouts and cutaways were built (v8); the recipes remain unverified until the Fusion items below are confirmed, and every new clip should still check them.** Frame numbers assume 30 fps; `f` = clip frame, `L` = frame counted from the cutaway's start.

## Unverified items (confirm in the first build)

- The exact Fusion control name for the draw-on or write-on of a mask or line (the plan calls it "Write On End 0 to 1" on a Polygon/BSpline mask and on Text+). **Unverified: the clip builder must confirm the control name** and replace this note with the verified name.
- Rectangle sizes (built, owner-approved): **H 1520x855** (centered) and **V 1080x1200 at Y 270-1470** (1080x1350 failed the sharpness test with a 1280x720 source; 1080x1100 is the remaining fallback). These come from the Ep 46 clip 1 build; re-run the sharpness test on each new source. The plan's V figure of 1080x860 and the earlier Brand frame figures are superseded.
- Whether the ChatGPT app route returns transparent PNGs (V-21), and whether "Transparent background" in the prompt draws a checkerboard (the research warns it can). If it does, use the green-key fallback (lesson 9).

## Style bible

- **Palette:** cornflower `#6495ED`, navy `#1E3A6E`, white, paper tint `#DCE8FB`, yellow highlight `#FFD23F`, red `#E5383B` used once per clip at most, for the single word that needs alarm.
- **Line:** navy marker outline, about 6 px at 1536 wide, slightly wobbly, round caps. No black outlines, no white die-cut border (clip-art look).
- **Fill and texture:** flat fills with marker-stroke texture, slightly off-register; no gradients, 3D or shadows.
- **Characters:** simple people with varied hair and body shapes, dot eyes, small smile, no detailed faces, no likeness of any real person. One recurring lead character per clip, fixed outfit (the Ep 46 example: navy blazer, hair in a bun, yellow scarf).
- **Composition and crops.** 16:9 rectangle 1520x855 (1.78:1): a 1536x1024 scene covers it with about 84% of its height visible. 9:16 rectangle 1080x1200 (0.9:1): generate **portrait scenes, about 1024x1536**, scaled to cover the width (about 1.055x, so about 1620 px tall) and cropped to 1200, which shows about 74% of the scene's height. **Key art and every word stay in the top 978 px of the rectangle (Y 270-1248, about 82% of its height)**; paper backdrop and full-bleed scenes may extend under the UI zone below that. The 1536x1024 crop-safe alternative shows the central 922x1024 (60% of the width) in 9:16, so use it only when the important content is in the middle. **Overlay words in 9:16 stay at Y 1248 or above**: place Text+ pops and write-on words at fractions of the rectangle's height of 0.82 or less. Keep the lower third of the visible window free of key art, since captions and the name tab sit there. Built v8 art zones (Ep 46 clip 1): V Y 330-1070 (x 30-1050) with art about 414-640 px tall and a minimum top margin of 97 px; H y 175-720 (x 230-1690) with art about 332-448 px tall (the cost of the caption rule). Size scenes to these heights. Confirm the sizes with a crop overlay before the first scenes.
- **Backdrop:** Fusion Background `#DCE8FB`; scenes are transparent PNG layers over it.
- **Fonts (Fusion Text+, check they are installed):** Bradley Hand Bold for handwriting, Marker Felt Wide for popped caps. No text is baked into any image.

## Shared prompt prefix [P] (pasted verbatim in every prompt)

```
Hand-drawn marker illustration, flat vector look, wobbly navy #1E3A6E marker outlines of even weight, flat fills in cornflower blue #6495ED, white and navy with small yellow #FFD23F accents, visible marker stroke texture, no gradients, no shadows, no 3D, no black outlines, no sticker border, no text, no letters, no numbers. Simple friendly characters with dot eyes and no detailed faces. Transparent background, PNG, 1536x1024, subject inside the center area, bottom third of the canvas kept empty.
```

Prompt pattern: `[P] <one concept, one sentence of composition>.` One concept per image: scene, character, doodle cluster each get their own prompt. For an opaque full scene, say "Opaque full scene, no transparency:" and drop the transparency and empty-bottom lines of [P]. For a foreground silhouette strip, override the bottom-third rule explicitly. Keep one reference description for the lead character and repeat it verbatim in every prompt that shows them.

## Shared Fusion recipes

- **Pop:** Transform Size 0 at L+0, 1.12 at L+5, 1.0 at L+8, ease-out.
- **Boil (wiggle):** Angle expression `1.2*sin(floor(time/4)*2.4)` (steps every 4 frames); only on emphasis text and characters.
- **Draw-on line:** Polygon or BSpline mask, Border Width 0.006, solid off, Write On End 0 to 1, masking a Background of the line color (control name unverified, see above).
- **Write-on text:** Text+ Write On End 0 to 1, linear, plus a soft Rectangle mask wiping left to right.
- **Ghost sketch:** the same PNG used twice (one desaturated, tinted `#6495ED`, blend 0.35), so registration is exact.
- **Parallax (2D):** three layers with different Size and X drift over the window; the 3D alternative is ImagePlane3D layers at Z -6, -3, 0 with a camera dolly.
- Text leads the spoken word by 6 frames; list every pop as a frame number.

## Worked example: six cutaways for one clip (Ep 46 clip 1, 52.5 s, 1574 frames, built windows)

Six cutaways, 15.2 s (29% of runtime), five animated and one static. Hold the speaker for the opening hook and the last line. Hard cuts in and out. Use it as a template; **do not copy its specifics (names, setting) into another episode.** Assumptions to confirm for any clip: spellings of names and companies from the aligner may be wrong, so keep names out of art; do not depict a setting the speaker only implies in a way that adds facts; check the gap between cutaways (here 2.7 s between two of them, so drop the weaker one first if it feels busy).

| ID | Concept (form) | Window | Layers and recipe |
|---|---|---|---|
| A | "Sketch becomes real" (animated: doodle inks itself) | f316-388, 72 f | Scene layer plus ghost copy; L0-10 ghost fades in; L10-46 inked layer revealed by a left-to-right Rectangle mask, soft edge 0.03; L47 Text+ pop; L52-60 yellow bar draws on under it; boil on text only; comp Size 1.00 to 1.04. Fallback: one row of listeners, else Text+ only (a word written on, struck through, replaced). |
| B | "The road out" (animated: diagram draws on, kinetic words) | f643-727, 84 f | Hills layer and walker layer; L0-55 dashed yellow BSpline path draws on lower left to upper right; walker follows the path with boil; three key words pop at signposts at L2, L27, L55, earlier words dim to 60% at the next pop; yellow highlight wipes on behind the last. Fallback: a yellow dot instead of the walker; path and words on the plain backdrop. |
| C | "The note to self" (animated: handwriting write-on) | f808-886, 78 f | One notebook page layer; handwritten line in Bradley Hand already on the page, the key phrase writes on in red L0-20 at 1.6x size, two crossed underlines draw on, a second line writes on L38-64, a loop arrow draws on L58-76 to a doodle in the margin; page rotates -2 to -1 degrees. Fallback: Fusion-built page (white rectangle, cornflower ruled lines). Never ask the image model for handwriting. |
| D | "Same room, other side" (animated: 3-layer parallax) | f1003-1075, 72 f | Opaque room, character, foreground silhouette heads with Blur 3; room Size 1.00 to 1.04 and X 0 to -12 px; character Size 1.02 to 1.08; heads Size 1.10 to 1.22 and X 0 to +40 px. Fallback: one opaque combined scene, static push 100 to 107%. |
| E | "What their eyes hold" (animated: kinetic typography) | f1240-1330, 90 f | Eye layer and one sparkle cluster used three times; eye Size 0.96 to 1.04; three words pop in Marker Felt Wide at different positions and angles (L33, L53, L72), each with a sparkle burst 2 frames earlier and boil on, the last on a yellow highlight at 1.3x. Fallback: plain-iris eye with the character composited inside at 12% scale. |
| F | "The dream multiplies" (static, Ken Burns) | f1435-1495, 60 f | One opaque image; Size 1.00 to 1.08, ease in-out, center drifting up 20 px; no text, the caption carries the key word. Fallback: build from the D layers plus five copies of one empty thought cloud popping 3 frames apart (then it is animated too). |

Per-layer prompt examples (all after [P]):

- Scene with metaphor: `A huge thought cloud fills the upper two thirds of the canvas, with three small bubbles trailing down to the lower left. Inside the cloud: <the character> stands with open arms in front of three rows of seated people seen from behind, small stars around her.`
- Environment (opaque): `Opaque full scene, no transparency: a bright open-plan office interior, rows of desks with monitors and headsets, tall windows with sunlight, a whiteboard with scribbled shapes. No people.`
- Character: `One woman standing and speaking, front view, open welcoming hands, navy blazer, hair in a bun, yellow scarf, full body, centered, nothing else.`
- Silhouettes: `The backs of the heads and shoulders of five seated people in a row along the bottom edge only, varied hairstyles, filled solid navy as silhouettes, upper three quarters of the canvas empty.`
- Doodle cluster reused three times: `A loose cluster of hand-drawn sparkles, four-point stars and short burst lines in yellow and white with navy outlines, centered, nothing else.`

## Fallbacks

- A layer comes back with a checkerboard or no alpha: regenerate on flat `#00FF00` and key it, or use `rembg`.
- A scene is too busy or misdraws something: regenerate with fewer elements ("one row of listeners"), or fall back to a Fusion-only version (Text+ on the backdrop).
- Handwriting or arrows requested from the image model: never; build them as Fusion Text+ and write-on masks.
- Animated version cannot be built in time: use one opaque scene with a 100 to 107% push, and note it in the clip log (the animated share must still be at least half; if it drops below, say so).

## Lessons

1. A cutaway is a scene with an idea, not an object: write the metaphor first; reject one-noun subjects.
2. Generate layers (scene, character, doodles); the backdrop is Fusion.
3. All words are Fusion text in installed fonts; image models misspell.
4. Arrows, underlines and paths are Fusion write-on masks, never PNGs.
5. One locked prefix, one recurring lead character; no die-cut border, no black outline.
6. Design for both crops: key content in the safe center, bottom 30% empty.
7. Pops go at the aligned word time minus 6 frames, listed as frame numbers.
8. Keep 2.5 s or more of speaker between cutaways; end on the face.
9. If "transparent background" is ignored, ask for flat `#00FF00` and key it.
