# SIB E46 clip 1 (pick G "It was magic"): cutaway plan v2

Clip 51.933 s, 1558 frames, 30 fps. 6 cutaways, 15.2 s (29%), 5 ANIMATED + 1 STATIC. All full-frame inside the video rectangle (H 1520x855, V 1080x860); borders stay empty; audio, captions, handle and name tab continue. Speaker holds 0-10.1 s (hook card) and 49.4-51.9 s (last line). Hard cuts in and out.

`f` = clip frame, `L` = frame from the cutaway's start. Text leads the spoken word by 6 frames.

Assumptions to confirm: (1) "Televerti" is the aligner's spelling and may be wrong, so no company name appears in art. (2) "doing time" implies incarcerated women; art shows a call center only, no prison cues. (3) The B to C gap is 2.7 s, tighter than the research default; drop C first if it feels busy.

## Style bible

- **Palette:** cornflower `#6495ED`, navy `#1E3A6E`, white, paper tint `#DCE8FB`, yellow highlight `#FFD23F`, red `#E5383B` used once (cutaway C, "SO BAD").
- **Line:** navy marker outline, about 6 px at 1536 wide, slightly wobbly, round caps. No black outlines, no white die-cut border (v1's clip-art look).
- **Fill and texture:** flat fills with marker-stroke texture, slightly off-register; no gradients, 3D or shadows.
- **Characters:** simple women with varied hair and body shapes, dot eyes, small smile, no detailed faces, no likeness of any real person. The lead character is always the same: navy blazer, hair in a bun, yellow scarf.
- **Composition:** every scene is 1536x1024. Keep key content inside the centre 1280x864 (survives both crops) and out of the bottom 30% (captions and name tab sit there).
- **Backdrop:** Fusion Background `#DCE8FB`; scenes are transparent PNG layers over it.
- **Fonts (Fusion Text+, all installed):** Bradley Hand Bold for handwriting, Marker Felt Wide for popped caps. No text is baked into any image.
- **Shared prompt prefix [P], pasted verbatim:**
  `Hand-drawn marker illustration, flat vector look, wobbly navy #1E3A6E marker outlines of even weight, flat fills in cornflower blue #6495ED, white and navy with small yellow #FFD23F accents, visible marker stroke texture, no gradients, no shadows, no 3D, no black outlines, no sticker border, no text, no letters, no numbers. Simple friendly characters with dot eyes and no detailed faces. Transparent background, PNG, 1536x1024, subject inside the centre area, bottom third of the canvas kept empty.`

Shared Fusion recipes:
- **Pop:** Transform Size 0 at L+0, 1.12 at L+5, 1.0 at L+8, ease-out.
- **Boil (wiggle):** Angle expression `1.2*sin(floor(time/4)*2.4)` (steps every 4 frames).
- **Draw-on line:** Polygon/BSpline mask, Border Width 0.006, solid off, Write On End 0 to 1, masking a Background of the line colour. Unverified control name; check in the first build.
- **Write-on text:** Text+ Write On End 0 to 1, linear, plus a soft Rectangle mask wiping left to right.

## A. Sketch becomes real (ANIMATED: doodle inks itself)

- **Window:** 10.10-12.50 s, f303-375, 72 f. Words: "first time in my life that actually came true".
- **Why:** the clip's thesis: a faint pencil daydream fills with ink.
- **Layers:** A1 scene PNG. A0 = the same PNG in Fusion, desaturated, tinted `#6495ED`, blend 0.35 (ghost sketch). One PNG used twice guarantees registration.
- **Recipe:** L0-L10 A0 fades in. L10-L46 A1 revealed over A0 by a Rectangle mask wiping left to right, soft edge 0.03, linear. L47 Text+ "CAME TRUE" (Marker Felt Wide, navy) pops at (0.50, 0.84). L52-L60 yellow bar draws on under it, left to right. Boil on the text only. Comp Size 1.00 to 1.04.
- **Prompt A1:** `[P] A huge thought cloud fills the upper two thirds of the canvas, with three small bubbles trailing down to the lower left. Inside the cloud: a woman in a navy blazer with a bun and a yellow scarf stands with open arms in front of three rows of seated women seen from behind, small stars around her.`
- **Fallback:** regenerate with one row of listeners; else Text+ only: "daydream" written on, struck through, then "CAME TRUE" pops.

## B. The road out (ANIMATED: diagram draws on, kinetic words)

- **Window:** 21.00-23.80 s, f630-714, 84 f. Words: "through the program, that have been out for years and are super successful".
- **Why:** three stages in one sentence become a journey map.
- **Layers:** B1 hills, B2 walking woman. Path and words are Fusion.
- **Recipe:** L0-L55 dashed yellow BSpline path draws on from lower left (0.15, 0.40) to upper right (0.85, 0.80), linear. B2 follows the same path (Transform Center published to the path), boil on. Words pop in Marker Felt Wide next to each signpost: "THE PROGRAM" L2 at (0.25, 0.58); "OUT FOR YEARS" L27 at (0.52, 0.72); "SUPER SUCCESSFUL" L55 at (0.72, 0.90), yellow highlight box behind it wiping on L58-L66. Earlier words dim to 60% at the next pop.
- **Prompt B1:** `[P] A wide rolling landscape of three layered hills rising from the lower left to the upper right, three blank wooden signposts along the way, a rising sun with rays behind the highest hill, small clouds and birds. No road, no people.`
- **Prompt B2:** `[P] One woman walking confidently to the right, side view, navy blazer, hair in a bun, yellow scarf, mid stride, full body, centred, nothing else.`
- **Fallback:** a yellow dot instead of B2; path and words on the plain backdrop instead of B1.

## C. The note to self (ANIMATED: handwriting write-on)

- **Window:** 26.50-29.10 s, f795-873, 78 f. Words: "so bad. I want to come back in here."
- **Why:** she quotes her inner voice; a private notebook page makes it visible. The only red.
- **Layers:** C1 notebook page. Writing, underlines and arrow are Fusion.
- **Recipe:** "I want to do that" (Bradley Hand Bold, navy) already on the page at L0 at (0.50, 0.80). "SO BAD" in red, write-on L0-L20 at (0.50, 0.66), 1.6x the size. Two red underlines draw on L20-L25 and L25-L30, slightly crossed. "I want to come back in here." write-on L38-L64 at (0.50, 0.50). L58-L76 a navy loop arrow draws on from the end of that line, out to the right and back to the door doodle in the page margin. Page rotates -2 to -1 degrees.
- **Prompt C1:** `[P] An open spiral notebook page seen from above, slightly angled, filling the canvas, with faint blue ruled lines and a large empty centre. The margins are full of small doodles: stars, a headset, a staircase, a sunrise, an open door in the right margin, a coffee ring in a corner.`
- **Fallback:** a Fusion-built page (white rectangle, cornflower ruled lines). Never ask ChatGPT for the handwriting.

## D. Same room, other side (ANIMATED: 3-layer parallax)

- **Window:** 33.00-35.40 s, f990-1062, 72 f. Words: "I remember standing in front of the call center and talking to all".
- **Why:** the daydream from A, seen from among the listeners.
- **Layers and motion (2D, linear over the window):** D1 room: Size 1.00 to 1.04, X 0 to -12 px. D2 woman: Size 1.02 to 1.08, X 0. D3 foreground heads: Size 1.10 to 1.22, X 0 to +40 px, Blur 3. 3D alternative: ImagePlane3D at Z -6, -3, 0, camera dolly Z 10 to 8.5.
- **Prompt D1:** `[P] Opaque full scene, no transparency: a bright open-plan call center interior, rows of desks with monitors and headsets hanging on them, tall windows with sunlight, a whiteboard with scribbled shapes. No people.` (Drop the transparency and empty-bottom lines of [P] here.)
- **Prompt D2:** `[P] One woman standing and speaking, front view, open welcoming hands, navy blazer, hair in a bun, yellow scarf, full body, centred, nothing else.`
- **Prompt D3:** `[P] The backs of the heads and shoulders of five seated women in a row along the bottom edge only, varied hairstyles, filled solid navy as silhouettes, upper three quarters of the canvas empty.` (Ignore the bottom-third rule.)
- **Fallback:** STATIC, one opaque scene combining all three, push 100 to 107%.

## E. What their eyes hold (ANIMATED: kinetic typography)

- **Window:** 40.90-43.90 s, f1227-1317, 90 f. Words: "big eyes full of wonder and hope and dreams".
- **Why:** three abstract nouns suit kinetic type; the eye reflects her, so it shows what they see.
- **Layers:** E1 eye, E2 sparkle cluster (used three times). Words are Fusion.
- **Recipe:** E1 Size 0.96 to 1.04 over the window. Words in Marker Felt Wide, each with an E2 burst popping 2 f earlier and boil on: "WONDER" L33 at (0.22, 0.82), white on a navy box, Angle -6; "HOPE" L53 at (0.80, 0.76), navy, Angle +5; "DREAMS" L72 at (0.50, 0.90), navy on a yellow highlight, 1.3x.
- **Prompt E1:** `[P] One enormous wide-open eye filling the centre of the canvas, long lashes, a cornflower blue iris, and reflected inside the iris a tiny standing woman with open arms surrounded by small stars and a sunrise.`
- **Prompt E2:** `[P] A loose cluster of hand-drawn sparkles, four-point stars and short burst lines in yellow and white with navy outlines, centred, nothing else.`
- **Fallback:** plain-iris eye with D2 composited inside at 12% scale.

## F. The dream multiplies (STATIC, Ken Burns)

- **Window:** 47.40-49.40 s, f1422-1482, 60 f. Words: "what's possible, and it was magic."
- **Why:** the payoff: her one cloud from A becomes a cloud over every listener. No text; the caption carries "magic".
- **Recipe:** one opaque image. Size 1.00 to 1.08, ease in-out, centre drifting up 20 px toward the clouds.
- **Prompt F1:** `[P] Opaque full scene, no transparency: the lead woman stands at the left of a bright call center. Facing her, five seated women, each with her own glowing thought cloud above her head, each cloud holding a different small dream: a house, a graduation cap, a key, a sunrise, a rocket. A dotted yellow line links her to each cloud, sparkles between them.`
- **Fallback:** build from D1 + D2 + D3 plus five copies of one generated empty thought cloud, popping 3 frames apart (then it is animated too).

## Lessons for the skill

1. A cutaway is a scene with an idea, not an object: write the metaphor first; reject one-noun subjects.
2. Generate layers (scene, character, doodles), backdrop in Fusion.
3. All words are Fusion text in installed fonts; image models misspell.
4. Arrows, underlines and paths are Fusion Write On masks, never PNGs.
5. One locked prefix, one recurring lead character; no die-cut border, no black outline.
6. Design for both crops: centre 1280x864 safe, bottom 30% empty.
7. Pops go at the aligned word time minus 6 frames, listed as frame numbers.
8. Keep 2.5 s or more of speaker between cutaways; end on the face.
9. If "transparent background" is ignored, ask for flat `#00FF00` and key it.
