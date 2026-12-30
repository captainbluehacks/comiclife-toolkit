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

All three commands accept `--line-tolerance PT` (default 10): the absolute
point tolerance for treating bubbles as one reading line — used both for
grouping the rows of multi-bubble speech chains (combined with a
size-relative part, see below) and for the layout warnings. Tune it per
comic if the defaults misbehave.

## Element IDs

`P<page>-<K><n>` — page number (1-based document order), kind letter
(`B` balloon, `C` caption, `L` lettering), and the 1-based index of that
element among same-kind elements on the page, in reading order (frame top-to-bottom,
then left-to-right; ties keep document order). Example: `P5-B4` = 4th balloon
on page 5. Empty elements are listed as `(empty)` and have IDs too.

## Multi-bubble speech chains and reading order

A `Balloon` element can contain several `Bubble` shapes — a chain of bubbles
carrying one line of dialogue. The bubble **document order in the file does
not follow reading order**: Comic Life stores the tail-bearing bubble first,
so a chain whose tail sits at the end of the speech is stored in reverse.
Tail data is therefore *not* used to order speech (conversation bubbles each
carry their own tail, so tails can't anchor a chain at all).

Instead, the runs of a multi-bubble balloon are emitted in comic reading
order: **rows top-to-bottom, left-to-right within a row**. Two bubbles count
as one row when the vertical offset of their centres is within the
effective line tolerance: the larger of `--line-tolerance` and 13% of the
horizontal offset between the centres (the line joining them may tilt up to
~7.5° from horizontal). The slope part keeps level-looking rows together
even with a small absolute tolerance (two bubbles 200pt apart and 15pt
staggered are still one row), while clearly stepped rows stay separate.
`extract`, `apply` and `diff` all use the same ordering, so an edits file
built from the extracted text maps back onto the right runs — line *i* of
an edit lands in the *i*-th bubble in reading order.

## Co-linear bubble warnings

At the end of an extraction (and in the JSON `warnings` key) the tool lists
layout spots where a human reader could guess the reading order wrong:

- **Different balloons nearly co-linear** — two balloons with bubbles whose
  vertical centres are within the tolerance. Common in two-speaker
  conversations where dialogue alternates between left and right (e.g.
  "Thank you…" / "No problem." / "I know it's early." / "How can I
  help?"). Fix: offset one bubble's Y position by a few points so the
  intended order survives a pure top-to-bottom read.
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
