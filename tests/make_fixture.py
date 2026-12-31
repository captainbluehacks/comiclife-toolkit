#!/usr/bin/env python3
"""Generate a valid synthetic plasq Comic Life 3 .comiclife for testing.

The file is built on top of a real (blank) CL3 document --
``fixtures/template.comiclife`` -- so the result carries all the scaffolding
Comic Life needs to open a file: the ``cl:Comic`` document attributes,
stylesheet, master page, page size/margins, and the standard bundle members.
We then inject a small set of schema-faithful balloons, captions and lettering
elements (real element structure, real attribute names, valid unique object
IDs and object-refs) so the full extract/apply/diff round-trip can be
exercised without a real comic.

The committed ``fixtures/sample.comiclife`` is produced by this script and can
be opened directly in Comic Life. The round-trip test generates its own copy
in a temporary directory, so it does not depend on the checked-in fixture.

Usage:
    python make_fixture.py [OUT]   # OUT defaults to fixtures/sample.comiclife
"""

import copy
import os
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skills", "comiclife-text"))

from comiclife_text import (CL, PQ, PQA, read_comiclife, get_index_bytes,  # noqa: E402
                            parse_index, serialize_index, repack)

TEMPLATE = os.path.join(HERE, "fixtures", "template.comiclife")

# XML namespace declarations so the fragment builders can be parsed standalone.
# (parse_index/serialize_index register the same prefixes for the re-serialised doc.)
NS = (
    'xmlns:cl="http://plasq.com/namespaces/cl" '
    'xmlns:pq="http://plasq.com/namespaces/pq" '
    'xmlns:pqa="http://plasq.com/namespaces/pqa" '
)


def esc_text(s):
    """Escape text for an XML text node."""
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def esc_string(s):
    """Escape for a ``pq:string`` attribute (Comic Life URL-encodes spaces)."""
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;").replace(" ", "%20"))


def _num(value, type_):
    return '<pq:number pqa:number="%s" pqa:type="%s"/>' % (value, type_)


def _c(value):
    """A boolean-ish (type 'c') number."""
    return _num(value, "c")


def tspan(line):
    """A single text run. The visible text is the tail of the property-map."""
    return (
        "<pq:tspan>"
        '<pq:property-map pqa:version="3">'
        '<pq:property-key pqa:value="pq:foreground-color">'
        '<pq:calibrated-rgb-color-type pqa:r="0" pqa:g="0" pqa:b="0" pqa:a="1"/>'
        "</pq:property-key>"
        '<pq:property-key pqa:value="pq:font-name">'
        '<pq:font pqa:name="BlambotClassicBB" pqa:family="Blambot%20Classic%20BB" pqa:size="10"/>'
        "</pq:property-key>"
        '<pq:property-key pqa:value="pq:paragraph-style">'
        '<pq:paragraph-style pqa:align="left"><pq:tab-stops/></pq:paragraph-style>'
        "</pq:property-key>"
        "</pq:property-map>"
        + esc_text(line)
        + "</pq:tspan>"
    )


def text_block(lines):
    return "<pq:text>" + "".join(tspan(l) for l in lines) + "</pq:text>"


def caption_xml(oid, page, style, x, y, w, h, lines, panel=None):
    panel_ref = ('<pq:object-ref pqa:oid="%s"/>' % panel) if panel else ""
    return (
        '<cl:Caption ' + NS + 'pqa:oid="%s">'
        "<cl:lock>%s</cl:lock>"
        "<cl:angle>%s</cl:angle>"
        "<cl:clipToFrame>%s</cl:clipToFrame>"
        "<cl:elements><pq:array/></cl:elements>"
        '<cl:frame><pq:rect pqa:x="%s" pqa:y="%s" pqa:w="%s" pqa:h="%s"/></cl:frame>'
        '<cl:page><pq:object-ref pqa:oid="%s"/></cl:page>'
        "<cl:panel>%s</cl:panel><cl:group/>"
        '<cl:style><pq:object-ref pqa:oid="%s"/></cl:style>'
        '<cl:styleOverrides><pq:property-map pqa:version="3"/></cl:styleOverrides>'
        "<cl:string>%s</cl:string>"
        '<cl:margin><pq:size pqa:w="3" pqa:h="3"/></cl:margin>'
        "<cl:path/>"
        "</cl:Caption>"
    ) % (oid, _c(0), _c(0), _c(1), x, y, w, h, page, panel_ref, style,
         text_block(lines))


def panel_xml(oid, page, style, x, y, w, h):
    return (
        '<cl:Panel ' + NS + 'pqa:oid="%s">'
        "<cl:lock>%s</cl:lock>"
        "<cl:angle>%s</cl:angle>"
        "<cl:clipToFrame>%s</cl:clipToFrame>"
        "<cl:elements><pq:array/></cl:elements>"
        '<cl:frame><pq:rect pqa:x="%s" pqa:y="%s" pqa:w="%s" pqa:h="%s"/></cl:frame>'
        '<cl:page><pq:object-ref pqa:oid="%s"/></cl:page>'
        "<cl:panel/><cl:group/>"
        '<cl:style><pq:object-ref pqa:oid="%s"/></cl:style>'
        '<cl:styleOverrides><pq:property-map pqa:version="3"/></cl:styleOverrides>'
        "<cl:path/>"
        "</cl:Panel>"
    ) % (oid, _c(0), _c(0), _c(0), x, y, w, h, page, style)


def lettering_xml(oid, page, style, x, y, w, h, text, panel=None):
    # Real lettering stores its text as a plain pq:string (no tspans).
    panel_ref = ('<pq:object-ref pqa:oid="%s"/>' % panel) if panel else ""
    return (
        '<cl:Lettering ' + NS + 'pqa:oid="%s">'
        "<cl:lock>%s</cl:lock>"
        "<cl:angle>%s</cl:angle>"
        "<cl:clipToFrame>%s</cl:clipToFrame>"
        "<cl:elements><pq:array/></cl:elements>"
        '<cl:frame><pq:rect pqa:x="%s" pqa:y="%s" pqa:w="%s" pqa:h="%s"/></cl:frame>'
        '<cl:page><pq:object-ref pqa:oid="%s"/></cl:page>'
        "<cl:panel>%s</cl:panel><cl:group/>"
        '<cl:style><pq:object-ref pqa:oid="%s"/></cl:style>'
        '<cl:styleOverrides><pq:property-map pqa:version="3"/></cl:styleOverrides>'
        "<cl:topNodeIsEdited>%s</cl:topNodeIsEdited>"
        "<cl:bottomNodeIsEdited>%s</cl:bottomNodeIsEdited>"
        "<cl:path/>"
        "<cl:skew>%s</cl:skew>"
        "<cl:spread>%s</cl:spread>"
        "<cl:stagger>%s</cl:stagger>"
        '<cl:string><pq:string pqa:string="%s"/></cl:string>'
        "</cl:Lettering>"
    ) % (oid, _c(0), _c(0), _c(1), x, y, w, h, page, panel_ref, style,
         _c(0), _c(0), _num(0, "f"), _num(0, "f"), _num(0, "f"), esc_string(text))


def bubble_block(oid, master, page, style, x, y, w, h, lines, image):
    return (
        '<cl:Bubble pqa:oid="%s">'
        "<cl:lock>%s</cl:lock><cl:angle>%s</cl:angle><cl:clipToFrame>%s</cl:clipToFrame>"
        "<cl:elements><pq:array/></cl:elements>"
        '<cl:frame><pq:rect pqa:x="%s" pqa:y="%s" pqa:w="%s" pqa:h="%s"/></cl:frame>'
        '<cl:page><pq:object-ref pqa:oid="%s"/></cl:page>'
        "<cl:panel/><cl:group/>"
        '<cl:style><pq:object-ref pqa:oid="%s"/></cl:style>'
        '<cl:styleOverrides><pq:property-map pqa:version="3">'
        '<pq:property-key pqa:value="text_margin">%s</pq:property-key>'
        "</pq:property-map></cl:styleOverrides>"
        "<cl:string>%s</cl:string>"
        '<cl:margin><pq:size pqa:w="0" pqa:h="0"/></cl:margin>'
        '<cl:imageInfo><cl:ImageHelper pqa:oid="%s">'
        '<cl:imageHandle/><cl:imageRect><pq:rect pqa:x="0" pqa:y="0" pqa:w="0" pqa:h="0"/></cl:imageRect>'
        "<cl:flipVertical>%s</cl:flipVertical><cl:flipHorizontal>%s</cl:flipHorizontal>"
        "<cl:brightness>%s</cl:brightness><cl:saturation>%s</cl:saturation>"
        "<cl:contrast>%s</cl:contrast><cl:exposure>%s</cl:exposure>"
        "<cl:sharpness>%s</cl:sharpness><cl:blur>%s</cl:blur>"
        "</cl:ImageHelper></cl:imageInfo>"
        '<cl:master><pq:object-ref pqa:oid="%s"/></cl:master>'
        "<cl:type>%s</cl:type><cl:variety>%s</cl:variety><cl:curvature/>"
        "<cl:isTailEdited>%s</cl:isTailEdited>"
        "</cl:Bubble>"
    ) % (oid, _c(0), _c(0), _c(0), x, y, w, h, page, style, _num(0, "d"),
         text_block(lines), image, _c(0), _c(0), _num(0, "f"), _num(1, "f"),
         _num(1, "f"), _num(0, "f"), _num(0, "f"), _num(0, "f"), master,
         _num(0, "i"), _num(0, "f"), _c(0))


def chain_balloon_xml(oid, page, style, alloc, specs, panel=None):
    # A Balloon containing several Bubble children (a speech chain).
    # specs: list of (x, y, w, h, lines) in DOCUMENT order.  Comic Life stores
    # the tail-bearing bubble first, so real files often carry this in reverse
    # reading order -- the fixture does the same on purpose.
    panel_ref = ('<pq:object-ref pqa:oid="%s"/>' % panel) if panel else ""
    parts = [
        '<cl:Balloon ' + NS + 'pqa:oid="%s">' % oid,
        "<cl:lock>%s</cl:lock>" % _c(0),
        "<cl:angle>%s</cl:angle>" % _c(0),
        "<cl:clipToFrame>%s</cl:clipToFrame>" % _c(0),
        "<cl:elements><pq:array>",
    ]
    xs = [s[0] for s in specs]
    ys = [s[1] for s in specs]
    xe = [s[0] + s[2] for s in specs]
    ye = [s[1] + s[3] for s in specs]
    for (x, y, w, h, lines) in specs:
        parts.append(bubble_block(alloc(), oid, page, style, x, y, w, h,
                                  lines, alloc()))
    parts.append(tail_block(alloc(), alloc(), oid, page, style,
                            specs[0][0], specs[0][1], 30, 30))
    parts += [
        "</pq:array></cl:elements>",
        '<cl:frame><pq:rect pqa:x="%s" pqa:y="%s" pqa:w="%s" pqa:h="%s"/>'
        '</cl:frame>' % (min(xs), min(ys), max(xe) - min(xs), max(ye) - min(ys)),
        '<cl:page><pq:object-ref pqa:oid="%s"/></cl:page>' % page,
        "<cl:panel>%s</cl:panel><cl:group/>" % panel_ref,
        '<cl:style><pq:object-ref pqa:oid="%s"/></cl:style>' % style,
        '<cl:styleOverrides><pq:property-map pqa:version="3"/></cl:styleOverrides>',
        "<cl:type>%s</cl:type>" % _num(0, "i"),
        "</cl:Balloon>",
    ]
    return "".join(parts)


def tail_block(oid, node, master, page, style, x, y, w, h):
    pt = '<pq:point pqa:x="0" pqa:y="0"/>'
    return (
        '<cl:Tail pqa:oid="%s">'
        "<cl:lock>%s</cl:lock><cl:angle>%s</cl:angle><cl:clipToFrame>%s</cl:clipToFrame>"
        "<cl:elements><pq:array/></cl:elements>"
        '<cl:frame><pq:rect pqa:x="%s" pqa:y="%s" pqa:w="%s" pqa:h="%s"/></cl:frame>'
        '<cl:page><pq:object-ref pqa:oid="%s"/></cl:page>'
        "<cl:panel/><cl:group/>"
        '<cl:style><pq:object-ref pqa:oid="%s"/></cl:style>'
        '<cl:styleOverrides><pq:property-map pqa:version="3"/></cl:styleOverrides>'
        '<cl:master><pq:object-ref pqa:oid="%s"/></cl:master>'
        "<cl:curvature>"
        '<cl:PathNode pqa:oid="%s">'
        "<cl:type>%s</cl:type><cl:location>%s</cl:location>"
        "<cl:colinear>%s</cl:colinear><cl:cp1>%s</cl:cp1><cl:cp2>%s</cl:cp2>"
        "</cl:PathNode>"
        "</cl:curvature>"
        "<cl:endTail>%s</cl:endTail>"
        "<cl:edited>%s</cl:edited><cl:thought>%s</cl:thought>"
        "<cl:startTail>%s</cl:startTail>"
        "</cl:Tail>"
    ) % (oid, _c(0), _c(0), _c(0), x, y, w, h, page, style, master, node,
         _num(3, "i"), pt, _c(1), pt, pt, pt, _c(0), _c(0), pt)


def balloon_xml(oid, page, style, x, y, w, h, lines, alloc, panel=None):
    # A balloon owns a bubble (the text) and a tail, both referencing it as master.
    # Built by concatenating already-finalised fragments (the sub-blocks contain
    # literal '%', so they must not be embedded in a %-format template).
    rect = '<pq:rect pqa:x="%s" pqa:y="%s" pqa:w="%s" pqa:h="%s"/>' % (x, y, w, h)
    panel_ref = ('<pq:object-ref pqa:oid="%s"/>' % panel) if panel else ""
    return "".join([
        '<cl:Balloon ' + NS + 'pqa:oid="%s">' % oid,
        "<cl:lock>%s</cl:lock>" % _c(0),
        "<cl:angle>%s</cl:angle>" % _c(0),
        "<cl:clipToFrame>%s</cl:clipToFrame>" % _c(0),
        "<cl:elements><pq:array>",
        bubble_block(alloc(), oid, page, style, x, y, w, h, lines, alloc()),
        tail_block(alloc(), alloc(), oid, page, style, x, y + h // 2, 30, 30),
        "</pq:array></cl:elements>",
        "<cl:frame>%s</cl:frame>" % rect,
        '<cl:page><pq:object-ref pqa:oid="%s"/></cl:page>' % page,
        "<cl:panel>%s</cl:panel><cl:group/>" % panel_ref,
        '<cl:style><pq:object-ref pqa:oid="%s"/></cl:style>' % style,
        '<cl:styleOverrides><pq:property-map pqa:version="3"/></cl:styleOverrides>',
        "<cl:type>%s</cl:type>" % _num(0, "i"),
        "</cl:Balloon>",
    ])


class Oids:
    """Allocate fresh object IDs that never collide with existing ones."""

    def __init__(self, used):
        self.used = set(used)
        self.n = 900000000

    def __call__(self):
        while str(self.n) in self.used:
            self.n += 1
        self.used.add(str(self.n))
        return str(self.n)


def main(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    out = argv[1] if len(argv) > 1 else os.path.join(here, "fixtures", "sample.comiclife")

    if not os.path.exists(TEMPLATE):
        sys.exit("template not found: %s" % TEMPLATE)

    header, members = read_comiclife(TEMPLATE)
    root = parse_index(get_index_bytes(header, members))

    used = [el.get(PQA + "oid") for el in root.iter() if el.get(PQA + "oid") is not None]
    oid = Oids(used)

    # A valid style to reference (first StyleDef in the template stylesheet).
    style_defs = list(root.iter(CL + "StyleDef"))
    style = style_defs[0].get(PQA + "oid") if style_defs else "79496904"

    # Make it two pages: keep the template page, append a clone with a new ID.
    pages_arr = root.find(CL + "pages").find(PQ + "array")
    page1 = pages_arr[0]
    page2 = copy.deepcopy(page1)
    page2.set(PQA + "oid", oid())
    ref = page2.find(CL + "page")
    if ref is not None:
        obj = ref.find(PQ + "object-ref")
        if obj is not None:
            obj.set(PQA + "oid", page2.get(PQA + "oid"))
    pages_arr.append(page2)

    def element_array(page):
        arr = page.find(CL + "elements").find(PQ + "array")
        for child in list(arr):
            arr.remove(child)
        return arr

    def add(arr, xml_str):
        arr.append(ET.fromstring(xml_str))

    # Make it three pages: append a second clone for the speech-chain tests.
    page3 = copy.deepcopy(page1)
    page3.set(PQA + "oid", oid())
    ref3 = page3.find(CL + "page")
    if ref3 is not None:
        obj3 = ref3.find(PQ + "object-ref")
        if obj3 is not None:
            obj3.set(PQA + "oid", page3.get(PQA + "oid"))
    pages_arr.append(page3)

    # Make it four pages: append a clone for the panel-scoped reading tests.
    page4 = copy.deepcopy(page1)
    page4.set(PQA + "oid", oid())
    ref4 = page4.find(CL + "page")
    if ref4 is not None:
        obj4 = ref4.find(PQ + "object-ref")
        if obj4 is not None:
            obj4.set(PQA + "oid", page4.get(PQA + "oid"))
    pages_arr.append(page4)

    p1, p2, p3, p4 = (page1.get(PQA + "oid"), page2.get(PQA + "oid"),
                      page3.get(PQA + "oid"), page4.get(PQA + "oid"))
    a1 = element_array(page1)
    a2 = element_array(page2)
    a3 = element_array(page3)
    a4 = element_array(page4)

    # Page 1: caption (top-left), balloon (top-right), empty lettering (bottom).
    add(a1, caption_xml(oid(), p1, style, 10, 0, 190, 20, ["Chapter One."]))
    add(a1, balloon_xml(oid(), p1, style, 400, 0, 110, 70,
                        ["Hello world.", "Second line."], oid))
    add(a1, lettering_xml(oid(), p1, style, 10, 300, 190, 20, ""))
    # Page 2: balloon, lettering, two-line caption, plus a two-speaker
    # conversation: a two-bubble balloon whose two bubbles are separated by
    # a single-bubble balloon.  All three bubbles are within the 350pt
    # conversation gap and the cluster is flat (10pt vertical span over
    # 200pt), so it reads left to right with the lines interleaved:
    # P2-B2 line 1, P2-B3, P2-B2 line 2.
    add(a2, balloon_xml(oid(), p2, style, 10, 0, 110, 60,
                        ["Not if you are here."], oid))
    add(a2, lettering_xml(oid(), p2, style, 10, 100, 190, 20, "SFX"))
    add(a2, caption_xml(oid(), p2, style, 10, 200, 190, 40, ["The end.", "[fin]"]))
    add(a2, chain_balloon_xml(
        oid(), p2, style, oid,
        [(275, 260, 110, 40, ["Conv A one."]),
         (475, 260, 110, 40, ["Conv A two."])]))
    add(a2, balloon_xml(oid(), p2, style, 385, 270, 110, 40,
                        ["Conv B one."], oid))
    # Page 3: a three-bubble speech chain stored in REVERSED document order
    # (tail bubble first, as Comic Life writes it); reading order is
    # left to right.  Plus a near co-linear pair (dy=4pt -> warning) and a
    # clearly lower balloon (no warning).
    add(a3, chain_balloon_xml(
        oid(), p3, style, oid,
        [(390, 0, 110, 60, ["Gamma line."]),
         (200, 0, 110, 60, ["Beta line."]),
         (10, 0, 110, 60, ["Alpha line."])]))
    # On their own row (stacked well below the chain, so no conversation
    # link): a near co-linear pair (dy=4pt -> warning) and a clearly lower
    # balloon (no warning).
    add(a3, balloon_xml(oid(), p3, style, 10, 250, 110, 40,
                        ["First speaker."], oid))
    add(a3, balloon_xml(oid(), p3, style, 400, 254, 110, 40,
                        ["Second speaker."], oid))
    add(a3, balloon_xml(oid(), p3, style, 10, 320, 110, 40,
                        ["Lower balloon."], oid))
    # A wide two-bubble chain staggered 20pt vertically: more than the
    # default 10pt tolerance, but within the slope band (13% of the 290pt
    # horizontal offset = 37.7pt), so it is one reading row and still reads
    # left-to-right; the stagger earns a chain-stagger layout warning.
    add(a3, chain_balloon_xml(
        oid(), p3, style, oid,
        [(300, 440, 150, 100, ["Second thought."]),
         (10, 420, 150, 100, ["First thought."])]))
    # A tall three-bubble chain: the first two bubbles are staggered 20pt,
    # beyond the slope band for their 110pt horizontal offset (14.3pt), so
    # they are separate rows and the chain reads top-to-bottom; the near
    # co-linear pair earns a chain-collinear layout warning.
    add(a3, chain_balloon_xml(
        oid(), p3, style, oid,
        [(10, 740, 150, 50, ["Third step."]),
         (120, 580, 150, 50, ["Second step."]),
         (10, 560, 150, 50, ["First step."])]))
    # Page 4: panel-scoped reading order.  Four panels (left/right, top/bottom)
    # plus one floating lettering outside all panels.
    #
    # pr is declared BEFORE pl in document order on purpose: the report's
    # panel labels follow *reading* order, so the left panel (pl) reads as
    # "panel 1" and the right one (pr) as "panel 2".
    #
    # Top row: the two panels are separate reading blocks.  "Panel L two." is
    # far enough below "Panel R one." (50pt > 10 + 0.13*240) that the two
    # panels' balloons do NOT form a cross-panel conversation -- so panel
    # scoping reads the left panel fully (L one, L two) before the right
    # panel (R one, caption).  With --no-panels the pure-geometry read puts
    # "Panel R one." first (it sits higher), so this page distinguishes the
    # two modes.
    #
    # Bottom row: "Cross A." (left panel) and "Cross B." (right panel) are
    # within the 350pt conversation gap on one row, so the exchange spans
    # the two panels; the conversation is SPLIT, so each panel reads its own
    # bubble before its lower solo, in the cluster's relative order.  The
    # floating lettering reads last of all.
    pl, pr = oid(), oid()
    plm, prm = oid(), oid()
    add(a4, panel_xml(pr, p4, style, 250, 10, 220, 150))
    add(a4, panel_xml(pl, p4, style, 10, 10, 220, 150))
    add(a4, panel_xml(plm, p4, style, 10, 180, 220, 120))
    add(a4, panel_xml(prm, p4, style, 250, 180, 220, 120))
    add(a4, balloon_xml(oid(), p4, style, 20, 20, 110, 40,
                        ["Panel L one."], oid, panel=pl))
    add(a4, balloon_xml(oid(), p4, style, 120, 110, 110, 40,
                        ["Panel L two."], oid, panel=pl))
    add(a4, balloon_xml(oid(), p4, style, 260, 70, 110, 40,
                        ["Panel R one."], oid, panel=pr))
    add(a4, caption_xml(oid(), p4, style, 255, 110, 190, 20,
                        ["Caption in R."], panel=pr))
    add(a4, balloon_xml(oid(), p4, style, 20, 190, 110, 40,
                        ["Cross A."], oid, panel=plm))
    add(a4, balloon_xml(oid(), p4, style, 260, 190, 110, 40,
                        ["Cross B."], oid, panel=prm))
    # "ML solo." sits below AND left of "Cross A." (dx=20pt, dy=50pt --
    # steep down-left), so the pair earns a backslash layout warning.
    add(a4, balloon_xml(oid(), p4, style, 0, 240, 110, 40,
                        ["ML solo."], oid, panel=plm))
    add(a4, balloon_xml(oid(), p4, style, 260, 240, 110, 40,
                        ["MR solo."], oid, panel=prm))
    add(a4, lettering_xml(oid(), p4, style, 10, 350, 150, 20,
                          "Floating note."))

    data = repack(header, members, serialize_index(root))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as f:
        f.write(data)
    print("Wrote %s (%d bytes)" % (out, len(data)))


if __name__ == "__main__":
    main(sys.argv)
