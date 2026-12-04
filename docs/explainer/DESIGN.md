# DESIGN: the mergeset explainer

The contract the explainer is reviewed against. One self-contained HTML page (`index.html`), no JavaScript, no build step.

## Kind, reader, tasks

- **Kind:** reader (a technical article with diagrams).
- **Reader:** a developer or an agent operator deciding whether and how to use mergeset, often on a phone.
- **Top three tasks:** grasp the idea from the first screen; understand one mechanism from its diagram without reading the code; find which integration mode applies to their situation and follow its link.

## Direction

`editorial` (design-lead): Fraunces for headings, Source Serif 4 for body, IBM Plex Mono for code and labels; warm paper, ink, hairline rules instead of cards; radius 2 px; no shadows. Both modes, following `prefers-color-scheme`.

**The one deliberate change:** a second semantic colour, pine (`--pass`), beside the rust accent (`--accent`). Every diagram uses one vocabulary: pine = passes, rust = fails or conflicts, dashed = inferred or textual, dotted grey = unknown or dropped, a slash = fails (the cue that does not rely on hue, for small marks). A folded corner on a test box = a test rewritten by a change. Arrows are solid ink. Nothing else is coloured; status tags outside diagrams are ink.

## Layout

Reader archetype. A single column capped at 68 characters; diagrams up to 560 px (640 for wide ones). From 980 px a sticky contents rail on the left; below that, a collapsed contents disclosure under the lede.

## Diagrams

Inline SVG, drawn for a phone first: viewBox widths of 240 to 400; labels 15 units and notes 14 units, capped at 460 px wide (230 px for the 240-unit small multiples) so labels stay at 12 px or more and notes at 11 px or more on a 360 px phone, and no text passes 17 px on a desktop. Text stays inside its shape and the viewBox (checked by measuring each SVG text box). Each SVG has a `<title>` that states what it shows in a sentence; captions carry the reading and the citation. One running example (changes A to F, conflicts {B, D} textual and {C, E} validation) threads through the idea, group testing and hitting-set figures.

## Content rules

- "Change" is the unit at every granularity; "PR" only for the forge object.
- Every claim from the literature carries a Vancouver reference; every number cites the design record it comes from.
- Planned modes are labelled planned; only what is in use is labelled in use.
