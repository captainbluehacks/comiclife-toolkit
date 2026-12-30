#!/usr/bin/env python3
"""comiclife_text.py -- extract, edit and repack Comic Life (.comiclife) bubble text.

A .comiclife file is an 8-byte ASCII header (normally ``fLmC0011``) followed by
a POSIX (PAX) tar archive.  The document model is the gzip-compressed
``index.xml.gz`` member; bubble, caption and lettering text lives in
``pq:tspan`` elements -- one tspan per text run (line), with the plain text in
the tail of the tspan's single ``pq:property-map`` child.

Subcommands
  extract  FILE [-o OUT] [--json OUT]   dump labelled, ID'd text
  apply    FILE EDITS [-o OUT]          apply JSON edits, repack, verify
  diff     FILE_A FILE_B                text-only diff between two files

Standard library only; Python 3.8+.
"""

import argparse
import copy
import difflib
import gzip
import io
import json
import os
import sys
import tarfile
import xml.etree.ElementTree as ET
from collections import Counter

CL = "{http://plasq.com/namespaces/cl}"
PQ = "{http://plasq.com/namespaces/pq}"
PQA = "{http://plasq.com/namespaces/pqa}"
CL_URI = "http://plasq.com/namespaces/cl"
PQ_URI = "http://plasq.com/namespaces/pq"
PQA_URI = "http://plasq.com/namespaces/pqa"

HEADER_LEN = 8
INDEX_MEMBER = "index.xml.gz"
TEXT_KINDS = {"Balloon": "B", "Caption": "C", "Lettering": "L"}
KIND_NAMES = {"B": "BALLOON", "C": "CAPTION", "L": "LETTERING"}

# Points; the co-linear threshold for layout warnings (bubbles whose
# vertical centres are within this distance count as one reading line).
DEFAULT_LINE_TOL = 10.0


# ---------------------------------------------------------------------------
# Reading / parsing
# ---------------------------------------------------------------------------

def read_comiclife(path):
    """Return (header_bytes, [(TarInfo, data_bytes_or_None), ...]) in member order."""
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) < HEADER_LEN:
        raise ValueError("%s: file too small to be a .comiclife file" % path)
    header = raw[:HEADER_LEN]
    if not header.startswith(b"fLmC"):
        sys.stderr.write("warning: %s: unexpected header %r (expected fLmC....); "
                         "continuing\n" % (path, header))
    members = []
    tf = tarfile.open(fileobj=io.BytesIO(raw[HEADER_LEN:]), mode="r:")
    try:
        for info in tf:
            data = tf.extractfile(info).read() if info.isreg() else None
            members.append((info, data))
    finally:
        tf.close()
    return header, members


def parse_index(xml_bytes):
    ET.register_namespace("cl", CL_URI)
    ET.register_namespace("pq", PQ_URI)
    ET.register_namespace("pqa", PQA_URI)
    return ET.fromstring(xml_bytes)


def serialize_index(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def get_index_bytes(header, members):
    for info, data in members:
        if info.name == INDEX_MEMBER:
            if data is None:
                raise ValueError("index.xml.gz member has no data")
            return gzip.decompress(data)
    raise ValueError("no %s member in archive" % INDEX_MEMBER)


# ---------------------------------------------------------------------------
# Text element collection
# ---------------------------------------------------------------------------

def tspan_text(tspan):
    return "".join(tspan.itertext())


def set_tspan_text(tspan, text):
    tspan.text = None
    children = list(tspan)
    if not children:
        tspan.text = text
    else:
        for c in children[:-1]:
            c.tail = None
        children[-1].tail = text


def local_tag(el):
    return el.tag.split("}", 1)[1] if "}" in el.tag else el.tag


def frame_key(el):
    f = el.find(CL + "frame")
    if f is not None:
        r = f.find(PQ + "rect")
        if r is not None:
            try:
                return (float(r.get(PQA + "y")), float(r.get(PQA + "x")))
            except (TypeError, ValueError):
                pass
    return (float("inf"), float("inf"))


def _frame_rect(el):
    f = el.find(CL + "frame")
    if f is None:
        return None
    r = f.find(PQ + "rect")
    if r is None:
        return None
    try:
        return (float(r.get(PQA + "x")), float(r.get(PQA + "y")),
                float(r.get(PQA + "w")), float(r.get(PQA + "h")))
    except (TypeError, ValueError):
        return None


def _center(el):
    r = _frame_rect(el)
    if r is None:
        return (0.0, 0.0)
    return (r[0] + r[2] / 2.0, r[1] + r[3] / 2.0)


def _balloon_bubbles(el):
    """The cl:Bubble children of a cl:Balloon (its visible bubble shapes)."""
    return list(el.iter(CL + "Bubble"))


# How much of a bubble's height a vertical offset may take up before the
# bubbles stop counting as one reading row (relative part of the band).
LINE_REL_TOL = 0.3


def _line_band(row, ib):
    """Effective vertical tolerance between an accumulated row and a new
    bubble (see reading_order_bubbles): the larger of the absolute
    tolerance and a fraction of the smaller bubble's height, so
    level-looking rows stay together even when the absolute tolerance is
    small."""
    h = min(row["h"], ib[1])
    return max(row["t"], LINE_REL_TOL * h)


def reading_order_bubbles(bubbles, tol=DEFAULT_LINE_TOL):
    """Sort Bubble elements in comic reading order: rows top to bottom,
    left to right within a row.

    Two bubbles share a row when the vertical offset between their centres
    is within the effective band for the pair (see _line_band).  Ties keep
    document order (stable)."""
    info = []
    for b in bubbles:
        r = _frame_rect(b)
        info.append((_center(b), r[3] if r else 0.0, tol))
    rows = []
    for pos, ib in sorted(enumerate(info),
                          key=lambda p: (p[1][0][1], p[1][0][0])):
        (cx, cy), h, t = ib
        if rows and abs(cy - rows[-1]["y"]) <= _line_band(rows[-1], ib):
            row = rows[-1]
            row["items"].append((pos, cx))
            row["y"] = (row["y"] * (len(row["items"]) - 1) + cy) / len(row["items"])
            row["h"] = min(row["h"], h)
        else:
            rows.append({"y": cy, "h": h, "t": t, "items": [(pos, cx)]})
    ordered = []
    for row in rows:
        row["items"].sort(key=lambda p: p[1])
        ordered.extend(bubbles[pos] for pos, _ in row["items"])
    return ordered


def gather_text_elements(children):
    """Return text elements among `children` (recursing into containers),
    in document order."""
    out = []
    for c in children:
        if local_tag(c) in TEXT_KINDS:
            out.append(c)
        else:
            out.extend(gather_text_elements(list(c)))
    return out


def get_pages(root):
    """Return the cl:Page elements in document order."""
    pages_el = root.find(CL + "pages")
    if pages_el is None:
        raise ValueError("no cl:pages element in index.xml")
    arr = pages_el.find(PQ + "array")
    return list(arr) if arr is not None else []


def _text_item(pageno, letter, index, el, line_tol):
    """Build one collected item.  For a multi-bubble speech chain the runs
    are flattened in reading order (see reading_order_bubbles); the item
    remembers that tspan order so `apply` maps edit lines back correctly."""
    bubbles = _balloon_bubbles(el) if letter == "B" else []
    tspans_doc = list(el.iter(PQ + "tspan"))
    tspans = tspans_doc
    if len(bubbles) > 1:
        tspans_ro = []
        for b in reading_order_bubbles(bubbles, line_tol):
            tspans_ro.extend(t for t in b.iter(PQ + "tspan"))
        if len(tspans_ro) == len(tspans_doc):
            tspans = tspans_ro
    return {
        "id": "P%d-%s%d" % (pageno, letter, index),
        "page": pageno,
        "kind": letter,
        "element": el,
        "lines": [tspan_text(t) for t in tspans],
        "tspans": tspans,
    }


def _bubble_centers(el):
    bubbles = _balloon_bubbles(el)
    if bubbles:
        return [_center(b) for b in bubbles]
    return [_center(el)]


def co_linear_warnings(pageno, page_items, tol):
    """Layout warnings for a page's balloons -- spots where a human reader
    could guess the reading order wrong:

    - "co-linear": two different balloons with bubbles nearly on the same
      horizontal line (within `tol` points).
    - "chain-stagger": within one flat/wide speech chain, two bubbles are
      staggered vertically by more than `tol` but less than half their
      horizontal offset -- the stagger risks a top-to-bottom misread of a
      left-to-right flow.
    - "chain-collinear": within one tall speech chain, two bubbles are
      nearly on the same horizontal line -- risks a left-to-right misread of
      a top-to-bottom flow.
    """
    balloons = [it for it in page_items if it["kind"] == "B"]
    out = []
    for i in range(len(balloons)):
        for j in range(i + 1, len(balloons)):
            best = None
            for _, y1 in _bubble_centers(balloons[i]["element"]):
                for _, y2 in _bubble_centers(balloons[j]["element"]):
                    dy = abs(y1 - y2)
                    if dy <= tol and (best is None or dy < best):
                        best = dy
            if best is not None:
                out.append({"page": pageno, "kind": "co-linear",
                            "a": balloons[i]["id"], "b": balloons[j]["id"],
                            "dy": round(best, 1)})
    for it in balloons:
        bubbles = _balloon_bubbles(it["element"])
        if len(bubbles) < 2:
            continue
        centers = [_center(b) for b in bubbles]
        width = max(c[0] for c in centers) - min(c[0] for c in centers)
        height = max(c[1] for c in centers) - min(c[1] for c in centers)
        for i in range(len(bubbles)):
            for j in range(i + 1, len(bubbles)):
                dx = abs(centers[i][0] - centers[j][0])
                dy = abs(centers[i][1] - centers[j][1])
                if width >= height:
                    if tol < dy <= 0.5 * dx:
                        out.append({"page": pageno, "kind": "chain-stagger",
                                    "id": it["id"],
                                    "dx": round(dx, 1), "dy": round(dy, 1)})
                else:
                    if dy < 0.5 * dx:
                        out.append({"page": pageno, "kind": "chain-collinear",
                                    "id": it["id"],
                                    "dx": round(dx, 1), "dy": round(dy, 1)})
    return out


def collect_text(root, line_tol=DEFAULT_LINE_TOL):
    """Walk cl:pages (NOT templatePages) and return (items, warnings).

    Items are in page order then reading order (frame y, then x; ties keep
    document order).  Each item: {"id", "page", "kind" (B/C/L), "element",
    "lines", "tspans"} where "lines"/"tspans" follow reading order for
    multi-bubble speech chains (see reading_order_bubbles).

    warnings: co-linear balloon pairs per page (see co_linear_warnings).
    """
    items = []
    warnings = []
    pages = get_pages(root)
    for pageno, page in enumerate(pages, 1):
        found = []
        els_el = page.find(CL + "elements")
        if els_el is not None:
            arr2 = els_el.find(PQ + "array")
            if arr2 is not None:
                found = list(arr2)
        texts = gather_text_elements(found)
        texts.sort(key=frame_key)  # stable: ties keep document order
        seq = {}
        page_items = []
        for el in texts:
            letter = TEXT_KINDS[local_tag(el)]
            seq[letter] = seq.get(letter, 0) + 1
            page_items.append(_text_item(pageno, letter, seq[letter], el, line_tol))
        items.extend(page_items)
        warnings.extend(co_linear_warnings(pageno, page_items, line_tol))
    return items, warnings


# ---------------------------------------------------------------------------
# Applying edits
# ---------------------------------------------------------------------------

def tspan_parent_map(root):
    pm = {}
    for parent in root.iter():
        for child in parent:
            pm[child] = parent
    return pm


def get_text_parent(element, pmap):
    """The pq:text element that should hold the text element's tspans."""
    text = next((t for t in element.iter(PQ + "text")), None)
    if text is not None:
        return text
    string = next((s for s in element.iter(CL + "string")), None)
    if string is not None:
        text = ET.SubElement(string, PQ + "text")
        return text
    string = ET.SubElement(element, CL + "string")
    return ET.SubElement(string, PQ + "text")


def apply_edits(root, edits, line_tol=DEFAULT_LINE_TOL):
    """Apply edits in place. Returns list of (id, old_lines, new_lines).

    Edit lines are consumed in the element's reading order (see
    collect_text), so an edits file built from `extract` output maps back
    onto the right runs, including reversed speech chains.
    """
    items, _ = collect_text(root, line_tol)
    items = {it["id"]: it for it in items}
    pmap = tspan_parent_map(root)
    changed = []
    for edit in edits:
        tid = edit["id"]
        if tid not in items:
            raise KeyError(tid)
        it = items[tid]
        el = it["element"]
        old_lines = it["lines"]
        lines = edit["lines"]
        tspans = list(it["tspans"])
        if lines and not tspans:
            # No existing runs: create bare tspans (default formatting).
            parent = get_text_parent(el, pmap)
            for line in lines:
                t = ET.SubElement(parent, PQ + "tspan")
                set_tspan_text(t, line)
            pmap.update({t: parent for t in list(parent.iter(PQ + "tspan"))
                         if t not in pmap})
        else:
            for t, line in zip(tspans, lines):
                set_tspan_text(t, line)
            for t in tspans[len(lines):]:
                tspan_parent = pmap.get(t)
                if tspan_parent is not None:
                    tspan_parent.remove(t)
            for line in lines[len(tspans):]:
                template = tspans[-1]
                nt = copy.deepcopy(template)
                set_tspan_text(nt, line)
                parent = pmap.get(template)
                if parent is None:
                    parent = get_text_parent(el, pmap)
                parent.append(nt)
                pmap[nt] = parent
        it["lines"] = list(lines)
        changed.append((tid, old_lines, list(lines)))
    return changed


# ---------------------------------------------------------------------------
# Repacking
# ---------------------------------------------------------------------------

def tarinfo_meta(info):
    """Compactable tuple of TarInfo metadata (everything except name)."""
    fields = ("type", "mode", "uid", "gid", "mtime", "size",
              "uname", "gname", "linkname", "pax_headers",
              "devmajor", "devminor", "rdevmajor", "rdevminor")
    return tuple(getattr(info, f, None) for f in fields)


def repack(header, members, new_index_xml):
    """Build new .comiclife bytes with only index.xml.gz replaced.

    Each member's TarInfo metadata (mode, uid/gid, mtime, uname/gname,
    pax_headers, ...) is carried over unchanged; only the index member's
    data is replaced.  The archive itself is re-serialized.
    """
    index_gz = gzip.compress(new_index_xml, compresslevel=9, mtime=0)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for info, data in members:
            ti = copy.deepcopy(info)
            if info.isreg():
                if info.name == INDEX_MEMBER:
                    data = index_gz
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            else:
                ti.size = 0
                tf.addfile(ti)
    return header + buf.getvalue()


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def cmd_extract(args):
    header, members = read_comiclife(args.file)
    root = parse_index(get_index_bytes(header, members))
    items, warnings = collect_text(root, args.line_tolerance)
    n_pages = len(get_pages(root))
    counts = {}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
    n_lines = sum(len(it["lines"]) for it in items)

    out = []
    out.append("# Comic Life text extraction")
    out.append("# File:     %s" % os.path.basename(args.file))
    out.append("# Pages:    %d" % n_pages)
    out.append("# Elements: %d (%s), %d text lines"
               % (len(items),
                  ", ".join("%d %s" % (counts[k], KIND_NAMES[k].lower() + "s")
                            for k in sorted(counts)),
                  n_lines))
    out.append("# IDs: P<page>-<K><n> (B=balloon, C=caption, L=lettering),")
    out.append("# reading order (top-to-bottom, left-to-right) within each page.")
    out.append("# Multi-bubble speech chains are emitted in reading order:")
    out.append("# rows top-to-bottom, left-to-right within a row.")
    out.append("# Each line is one text run; use the IDs in an edits file to")
    out.append("# replace the lines of that element.")
    out.append("")
    current_page = None
    for it in items:
        if it["page"] != current_page:
            current_page = it["page"]
            out.append("=== Page %d ===" % current_page)
        if it["lines"]:
            out.append("  %s  [%s]" % (it["id"], KIND_NAMES[it["kind"]]))
            for line in it["lines"]:
                out.append("    " + line)
        else:
            out.append("  %s  [%s]  (empty)" % (it["id"], KIND_NAMES[it["kind"]]))

    out.append("")
    out.append("# Co-linear bubble warnings (tolerance %.1fpt):" % args.line_tolerance)
    if warnings:
        for w in warnings:
            if w["kind"] == "co-linear":
                out.append("#   P%d: %s vs %s (dy=%.1fpt): bubbles are nearly on"
                           " the same line - consider offsetting one bubble's"
                           " Y slightly so the reading order is unambiguous"
                           % (w["page"], w["a"], w["b"], w["dy"]))
            elif w["kind"] == "chain-stagger":
                out.append("#   P%d: %s (speech chain): two bubbles are"
                           " staggered %.1fpt vertically across a left-to-right"
                           " flow - align them on one line (or separate the"
                           " rows further) so the reading order is unambiguous"
                           % (w["page"], w["id"], w["dy"]))
            else:
                out.append("#   P%d: %s (speech chain): two bubbles are nearly"
                           " on the same line within a top-to-bottom flow -"
                           " separate their vertical positions so the reading"
                           " order is unambiguous"
                           % (w["page"], w["id"]))
    else:
        out.append("#   none")

    text = "\n".join(out) + "\n"
    if args.o:
        with open(args.o, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        sys.stderr.write("wrote %s (%d elements)\n" % (args.o, len(items)))
    else:
        sys.stdout.write(text)

    if args.json:
        payload = {
            "file": os.path.basename(args.file),
            "pages": n_pages,
            "elements": {it["id"]: it["lines"] for it in items},
            "warnings": warnings,
        }
        with open(args.json, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
        sys.stderr.write("wrote %s\n" % args.json)
    return 0


def load_edits(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        if isinstance(data.get("edits"), list):
            data = data["edits"]
        else:
            data = [data]
    if not isinstance(data, list):
        raise ValueError("edits file must contain a list of edits")
    edits = []
    for i, e in enumerate(data):
        if not isinstance(e, dict) or "id" not in e:
            raise ValueError("edit %d: missing 'id'" % i)
        lines = e.get("lines")
        if lines is None:
            if "text" in e:
                if not isinstance(e["text"], str):
                    raise ValueError("edit %d: 'text' must be a string" % i)
                lines = [e["text"]]
            else:
                raise ValueError("edit %d: missing 'lines' (list of strings) "
                                 "or 'text' (string)" % i)
        if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
            raise ValueError("edit %d (%s): 'lines' must be a list of strings"
                             % (i, e["id"]))
        edits.append({"id": str(e["id"]), "lines": lines})
    return edits


def cmd_apply(args):
    header, members = read_comiclife(args.file)
    root = parse_index(get_index_bytes(header, members))
    items, _ = collect_text(root, args.line_tolerance)
    orig_items = {it["id"]: it for it in items}

    edits = load_edits(args.edits)
    unknown = [e["id"] for e in edits if e["id"] not in orig_items]
    if unknown:
        sys.stderr.write("error: unknown ID(s): %s\n" % ", ".join(unknown))
        sys.stderr.write("valid IDs on each page:\n")
        for page in sorted({it["page"] for it in orig_items.values()}):
            ids = [tid for tid in sorted(orig_items)
                   if orig_items[tid]["page"] == page]
            sys.stderr.write("  page %d: %s\n" % (page, ", ".join(ids)))
        return 2
    id_counts = Counter(e["id"] for e in edits)
    dupes = sorted(tid for tid, n in id_counts.items() if n > 1)
    if dupes:
        sys.stderr.write("error: duplicate ID(s) in edits: %s\n"
                         % ", ".join(dupes))
        return 2

    changed = apply_edits(root, edits, args.line_tolerance)
    new_xml = serialize_index(root)
    new_bytes = repack(header, members, new_xml)

    out_path = args.o or (os.path.splitext(args.file)[0] + "_edited.comiclife")
    with open(out_path, "wb") as f:
        f.write(new_bytes)
    sys.stderr.write("wrote %s (%.2f MB, %d edits)\n"
                     % (out_path, len(new_bytes) / 1e6, len(changed)))

    # ---- verification -------------------------------------------------
    ok = True
    try:
        h2, m2 = read_comiclife(out_path)
    except Exception as exc:
        sys.stderr.write("verification FAILED: cannot re-read output: %s\n" % exc)
        return 1
    if h2 != header:
        sys.stderr.write("verification FAILED: header changed\n")
        ok = False
    if [i.name for i, _ in m2] != [i.name for i, _ in members]:
        sys.stderr.write("verification FAILED: member order/names changed\n")
        ok = False
    else:
        for (i1, d1), (i2, d2) in zip(members, m2):
            if i1.name == INDEX_MEMBER:
                continue
            if d1 != d2 or tarinfo_meta(i1) != tarinfo_meta(i2):
                sys.stderr.write("verification FAILED: member %s changed "
                                 "(data or metadata)\n" % i1.name)
                ok = False
    new_root = parse_index(get_index_bytes(h2, m2))
    new_items, _ = collect_text(new_root, args.line_tolerance)
    new_items = {it["id"]: it for it in new_items}
    expected = {tid: new_lines for tid, _, new_lines in changed}
    if set(new_items) != set(orig_items):
        sys.stderr.write("verification FAILED: element ID set changed\n")
        ok = False
    else:
        for tid in orig_items:
            new = new_items[tid]["lines"]
            want = expected.get(tid, orig_items[tid]["lines"])
            if new != want:
                sys.stderr.write("verification FAILED: %s has unexpected text: %r\n"
                                 % (tid, new))
                ok = False
    status = "OK" if ok else "FAILED"
    sys.stderr.write("verification %s: %s/%d edits confirmed in output\n"
                     % (status, len(changed) if ok else "?", len(changed)))
    for tid, old, new in changed:
        marker = "" if old != new else "  (no change)"
        sys.stderr.write("  %s%s\n" % (tid, marker))
    return 0 if ok else 1


def cmd_diff(args):
    def text_map(path):
        header, members = read_comiclife(path)
        root = parse_index(get_index_bytes(header, members))
        items, _ = collect_text(root, args.line_tolerance)
        return {it["id"]: it for it in items}

    a = text_map(args.a)
    b = text_map(args.b)
    # Union of IDs, in A's order then B-only IDs in B's order.
    order = list(a)
    order.extend(tid for tid in b if tid not in a)
    n_changed = 0
    for tid in order:
        kind = (a.get(tid) or b.get(tid))["kind"]
        if tid not in b:
            n_changed += 1
            print("%s  [%s]  (removed in %s)" % (tid, KIND_NAMES[kind],
                                                 os.path.basename(args.b)))
            for line in a[tid]["lines"]:
                print("  - " + line)
        elif tid not in a:
            n_changed += 1
            print("%s  [%s]  (added in %s)" % (tid, KIND_NAMES[kind],
                                               os.path.basename(args.b)))
            for line in b[tid]["lines"]:
                print("  + " + line)
        elif a[tid]["lines"] != b[tid]["lines"]:
            n_changed += 1
            print("%s  [%s]" % (tid, KIND_NAMES[kind]))
            diff = difflib.unified_diff(a[tid]["lines"], b[tid]["lines"],
                                        fromfile=os.path.basename(args.a),
                                        tofile=os.path.basename(args.b),
                                        lineterm="")
            for line in diff:
                print("  " + line)
    if n_changed == 0:
        print("no text differences")
    else:
        print("%d element(s) differ" % n_changed)
    return 1 if n_changed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="comiclife_text.py",
        description="Extract, edit and repack Comic Life (.comiclife) text.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--line-tolerance", type=float, default=DEFAULT_LINE_TOL,
                        metavar="PT",
                        help="pt tolerance for treating bubbles as co-linear"
                             " in the layout warnings (default %(default)s)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("extract", parents=[common],
                       help="dump labelled, ID'd bubble text")
    p.add_argument("file", help="path to a .comiclife file")
    p.add_argument("-o", help="write the text report to this file (default: stdout)")
    p.add_argument("--json", help="also write {id: [lines]} JSON to this file")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("apply", parents=[common],
                       help="apply JSON edits and repack")
    p.add_argument("file", help="path to a .comiclife file")
    p.add_argument("edits", help="JSON edits file (list of {id, lines})")
    p.add_argument("-o", help="output path (default: <input>_edited.comiclife)")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("diff", parents=[common],
                       help="text-only diff between two .comiclife files")
    p.add_argument("a", help="first .comiclife file")
    p.add_argument("b", help="second .comiclife file")
    p.set_defaults(func=cmd_diff)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except (OSError, ValueError, KeyError, TypeError, EOFError,
            tarfile.TarError, ET.ParseError) as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
