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


def collect_text(root):
    """Walk cl:pages (NOT templatePages) and return a list of dicts, in
    page order then reading order (frame y, then x; ties keep document order).

    Each item: {"id", "page", "kind" (B/C/L), "element", "lines"}.
    """
    items = []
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
        for el in texts:
            letter = TEXT_KINDS[local_tag(el)]
            seq[letter] = seq.get(letter, 0) + 1
            items.append({
                "id": "P%d-%s%d" % (pageno, letter, seq[letter]),
                "page": pageno,
                "kind": letter,
                "element": el,
                "lines": [tspan_text(t) for t in el.iter(PQ + "tspan")],
            })
    return items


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


def apply_edits(root, edits):
    """Apply edits in place. Returns list of (id, old_lines, new_lines)."""
    items = {it["id"]: it for it in collect_text(root)}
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
        tspans = list(el.iter(PQ + "tspan"))
        parent = get_text_parent(el, pmap)
        if lines and not tspans:
            # No existing runs: create bare tspans (default formatting).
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
    items = collect_text(root)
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
    orig_items = {it["id"]: it for it in collect_text(root)}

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

    changed = apply_edits(root, edits)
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
    new_items = {it["id"]: it for it in collect_text(new_root)}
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
    sys.stderr.write("verification %s: %d/%d edits confirmed in output\n"
                     % (status, len(changed) if ok else "?", len(changed)))
    for tid, old, new in changed:
        marker = "" if old != new else "  (no change)"
        sys.stderr.write("  %s%s\n" % (tid, marker))
    return 0 if ok else 1


def cmd_diff(args):
    def text_map(path):
        header, members = read_comiclife(path)
        root = parse_index(get_index_bytes(header, members))
        return {it["id"]: it for it in collect_text(root)}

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
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("extract", help="dump labelled, ID'd bubble text")
    p.add_argument("file", help="path to a .comiclife file")
    p.add_argument("-o", help="write the text report to this file (default: stdout)")
    p.add_argument("--json", help="also write {id: [lines]} JSON to this file")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("apply", help="apply JSON edits and repack")
    p.add_argument("file", help="path to a .comiclife file")
    p.add_argument("edits", help="JSON edits file (list of {id, lines})")
    p.add_argument("-o", help="output path (default: <input>_edited.comiclife)")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("diff", help="text-only diff between two .comiclife files")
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
