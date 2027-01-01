---
name: comiclife-text
display-name: Comic Life Text
description: "Extract, edit and repack Comic Life .comiclife
  bubble/caption/lettering text: labelled lines with stable IDs, JSON edits,
  version diffs. Use for Comic Life comics."
---

# comiclife-text

Round-trip the bubble, caption and lettering text of a Comic Life (plasq)
`.comiclife` file without opening the app: extract labelled text, apply
edits (hand-written or LLM proofread), repack a file that Comic Life opens
cleanly, and diff text between two versions.

`CTL` below means `python "<this skill folder>/comiclife_text.py"`, where
`<this skill folder>` is wherever this skill is installed (from the repo root
that's `python "skills/comiclife-text/comiclife_text.py"`; otherwise use the
installed path on your machine).
Standard library only, Python 3.8+. On Windows use `python` (Git Bash or
PowerShell alike); `python3` may be a Store stub. If no host Python is
available, copy the script into a scratch folder and run it via the
sandboxed `run_python` tool instead.

## When to use

- The user wants to proofread / correct / reword the text of a Comic Life
  comic (grammar fixes, editor feedback applied, etc.).
- The user wants to read all bubble/caption text out of a `.comiclife` file.
- Comparing the text of two `.comiclife` versions.

Typical workflow (LLM-assisted proofread):

1. `CTL extract comic.comiclife -o script.txt --json script.json`
2. Read `script.txt` (page-labelled, each text run on its own line). For
   speaker/context disambiguation, page export images (`Page_NN.jpg` from
   Comic Life's PDF export) may be available in the workspace.
3. Build an edits file (JSON, see below) and run
   `CTL apply comic.comiclife edits.json -o comic_edited.comiclife`.
4. `CTL diff comic.comiclife comic_edited.comiclife` to review the changes.

`apply` always re-reads its output and verifies: identical member order,
every other tar member byte-identical, and every edited element confirmed to
carry the new text. It exits non-zero on any failure.

## Commands

```
CTL extract FILE [-o OUT] [--json OUT]   labelled text to stdout/file (+ optional JSON)
CTL apply FILE EDITS.json [-o OUT]       apply edits, repack, verify (default OUT: <FILE>_edited.comiclife)
CTL diff A.comiclife B.comiclife         unified text diff (exit 1 if any difference, 0 if none)
```

All three commands accept reading-order parameters (tune per comic if the
defaults misbehave):

- `--line-tolerance PT` (default 10): the base vertical-centre tolerance
  for one reading row (combined with the slope below), the slack for
  panel-row overlap, and the tolerance for the co-linear / backslash
  layout warnings.  Tune it per comic after reading a few pages against
  the exported images.
- `--conversation-gap PT` (default 350): speech balloons whose nearest
  bubble centres lie this close and on roughly the same reading row
  (transitively) read as one conversation, so their lines interleave in
  reading order.
- `--row-slope S` (default 0.13): extra row-band width per point of
  horizontal offset — two bubble centres count as one reading row when
  dy ≤ line-tolerance + S·dx (about 7.5° tilt at the default).  The same
  row band defines whether a wide speech cluster is one left-to-right
  row, whether two speech balloons are "on the same row" for
  conversation linking, and the unit ordering within a panel block.
  (The *order of the panels themselves* uses panel-frame overlap with
  `--line-tolerance` slack, not the slope band.)
- `--no-panels`: ignore `cl:Panel` frames and order the whole page by
  geometry alone (the pre-panel-aware behaviour).  Off by default — see
  panel-scoped reading below.

## Element IDs

`P<page>-<K><n>` — page number (1-based document order), kind letter
(`B` balloon, `C` caption, `L` lettering), and the 1-based index of that
element among same-kind elements on the page, in order of first appearance
in reading order (see below). Example: `P5-B4` = 4th balloon on page 5.
Empty elements are listed as `(empty)` and have IDs too.

On pages that define panels, the text report marks each panel block with
a `--- panel N ---` separator, N being the panel's 1-based position in
*reading* order (Z order), not the order the panels were drawn.

## Speech reading order and conversations

Speech is read at **bubble level**, not balloon level. A `Balloon` element
may contain several `Bubble` shapes (a chain of bubbles, one line of
dialogue), and a panel often carries several balloons in a back-and-forth
exchange. Bubble document order does *not* follow reading order (Comic
Life stores the tail-bearing bubble first), and tail data is not used to
order speech at all — comics are read left-to-right, top-to-bottom from the
top-left of a panel.

The ordering works in three steps:

1. **Conversations** — speech balloons whose nearest bubble centres are
   within `--conversation-gap` and on roughly the same reading row
   (vertical offset ≤ `--line-tolerance` + `--row-slope` × horizontal
   offset — a pair stacked almost vertically is a new beat or a panel
   boundary, not a conversation link) are read as one conversation,
   transitively, so two speakers' lines interleave in the correct order
   (e.g. "Thank you…" / "No problem." / "I know it's early." / "How can I
   help?").  Balloons further apart stay separate units.
2. **Within a conversation** — a cluster whose vertical centre span fits
   within one row band at its own width (`--line-tolerance` +
   `--row-slope` × the horizontal span) is one left-to-right row: bubbles
   fanned across a panel read left to right even when the middle bubble
   dips lowest.  Otherwise rows are read top-to-bottom, left-to-right
   within a row.  A bubble joins the current row when its vertical offset
   from the row's topmost bubble is within the row band (`--line-tolerance`
   + `--row-slope` × the horizontal offset) — so two bubbles
   200pt apart and 15pt staggered are still one row, while clearly
   stepped rows stay separate.
3. **Panels** — where a page defines `cl:Panel` elements, every panel is
   its own reading block, and the blocks read in **Z order**: rows
   top-to-bottom (a panel joins the row while its frame overlaps the
   row's vertically, within `--line-tolerance`), left-to-right within a
   row.  Each unit (bubble or text element) joins the smallest panel
   whose frame contains its centre (falling back to the element's own
   `cl:panel` reference), so an inset panel is read at its own position
   in the Z sweep.  A conversation spanning several panels is *split*:
   each panel keeps the cluster's relative order for its own bubbles
   (the exchange still interleaves inside a panel, and the panels read
   in Z order across each other).  Units outside every panel (floating)
   read on their own, at their position in the Z sweep.  Pages without
   `cl:Panel` elements fall back to the whole-page read, and
   `--no-panels` forces it for any page.
4. **Within a block** — the conversations and captions/lettering of that
   block (or of the whole page when there are no panels) are grouped
   into rows top-to-bottom and read left-to-right within a row (same row
   band, anchored on the row's topmost element).

`extract`, `apply` and `diff` all use the same ordering, so an edits file
built from the extracted text maps back onto the right runs — line *i* of
an element's edit lands in the *i*-th run in reading order. In the text
report an element's ID may appear in several places when its speech
interleaves with another balloon's; the JSON `elements` map always carries
each element's complete line list.

## Layout warnings — call them out to the author

At the end of an extraction (and in the JSON `warnings` key) the tool lists
layout spots where a human reader could guess the reading order wrong.
**When this section is not empty, call the flags to the author** — for
each one, name the page and balloon IDs, quote the two lines involved,
and offer the concrete fix below. These are the spots where readers (and
proofreaders working from the plain text) read the dialogue out of order.

- **Different balloons nearly co-linear** — two balloons with bubbles whose
  vertical centres are within the tolerance: the order rests on
  left-to-right alone. Common in two-speaker conversations where dialogue
  alternates between left and right (e.g. "Thank you…" / "No problem." /
  "I know it's early." / "How can I help?"). Fix: offset one bubble's Y
  position by a few points so the intended order survives a pure
  top-to-bottom read.
- **Backslash diagonal** — within one panel, an earlier balloon reads
  above and to the *right* of a later one, dropping more than it drifts
  left: the flow runs steeply down-left, against the natural
  left-to-right / top-to-bottom sweep. Fix: move the lower bubble to the
  right (or the upper one to the left) so the flow runs down-right, or
  separate them further vertically. Shallow row wraps and wide two-speaker
  exchanges do not trip it.
- **Staggered wide chain** — inside one flat/wide chain, two bubbles are
  staggered vertically by more than the tolerance but less than half their
  horizontal offset: the stagger risks a top-to-bottom misread of a
  left-to-right flow. Fix: align the bubbles on one line, or separate the
  rows further.
- **Co-linear pair in a tall chain** — inside one tall chain, two bubbles
  are nearly on the same horizontal line: risks a left-to-right misread of a
  top-to-bottom flow. Fix: separate their vertical positions further.

## Edits file format

A JSON array (or `{"edits": [...]}`, or a single object) of:

```json
[
  {"id": "P3-B4", "lines": ["Crap. What came next?"]},
  {"id": "P5-B4", "text": "Not if you are here."}
]
```

- `lines` replaces the element's text runs: line *i* maps to tspan *i*,
  preserving that run's formatting (font, size, colour, alignment).
- Extra lines beyond the existing runs are appended by cloning the last
  run's formatting; surplus runs are removed; `"lines": []` empties the element.
- `text` is shorthand for a single-line `lines`.
- Keep lines you don't change verbatim (exact whitespace incl. embedded
  newlines inside a run) — each line is a whole run, not a search/replace.
- Unknown IDs abort with the list of valid IDs per page.

## File format (why it works)

`.comiclife` = 8-byte ASCII header (`fLmC0011`) + POSIX PAX tar. The document
model is the gzip-compressed `index.xml.gz` member (`cl:Comic` → `cl:pages` →
`cl:Page`; text lives in `pq:tspan` runs — one per line — whose text is the
tail of the run's `pq:property-map`). Only `index.xml.gz` is rewritten;
every other member (panel art, thumbnails, plists) is carried through with
its data and tar metadata intact (the archive itself is re-serialized).

## Caveats

- Repacking rewrites CDATA sections as XML entities — harmless.
- The archive is re-serialized: member data and tar metadata are
  preserved, but entry headers are re-emitted by Python's tarfile
  (the original may carry PAX `hdrcharset` headers that GNU tar warns
  about). Repacked files load fine in Comic Life.
- Longer text may overflow a balloon — resize the balloon in Comic Life.
- The tool edits text only. Adding/removing balloons, moving elements, or
  changing styles must be done in Comic Life (new elements need fresh
  `pqa:oid` values). Template-page and style text is ignored.
- IDs are positional: if the element order or count on a page changes
  between versions, later IDs shift. `diff` between versions that added or
  removed elements will show those as added/removed.
