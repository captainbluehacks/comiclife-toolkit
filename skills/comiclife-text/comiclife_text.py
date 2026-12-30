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

Speech is read at bubble level: nearby balloons merge into conversations
whose lines interleave in reading order (see --line-tolerance,
--conversation-gap, --flat-ratio and --row-slope).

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

# Points; vertical-centre tolerance for treating speech bubbles as one
# reading row, and the co-linear threshold for layout warnings.
DEFAULT_LINE_TOL = 10.0

# Maximum slope (vertical / horizontal offset of two bubble centres) for
# them to still count as one reading row -- the line joining them may tilt
# up to ~7.5 degrees from horizontal.
LINE_SLOPE_TOL = 0.13

# Points; speech balloons whose bubbles lie this close (nearest bubble
# centres, side by side rather than stacked vertically, transitively) are
# read as one conversation so their lines can interleave in reading order.
DEFAULT_CONVO_GAP = 350.0

# A speech cluster whose vertical centre span is at most this fraction of
# its horizontal span reads as a single left-to-right row.
DEFAULT_FLAT_RATIO = 0.5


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


def _row_major_units(units, tol, slope):
    """Sort reading units row-major: rows top to bottom, left to right
    within a row.

    A unit joins the current row when its vertical offset from the row's
    running reference centre is within the effective band: the larger of
    the absolute tolerance and `slope` times the horizontal offset (the
    line joining the centres may tilt up to ~7.5 degrees from horizontal
    at the default slope).  The slope part keeps level-looking rows
    together even when the absolute tolerance is small, while clearly
    stepped rows stay separate.  Ties keep document order (stable)."""
    rows = []
    for u in sorted(units, key=lambda u: (u["y"], u["x"])):
        if rows:
            row = rows[-1]
            dx = abs(u["x"] - row["x"])
            if abs(u["y"] - row["y"]) <= max(tol, slope * dx):
                row["items"].append(u)
                n = len(row["items"])
                row["x"] = (row["x"] * (n - 1) + u["x"]) / n
                row["y"] = (row["y"] * (n - 1) + u["y"]) / n
                continue
        rows.append({"x": u["x"], "y": u["y"], "items": [u]})
    ordered = []
    for row in rows:
        row["items"].sort(key=lambda u: u["x"])
        ordered.extend(row["items"])
    return ordered


def _order_cluster(units, tol, flat_ratio, slope):
    """Reading order for one conversation cluster.

    A flat cluster -- vertical centre span at most `flat_ratio` times the
    horizontal span -- is one left-to-right row: bubbles fanned across a
    panel read left to right even when the middle bubble sits lowest.
    Otherwise rows top-to-bottom, left-to-right within a row (see
    _row_major_units)."""
    xs = [u["x"] for u in units]
    ys = [u["y"] for u in units]
    width = max(xs) - min(xs)
    if width > 0 and max(ys) - min(ys) <= flat_ratio * width:
        return sorted(units, key=lambda u: u["x"])
    return _row_major_units(units, tol, slope)


def _convo_linked(a, b, gap):
    """True if any pair of units from a and b is close enough to belong
    to the same conversation: within `gap` points AND not stacked almost
    vertically (the line between them must be no steeper than 45 degrees,
    i.e. dy <= dx -- a large vertical gap is a panel boundary, not a
    conversation gap)."""
    for u1 in a:
        for u2 in b:
            dx = abs(u1["x"] - u2["x"])
            dy = abs(u1["y"] - u2["y"])
            if dy <= dx and (dx * dx + dy * dy) ** 0.5 <= gap:
                return True
    return False


def _conversation_clusters(units, gap):
    """Merge speech units into conversation clusters.

    Two speech balloons join (transitively) when any pair of their bubble
    centres is within `gap` points and side by side (see _convo_linked),
    so the lines of a two-speaker exchange interleave in reading order.
    Returns a list of clusters, each a list of units."""
    order = []
    per = {}
    for u in units:
        if local_tag(u["element"]) != "Balloon":
            continue
        key = id(u["element"])
        if key not in per:
            per[key] = []
            order.append(key)
        per[key].append(u)
    parent = list(range(len(order)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(order)):
        for j in range(i + 1, len(order)):
            if _convo_linked(per[order[i]], per[order[j]], gap):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj
    roots = []
    seen = set()
    for i in range(len(order)):
        r = find(i)
        if r not in seen:
            seen.add(r)
            roots.append(r)
    clusters = []
    for r in roots:
        cluster = []
        for i in range(len(order)):
            if find(i) == r:
                cluster.extend(per[order[i]])
        clusters.append(cluster)
    return clusters


def _page_unit_sequences(els, line_tol, convo_gap, flat_ratio, slope):
    """Build a page's reading units and return (flat, elements).

    Units: one per bubble of a speech balloon (so speech from different
    balloons can interleave), one per caption/lettering element.  Speech
    units are merged into conversation clusters (see
    _conversation_clusters); each cluster is internally ordered (see
    _order_cluster); clusters and standalone text elements are then
    grouped into rows top-to-bottom and read left-to-right within a row.

    `flat` is the fully interleaved reading sequence of unit dicts
    ({"x", "y", "element", "tspans"}); `elements` is the list of text
    elements in first-appearance order."""
    units = []
    for el in els:
        if local_tag(el) == "Balloon":
            bubbles = list(el.iter(CL + "Bubble"))
            bubble_tspans = [list(b.iter(PQ + "tspan")) for b in bubbles]
            if bubbles and sum(len(t) for t in bubble_tspans) == \
                    len(list(el.iter(PQ + "tspan"))):
                for b, ts in zip(bubbles, bubble_tspans):
                    cx, cy = _center(b)
                    units.append({"x": cx, "y": cy, "element": el,
                                  "tspans": ts})
                continue
        cx, cy = _center(el)
        units.append({"x": cx, "y": cy, "element": el,
                      "tspans": list(el.iter(PQ + "tspan"))})

    sequences = [_order_cluster(c, line_tol, flat_ratio, slope)
                 for c in _conversation_clusters(units, convo_gap)]
    for u in units:
        if local_tag(u["element"]) != "Balloon":
            sequences.append([u])

    rows = []
    for s in sorted(sequences,
                    key=lambda s: (min(u["y"] for u in s),
                                   min(u["x"] for u in s))):
        top = min(u["y"] for u in s)
        left = min(u["x"] for u in s)
        if rows:
            row = rows[-1]
            dx = abs(left - row["x"])
            if abs(top - row["y"]) <= max(line_tol, slope * dx):
                row["items"].append(s)
                n = len(row["items"])
                row["x"] = (row["x"] * (n - 1) + left) / n
                row["y"] = (row["y"] * (n - 1) + top) / n
                continue
        rows.append({"x": left, "y": top, "items": [s]})
    flat = []
    for row in rows:
        row["items"].sort(key=lambda s: min(u["x"] for u in s))
        for s in row["items"]:
            flat.extend(s)

    elements = []
    seen = set()
    for u in flat:
        key = id(u["element"])
        if key not in seen:
            seen.add(key)
            elements.append(u["element"])
    return flat, elements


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


def collect_text(root, line_tol=DEFAULT_LINE_TOL,
                 convo_gap=DEFAULT_CONVO_GAP,
                 flat_ratio=DEFAULT_FLAT_RATIO,
                 slope=LINE_SLOPE_TOL):
    """Walk cl:pages (NOT templatePages) and return (items, warnings, units).

    items: one per text element, in page order then reading order (each
    element's first appearance).  Each item: {"id", "page", "kind" (B/C/L),
    "element", "lines", "tspans"} where "lines"/"tspans" follow reading
    order -- for speech interleaved across a conversation, in the order
    the runs are read.

    units: the page-ordered list of (item, unit_lines) pairs giving the
    fully interleaved reading sequence (see _page_unit_sequences); an
    element's ID may appear in several units of one conversation.

    warnings: layout warnings per page (see co_linear_warnings).
    """
    items = []
    warnings = []
    units_seq = []
    pages = get_pages(root)
    for pageno, page in enumerate(pages, 1):
        found = []
        els_el = page.find(CL + "elements")
        if els_el is not None:
            arr2 = els_el.find(PQ + "array")
            if arr2 is not None:
                found = list(arr2)
        texts = gather_text_elements(found)
        flat, elements = _page_unit_sequences(texts, line_tol, convo_gap,
                                              flat_ratio, slope)
        seq = {}
        item_by_el = {}
        page_items = []
        for el in elements:
            letter = TEXT_KINDS[local_tag(el)]
            seq[letter] = seq.get(letter, 0) + 1
            it = {
                "id": "P%d-%s%d" % (pageno, letter, seq[letter]),
                "page": pageno,
                "kind": letter,
                "element": el,
                "lines": [],
                "tspans": [],
            }
            item_by_el[id(el)] = it
            items.append(it)
            page_items.append(it)
        for u in flat:
            it = item_by_el[id(u["element"])]
            it["lines"].extend(tspan_text(t) for t in u["tspans"])
            it["tspans"].extend(u["tspans"])
            units_seq.append((it, [tspan_text(t) for t in u["tspans"]]))
        warnings.extend(co_linear_warnings(pageno, page_items, line_tol))
    return items, warnings, units_seq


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


def apply_edits(root, edits, line_tol=DEFAULT_LINE_TOL,
                convo_gap=DEFAULT_CONVO_GAP,
                flat_ratio=DEFAULT_FLAT_RATIO,
                slope=LINE_SLOPE_TOL):
    """Apply edits in place. Returns list of (id, old_lines, new_lines).

    Edit lines are consumed in the element's reading order (see
    collect_text), so an edits file built from `extract` output maps back
    onto the right runs, including speech interleaved across a
    conversation.
    """
    items, _, _ = collect_text(root, line_tol, convo_gap, flat_ratio, slope)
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
    items, warnings, units_seq = collect_text(
        root, args.line_tolerance, args.conversation_gap,
        args.flat_ratio, args.row_slope)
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
    out.append("# in reading order (top-to-bottom, left-to-right) per page.")
    out.append("# Speech conversations interleave: an element's lines may")
    out.append("# appear in several places (the JSON carries the full line")
    out.append("# list per element).")
    out.append("# Each line is one text run; use the IDs in an edits file to")
    out.append("# replace the lines of that element.")
    out.append("")
    current_page = None
    last_key = None
    empty_seen = set()
    for it, unit_lines in units_seq:
        if it["page"] != current_page:
            current_page = it["page"]
            out.append("=== Page %d ===" % current_page)
            last_key = None
            empty_seen = set()
        key = id(it["element"])
        if unit_lines:
            if key != last_key:
                out.append("  %s  [%s]" % (it["id"], KIND_NAMES[it["kind"]]))
                last_key = key
            for line in unit_lines:
                out.append("    " + line)
        elif not it["tspans"] and key not in empty_seen:
            out.append("  %s  [%s]  (empty)" % (it["id"], KIND_NAMES[it["kind"]]))
            empty_seen.add(key)
            last_key = key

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
    items, _, _ = collect_text(root, args.line_tolerance,
                               args.conversation_gap, args.flat_ratio,
                               args.row_slope)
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

    changed = apply_edits(root, edits, args.line_tolerance,
                          args.conversation_gap, args.flat_ratio,
                          args.row_slope)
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
    new_items, _, _ = collect_text(new_root, args.line_tolerance,
                                   args.conversation_gap, args.flat_ratio,
                                   args.row_slope)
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
        items, _, _ = collect_text(root, args.line_tolerance,
                                   args.conversation_gap, args.flat_ratio,
                                   args.row_slope)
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
                        help="pt tolerance for one reading row and for the"
                             " co-linear layout warnings (default %(default)s)")
    common.add_argument("--conversation-gap", type=float,
                        default=DEFAULT_CONVO_GAP, metavar="PT",
                        help="pt distance within which speech bubbles join"
                             " the same conversation (default %(default)s)")
    common.add_argument("--flat-ratio", type=float,
                        default=DEFAULT_FLAT_RATIO, metavar="R",
                        help="a speech cluster whose vertical span is at"
                             " most R times its horizontal span reads as"
                             " one left-to-right row (default %(default)s)")
    common.add_argument("--row-slope", type=float, default=LINE_SLOPE_TOL,
                        metavar="S",
                        help="max dy/dx tilt of a reading row"
                             " (default %(default)s)")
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
