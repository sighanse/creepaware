"""Rewrite a rule file (.kicad_dru) for a fault report: KiCad's own words stay, all others are replaced.

It goes by what may stay, not by what must go: a name in a place nobody thought of is then hidden as well. Remarks are
left out. Nothing here needs the file to be right: a slip in it may be the fault the report is about.
"""
from __future__ import annotations

import re
from collections.abc import Callable

Hide = Callable[[str, str], str]   # (kind, name) -> what stands in its place

PIECE = re.compile(r'(?P<remark>#[^\n]*)|"(?P<text>(?:[^"\\]|\\[\s\S])*+)"?|(?P<sign>[()]|\s+)|(?P<word>[^\s()"]+)')
SIZE = re.compile(r"[-+]?[\d.,]+[a-z]{0,3}")
# the usual names of KiCad's layers, wildcards included
LAYER = re.compile(r"(?:[FB?*]|In\d{1,2})\.(?:Cu|Mask|SilkS|Silkscreen|Paste|Adhes|Adhesive|CrtYd|Courtyard|Fab)"
                   r"|Edge\.Cuts|Margin|outer|inner")
PART = re.compile(r"[A-Z]{1,2}[\d?*]{1,4}")   # a reference as nearly every board has it: it tells nothing
WORDS = frozenset({
    "version", "rule", "condition", "constraint", "layer", "severity", "min", "opt", "max", "error", "warning",
    "ignore", "exclusion", "disallow", "assertion", "annular_width", "bridged_mask", "clearance", "connection_width",
    "courtyard_clearance", "creepage", "diff_pair_gap", "diff_pair_uncoupled", "edge_clearance", "hole_clearance",
    "hole_size", "hole_to_hole", "length", "min_resolved_spokes", "physical_clearance", "physical_hole_clearance",
    "silk_clearance", "skew", "solder_mask_expansion", "solder_mask_sliver", "solder_paste_abs_margin",
    "solder_paste_rel_margin", "text_height", "text_thickness", "thermal_relief_gap", "thermal_spoke_width",
    "track_angle", "track_segment_length", "track_width", "via_count", "via_diameter", "via_dangling",
    "zone_connection", "within_diff_pairs", "track", "via", "micro_via", "buried_via", "blind_via", "through_via",
    "pad", "zone", "text", "graphic", "hole", "footprint", "solid", "thermal_reliefs", "none"})
MEMBERS = frozenset({
    "A", "B", "L", "AB", "Type", "NetClass", "NetName", "Net", "Name", "Layer", "Position_X", "Position_Y", "Width",
    "Hole_Size_X", "Hole_Size_Y", "Hole", "Diameter", "Orientation", "Locked", "Pad_Type", "Pad_Number", "Pad_Shape",
    "Pad_To_Die_Length", "Fabrication_Property", "Size_X", "Size_Y", "Via_Type", "Clearance_Override", "Reference",
    "Value", "Library_Link", "Description", "Keywords", "Component_Class", "Priority", "Text", "Thickness", "Shape",
    "insideCourtyard", "intersectsCourtyard", "insideFrontCourtyard", "intersectsFrontCourtyard",
    "insideBackCourtyard", "intersectsBackCourtyard", "insideArea", "intersectsArea", "enclosedByArea", "memberOf",
    "memberOfGroup", "memberOfFootprint", "memberOfSheet", "memberOfSheetOrChildren", "existsOnLayer", "isPlated",
    "isMicroVia", "isBlindVia", "isBuriedVia", "isBlindBuriedVia", "isCoupledDiffPair", "inDiffPair", "fromTo",
    "getField", "hasNetclass", "hasExactNetclass", "hasComponentClass", "true", "false", "null"})
VALUES = frozenset({"", "GND", "Default", "true", "false", "Pad", "Track", "Arc", "Via", "Zone", "Graphic", "Text",
                    "Text Box", "Dimension", "Table", "Table Cell", "Barcode", "Footprint", "Group", "Rule Area",
                    "Through-hole", "SMD", "Edge connector", "NPTH, mechanical", "Through", "Micro", "Blind/buried",
                    "Blind", "Buried"})
IN_CONDITION = re.compile(r"'(?P<value>[^']*)'|" + r'"(?P<other>[^"]*)"|'
                          r"(?P<size>(?<![\w.])[-+]?\d[\d.,]*[a-z]{0,3}(?!\w))|(?P<name>\w[\w.]*)|"
                          r"(?P<sign>&&|\|\||[=!<>]=|[-+*/<>!(),.]|\s+)|.", re.DOTALL)


def unquoted(text: str) -> str:
    """Return a KiCad string without its escapes."""
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t", "r": "\r"}.get(m[1], m[1]), text)


def plain_condition(text: str, hide: Hide) -> str:
    """Return a rule's condition with every value and member that isn't KiCad's own replaced."""
    out: list[str] = []
    function = ""   # the last name seen: what a value in brackets is handed to
    for m in IN_CONDITION.finditer(text):
        if (value := m["value"] if m["value"] is not None else m["other"]) is not None:
            stays = value in VALUES or LAYER.fullmatch(value) or (
                function == "memberOfFootprint" and PART.fullmatch(value))
            out.append(f"'{value if stays else hide('name', value)}'")
        elif m["name"]:
            parts = m["name"].split(".")
            function = parts[-1]
            out.append(".".join(p if p in MEMBERS or not p else hide("member", p) for p in parts))
        else:   # a sign nobody expects here may be a letter of a name whose quotes are wrong
            out.append(m["size"] or m["sign"] or "?")
    return "".join(out)


def plain_rules(text: str, hide: Hide) -> list[str]:
    """Return a rule file's lines without its remarks and with every name in it replaced; hide keeps the names."""
    out: list[str] = []
    before = ""   # the last word that isn't in quotes: it says what the next one is
    for m in PIECE.finditer(text):
        if m["text"] is not None:
            said = unquoted(m["text"])
            if before in {"condition", "assertion"}:
                said = plain_condition(said, hide)
            elif not (said in WORDS or LAYER.fullmatch(said)):
                said = hide("rule" if before == "rule" else "name", said)
            out.append('"' + said.replace("\\", "\\\\").replace('"', '\\"') + '"')
        elif (word := m["word"]) is not None:
            stays = word in WORDS or SIZE.fullmatch(word) or LAYER.fullmatch(word)
            out.append(word if stays and before != "rule" else hide("rule" if before == "rule" else "name", word))
        else:
            out.append(m["sign"] or "")
        if m["word"] or m["text"] is not None:
            before = m["word"] or ""
    return [line.rstrip() for line in "".join(out).splitlines() if line.strip()]
