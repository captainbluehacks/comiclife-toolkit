#!/usr/bin/env python3
"""Round-trip test for comiclife_text.py against a synthetic .comiclife file.

Generates a fixture from tests/make_fixture.py (a genuinely valid plasq Comic
Life 3 document, built on a real blank template), then runs the real tool's
extract/apply/diff subcommands as subprocesses and asserts the expected IDs,
text, reading order, JSON output, clean errors on malformed input, and
byte-for-byte preservation of non-text members (data and tar metadata). No
real comic is required.

Usage:  python test_roundtrip.py
Exits 0 on success, 1 on any failure.
"""

import gzip
import io
import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "skills" / "comiclife-text" / "comiclife_text.py"
PY = sys.executable or "python"

failures = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def run(args):
    r = subprocess.run([PY, str(TOOL)] + args, capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def non_index_members(path):
    raw = Path(path).read_bytes()
    tf = tarfile.open(fileobj=io.BytesIO(raw[8:]), mode="r:")
    d = {}
    for info in tf:
        if info.isreg() and info.name != "index.xml.gz":
            d[info.name] = tf.extractfile(info).read()
    tf.close()
    return d


def non_index_tinfos(path):
    """TarInfo metadata of every non-index member (incl. pax_headers)."""
    raw = Path(path).read_bytes()
    tf = tarfile.open(fileobj=io.BytesIO(raw[8:]), mode="r:")
    fields = ("type", "mode", "uid", "gid", "mtime", "size",
              "uname", "gname", "linkname", "pax_headers",
              "devmajor", "devminor", "rdevmajor", "rdevminor")
    d = {}
    for info in tf:
        if info.name != "index.xml.gz":
            d[info.name] = {k: getattr(info, k, None) for k in fields}
    tf.close()
    return d


def main():
    print("tool: %s\n" % TOOL)
    if not TOOL.is_file():
        print("FAIL: tool not found at %s" % TOOL)
        return 1

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        orig = tdp / "original.comiclife"
        edited = tdp / "edited.comiclife"

        # 1. generate the fixture
        g = subprocess.run([PY, str(HERE / "make_fixture.py"), str(orig)],
                           capture_output=True, text=True)
        if g.returncode != 0 or not orig.is_file():
            print("FAIL: could not generate fixture:\n%s%s" % (g.stdout, g.stderr))
            return 1

        # 2. extract the original
        code, out, err = run(["extract", str(orig)])
        check(code == 0, "extract exits 0")
        for needle in ["P1-C1", "P1-B1", "P1-L1", "P2-B1", "P2-L1", "P2-C1",
                       "Hello world.", "Second line.", "Chapter One.",
                       "Not if you are here.", "[fin]", "(empty)"]:
            check(needle in out, "extract shows %r" % needle)
        check("# Pages:    4" in out, "extract reports 4 pages")
        check("Hello world.\n    Second line." in out,
              "two-line balloon has two separate runs")
        check("The end.\n    [fin]" in out,
              "two-line caption has two separate runs")
        check("P2-B2  [BALLOON]\n    Conv A one.\n"
              "  P2-B3  [BALLOON]\n    Conv B one.\n"
              "  P2-B2  [BALLOON]\n    Conv A two." in out,
              "two-speaker conversation interleaves in reading order")

        # 2a. page 4: panel-scoped reading order (the fixture page defines
        #     four cl:Panel elements plus one floating lettering; pr is
        #     declared before pl in document order, so the panel labels
        #     must follow reading order, not document order)
        p4 = out[out.index("=== Page 4 ==="):
                 out.index("# Layout warnings")]
        for n in ("1", "2", "3", "4"):
            check("--- panel %s ---" % n in p4,
                  "panel block labelled '--- panel %s ---'" % n)
        check("--- panels" not in p4,
              "every panel is its own block (no merged panel groups)")
        check(out.index("--- panel 1 ---") < out.index("Panel L one."),
              "panel 1 is the LEFT panel although pr is declared first")
        check(out.index("Panel L two.") < out.index("Panel R one."),
              "panel scoping reads the left panel fully before the right")
        check("Panel L one.\n  P4-B2  [BALLOON]\n    Panel L two.\n"
              "  --- panel 2 ---\n  P4-B3  [BALLOON]\n    Panel R one.\n"
              "  P4-C1  [CAPTION]\n    Caption in R.\n"
              "  --- panel 3 ---\n  P4-B4  [BALLOON]\n    Cross A.\n"
              "  P4-B5  [BALLOON]\n    ML solo.\n"
              "  --- panel 4 ---\n  P4-B6  [BALLOON]\n    Cross B.\n"
              "  P4-B7  [BALLOON]\n    MR solo.\n"
              "  P4-L1  [LETTERING]  (empty)" in p4,
              "page 4 reads: panel 1 (pl, doc #2), panel 2 (pr, doc #1),"
              " panel 3, panel 4, then the floating lettering")
        check(out.index("Cross A.") < out.index("ML solo.")
              < out.index("Cross B."),
              "cross-panel conversation is split: each panel keeps its part"
              " (in cluster order) before its own lower balloon")
        check(out.index("P4-L1") > out.index("MR solo."),
              "floating lettering (outside every panel) reads last")
        code, out_np, err = run(["extract", str(orig), "--no-panels"])
        check(code == 0, "extract --no-panels exits 0")
        p4np = out_np[out_np.index("=== Page 4 ==="):
                    out_np.index("# Layout warnings")]
        check(out_np.index("Panel R one.") < out_np.index("Panel L two."),
              "--no-panels: pure geometry reads the higher right-panel"
              " bubble first")
        check("--- panel" not in p4np,
              "--no-panels: no panel separators are emitted")
        if "P1-C1" in out and "P1-B1" in out:
            check(out.index("P1-C1") < out.index("P1-B1"),
                  "page 1 reading order: top-left caption before top-right balloon")
        committed = HERE / "fixtures" / "sample.comiclife"
        check(committed.is_file(),
              "committed fixture exists at tests/fixtures/sample.comiclife")
        if committed.is_file():
            sys.path.insert(0, str(TOOL.parent))
            import comiclife_text as ctl
            def member_data(path):
                _, mem = ctl.read_comiclife(str(path))
                out = []
                for info, data in mem:
                    if info.name == ctl.INDEX_MEMBER:
                        data = gzip.decompress(data)
                    out.append((info.name, bytes(data) if data is not None else b""))
                return out
            # Compare member data (index decompressed) rather than raw bytes:
            # the gzip of index.xml.gz is zlib-version dependent, so the
            # compressed bytes differ across platforms even when the XML and
            # every other member are identical.  This still catches any
            # make_fixture drift in the XML or the non-text members.
            check(member_data(orig) == member_data(committed),
                  "fresh fixture matches the committed fixture (member data," 
                  "index decompressed, so the check is zlib-version / platform"
                  " independent)")

        # 2b. extract --json
        jpath = tdp / "out.json"
        code, out, err = run(["extract", str(orig), "--json", str(jpath)])
        check(code == 0, "extract --json exits 0")
        if jpath.is_file():
            payload = json.loads(jpath.read_text(encoding="utf-8"))
            check(payload.get("pages") == 4, "json reports 4 pages")
            check(payload.get("elements", {}).get("P1-B1")
                  == ["Hello world.", "Second line."],
                  "json P1-B1 carries both runs")
            check(payload.get("elements", {}).get("P2-C1")
                  == ["The end.", "[fin]"],
                  "json P2-C1 carries both runs")
            check(payload.get("elements", {}).get("P2-B2")
                  == ["Conv A one.", "Conv A two."],
                  "json P2-B2 carries both runs in reading order")
            check(payload.get("elements", {}).get("P2-B3")
                  == ["Conv B one."],
                  "json P2-B3 carries its run")

        # 2d. multi-bubble speech chain: emitted in reading order (the
        #     fixture stores it in reversed document order, tail bubble first)
        check("P3-B1" in out, "extract shows the speech chain P3-B1")
        p3 = out[out.index("=== Page 3 ==="):]
        check("Alpha line.\n    Beta line.\n    Gamma line." in p3,
              "speech chain emitted left-to-right, not in document order")
        check("First thought.\n    Second thought." in p3,
              "wide chain staggered 20pt (beyond the 10pt tolerance, within"
              " the slope band) still reads left-to-right")
        check("First step.\n    Second step.\n    Third step." in p3,
              "tall chain with stagger beyond the slope band reads"
              " top-to-bottom")
        check("Layout warnings" in out,
              "extract ends with a layout warning section")
        warn = out[out.index("# Layout warnings"):]
        check("P3-B2 vs P3-B3" in warn, "near co-linear pair (dy=4pt) flagged")
        check("P4-B4 vs P4-B5" in warn and "down-left" in warn,
              "steep down-left flow in one panel earns a backslash warning")
        check("P3-B3 vs P3-B4" not in warn,
              "shallow row wrap (large dx, small dy) is not flagged")
        check("P3-B4" not in warn,
              "vertically separated balloon is not flagged")
        check("P3-B5 (speech chain)" in warn,
              "staggered wide chain earns a chain-stagger hint")
        check("P3-B6 (speech chain)" in warn,
              "nearly co-linear pair in a tall chain earns a hint")
        check("P3-B1 (speech chain)" not in warn,
              "flat chain earns no chain hint")
        check("\"warnings\"" in jpath.read_text(encoding="utf-8"),
              "json carries the warnings list")
        code, out2, err = run(["extract", str(orig), "--line-tolerance", "1"])
        check(code == 0, "extract --line-tolerance exits 0")
        warn2 = out2[out2.index("# Layout warnings"):]
        check("P3-B2 vs P3-B3" not in warn2,
              "tighter tolerance (1pt) suppresses the dy=4pt warning")

        # 2c. malformed inputs give clean errors (no traceback)
        bad = tdp / "bad.comiclife"
        bad.write_bytes(b"fLmC0011" + b"\x00" * 64)
        code, out, err = run(["extract", str(bad)])
        check(code == 2 and "error:" in err and "Traceback" not in err,
              "truncated tar gives a clean error (no traceback)")
        badxml_buf = io.BytesIO()
        with tarfile.open(fileobj=badxml_buf, mode="w",
                          format=tarfile.PAX_FORMAT) as tf:
            info = tarfile.TarInfo("index.xml.gz")
            info.size = len(b"not xml")
            tf.addfile(info, io.BytesIO(b"not xml"))
        badxml = tdp / "badxml.comiclife"
        badxml.write_bytes(b"fLmC0011" + badxml_buf.getvalue())
        code, out, err = run(["extract", str(badxml)])
        check(code == 2 and "error:" in err and "Traceback" not in err,
              "non-gzip/non-XML index gives a clean error (no traceback)")

        # 3. apply edits (replace, append, remove, fill-empty, no-change)
        #    (P1-L1 starts as an empty plain-string lettering -> fill-empty path)
        edits = [
            {"id": "P1-B1", "lines": ["Hello, world.", "Second line!", "And a third!"]},
            {"id": "P1-C1", "text": "Chapter One"},
            {"id": "P1-L1", "lines": ["[a door creaks]"]},
            {"id": "P2-C1", "lines": ["The End."]},
            {"id": "P2-B1", "text": "Not if you are here."},
        ]
        edits_path = tdp / "edits.json"
        edits_path.write_text(json.dumps(edits), encoding="utf-8")
        code, out, err = run(["apply", str(orig), str(edits_path), "-o", str(edited)])
        check(code == 0, "apply exits 0")
        check("verification OK" in err, "apply self-verification passed")
        check(edited.is_file(), "edited file written")

        # 3b. apply to a speech chain maps edit lines in reading order
        ce_path = tdp / "chain_edits.json"
        ce_path.write_text(json.dumps(
            [{"id": "P3-B1", "lines": ["alpha!", "beta!", "gamma!"]}]),
            encoding="utf-8")
        edited3 = tdp / "edited3.comiclife"
        code, out, err = run(["apply", str(orig), str(ce_path),
                              "-o", str(edited3)])
        check(code == 0 and "verification OK" in err,
              "apply to a speech chain exits 0 and verifies")
        code, out, err = run(["extract", str(edited3)])
        p3e = out[out.index("=== Page 3 ==="):out.index(
            "# Layout warnings")]
        check("alpha!\n    beta!\n    gamma!" in p3e,
              "chain edit: line 1 landed in the leftmost bubble")

        # 3c. apply to a conversation cluster: lines map to the right
        #     bubbles of each balloon despite the interleaved reading order
        conv_path = tdp / "conv_edits.json"
        conv_path.write_text(json.dumps(
            [{"id": "P2-B2", "lines": ["conv A one!", "conv A two!"]}]),
            encoding="utf-8")
        edited4 = tdp / "edited4.comiclife"
        code, out, err = run(["apply", str(orig), str(conv_path),
                              "-o", str(edited4)])
        check(code == 0 and "verification OK" in err,
              "apply to a conversation cluster exits 0 and verifies")
        code, out, err = run(["extract", str(edited4)])
        check("conv A one!\n  P2-B3  [BALLOON]\n    Conv B one.\n"
              "  P2-B2  [BALLOON]\n    conv A two!" in out,
              "conversation edit: lines mapped to the right bubbles")

        # 4. extract the edited file -> expect the new text
        code, out, err = run(["extract", str(edited)])
        check(code == 0, "extract(edited) exits 0")
        for needle in ["Hello, world.", "And a third!", "Chapter One\n",
                       "[a door creaks]", "The End."]:
            check(needle in out, "edited extract shows %r" % needle)
        check("(empty)" in out,
              "edited extract still shows the untouched empty lettering (P2-L1)")
        check("[fin]" not in out, "removed run [fin] is gone")

        # 5. diff the two versions
        code, out, err = run(["diff", str(orig), str(edited)])
        check(code == 1, "diff reports differences (exit 1)")
        for needle in ["P1-B1", "P1-C1", "P1-L1", "P2-C1"]:
            check(needle in out, "diff shows changed %s" % needle)
        check("P2-L1" not in out, "diff omits unchanged P2-L1")
        check("P2-B1" not in out, "diff omits unchanged P2-B1")
        check("element(s) differ" in out, "diff prints a change count")

        code, out, err = run(["diff", str(edited), str(edited)])
        check(code == 0, "diff(edited, edited) exits 0")
        check("no text differences" in out, "diff(edited, edited) shows no differences")

        # 6. non-text tar members preserved byte-for-byte
        check(non_index_members(orig) == non_index_members(edited),
              "non-text tar members are byte-identical after repack")
        check(non_index_tinfos(orig) == non_index_tinfos(edited),
              "non-text tar member metadata (incl. pax_headers) preserved")

        # 6b. a failed self-verification reports FAILED and exits 1 (no crash)
        import contextlib
        sys.path.insert(0, str(TOOL.parent))
        import comiclife_text as ctl
        real_read = ctl.read_comiclife
        edited2 = tdp / "edited2.comiclife"

        def poisoned_read(path):
            header, members = real_read(path)
            if Path(path) == edited2:
                for info, data in members:
                    if info.name != "index.xml.gz" and info.isreg():
                        info.mtime += 1  # force a metadata mismatch
                        break
            return header, members

        ctl.read_comiclife = poisoned_read
        try:
            errbuf = io.StringIO()
            with contextlib.redirect_stderr(errbuf):
                code = ctl.cmd_apply(
                    type("A", (), {"file": str(orig),
                                   "edits": str(edits_path),
                                   "o": str(edited2),
                                   "line_tolerance":
                                   ctl.DEFAULT_LINE_TOL,
                                   "conversation_gap":
                                   ctl.DEFAULT_CONVO_GAP,
                                   "row_slope": ctl.LINE_SLOPE_TOL,
                                   "no_panels": True})())
        finally:
            ctl.read_comiclife = real_read
        errout = errbuf.getvalue()
        check(code == 1, "failed self-verification exits 1")
        check("verification FAILED" in errout,
              "failed self-verification prints the FAILED status line")
        check("%d format" not in errout and "Traceback" not in errout,
              "failed self-verification does not crash on the status line")

    print()
    if failures:
        print("FAILED: %d check(s) failed" % len(failures))
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
