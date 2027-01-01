# comiclife-toolkit

An LLM toolkit for working with plasq **Comic Life** documents. It round-trips the native `.comiclife` format: pull every bubble, caption and lettering line out as stable, addressable text, apply edits (proofreads, fixes, rewrites), and repack a valid file — without re-rendering or rebuilding your comic. It ships as a set of skills + scripts, and is built to grow.

> **What it is not:** an AI comic generator. It operates on a Comic Life file *you already made* and preserves everything except the text you change.

## How it works

A `.comiclife` file is an 8-byte header plus a tar archive; the document model lives in a gzip-compressed `index.xml.gz`, and text sits in `pq:tspan` runs (one run per line). The toolkit:

- **`extract`** — dumps every balloon, caption and lettering run as labelled, stably-ID'd text (and optional JSON). Multi-bubble speech chains are emitted in comic reading order, and layout spots that could confuse a reader's reading order (near co-linear bubbles, steep down-left diagonals, staggered or co-linear pairs inside chains) are flagged as warnings. On pages that define panels (`cl:Panel`) the panels read in **Z order** — top-to-bottom, left-to-right within a row, each panel fully before the next, with cross-panel conversations split — and `--no-panels` restores the whole-page geometric read; speech chains and units within a panel use a slope band (`--row-slope`). See [skills/comiclife-text/SKILL.md](skills/comiclife-text/SKILL.md) for the full reading-order rules. `--line-tolerance` PT (default 10) and `--row-slope` S (default 0.13) tune the tests.
- **`apply`** — applies a JSON edit list, repacks the file, and verifies the result (identical member order, every other member byte-identical, every edit confirmed).
- **`diff`** — shows a unified text diff between two versions.

Element IDs are stable within a version: `P<page>-<K><n>` — page in document order, kind `B`alloon / `C`aption / `L`ettering, index in reading order. `P5-B4` is the 4th balloon on page 5.

Only `index.xml.gz` is rewritten; every other member (panel art, thumbnails,
plists) is carried through with its data and tar metadata intact (the archive
itself is re-serialized).

## Skills

| Skill | Status | What it does |
|---|---|---|
| [`comiclife-text`](skills/comiclife-text/) | ✅ | Extract, edit and repack bubble/caption/lettering text; diff between versions. |
| `comiclife-layout` | 🚧 planned | Layout helper (e.g. suggest or generate a basic page layout) to save time on layout. |

Each skill is a folder with a `SKILL.md` (agent instructions) and the script(s) it needs. Add a new skill by adding a new folder under `skills/`.

## Quick start

The scripts are Python 3.8+, standard library only.

**As an LLM skill (LM Studio / Bionic)** — install the skill folder into your skills directory, or clone and run the deploy tool:

```bash
git clone https://github.com/captainbluehacks/comiclife-toolkit.git
cd comiclife-toolkit
python deploy.py            # installs all skills into ~/.lmstudio/skills and tags the release
```

**Directly, from the repo:**

```bash
CTL="python skills/comiclife-text/comiclife_text.py"

$CTL extract comic.comiclife -o script.txt --json script.json
$CTL apply comic.comiclife edits.json -o comic_edited.comiclife
$CTL diff comic.comiclife comic_edited.comiclife
```

See each skill's `SKILL.md` for the full command reference, ID scheme and edit-file format.

## Repository layout

```
comiclife-toolkit/
├── README.md
├── LICENSE
├── .gitignore
├── deploy.py                 # install skills into the live skills dir + tag a release
├── tests/
│   ├── make_fixture.py           # builds a valid CL3 file from the blank template
│   ├── test_roundtrip.py         # round-trip test: python tests/test_roundtrip.py
│   ├── README.md
│   └── fixtures/
│       ├── template.comiclife    # real blank CL3 scaffold the fixture is built on
│       └── sample.comiclife      # generated: a valid four-page file that opens in Comic Life
└── skills/
    └── comiclife-text/
        ├── SKILL.md
        └── comiclife_text.py
```

## Development & releases

The **repo is the source of truth**. Your live skills directory (`~/.lmstudio/skills`) is the *install target*, updated only when you run `deploy.py`. That keeps a work-in-progress from going live mid-refactor.

```bash
# develop in the repo, then commit when happy:
git add . && git commit -m "..."

# promote to the live skills dir and mark a release:
python deploy.py                 # auto-bumps the patch version (v0.1.0 -> v0.1.1)
python deploy.py --bump minor    # or choose the bump: major / minor / patch
python deploy.py --tag v1.0.0    # or set the exact tag
python deploy.py --dry-run       # preview without applying
```

Each deploy creates a **git tag** on the current commit, so the live skill always maps to a known commit. Publish it with `git push && git push --tags`.

You can test the scripts at any time without deploying by running them straight from the repo path.

## Testing

A self-contained round-trip test builds a **genuinely valid** plasq Comic Life 3 file (from a real blank template, with real element structure and object IDs) and runs the real `extract`/`apply`/`diff` commands against it — no real comic required. The generated `tests/fixtures/sample.comiclife` opens in Comic Life itself.

```bash
python tests/test_roundtrip.py
```

See [tests/README.md](tests/README.md) for what it covers. Your own working comics stay out of the repo.

## License

[MIT](LICENSE)
