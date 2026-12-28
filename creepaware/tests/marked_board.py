"""Write a board with a word of its own (MK...) in every place a KiCad board, project and rule file hold text."""
# ruff: noqa: E501  the board is as KiCad writes it: long lines, tabs
from __future__ import annotations

import json
from pathlib import Path

MARK = "MK"   # starts each of the words, and nothing else here does

BOARD = r"""(kicad_pcb
	(version 20260206)
	(generator "pcbnew")
	(generator_version "10.0")
	(general (thickness 1.6))
	(paper "A4")
	(title_block (title "MKTITLE") (date "MKDATE") (rev "MKREV") (company "MKCOMPANY") (comment 1 "MKCOMMENT1"))
	(layers (0 "F.Cu" signal "MKLAYERTOP") (2 "B.Cu" signal) (1 "F.Mask" user) (3 "B.Mask" user) (5 "F.SilkS" user) (25 "Edge.Cuts" user) (31 "F.CrtYd" user) (35 "F.Fab" user) (17 "Dwgs.User" user "MKLAYERUSER") (39 "User.1" user "MKUSERLAYER"))
	(setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035)) (layer "dielectric 1" (type "core") (thickness 1.51) (material "MKMATERIAL")) (layer "B.Cu" (type "copper") (thickness 0.035)) (copper_finish "MKFINISH")) (pad_to_mask_clearance 0))
	(property "MKBOARDPROP" "MKBOARDPROPVAL")
	(footprint "MKLIB:MKFOOTPRINT" (layer "F.Cu") (uuid "00000000-0000-4000-8000-000000000001") (at 105 110)
		(descr "MKDESCR") (tags "MKTAGS")
		(property "Reference" "MKREFA1" (at 0 -3 0) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))
		(property "Value" "MKVALUE" (at 0 3 0) (layer "F.Cu") (effects (font (size 1 1) (thickness 0.15))))
		(property "MKPROPNAME" "MKPROPVAL" (at 0 6 0) (layer "F.Cu") (effects (font (size 1 1) (thickness 0.15))))
		(path "/MKPATH") (sheetname "/MKSHEETNAME/") (sheetfile "MKSHEETFILE.kicad_sch") (component_classes (class "MKCOMPCLASS"))
		(attr smd)
		(fp_text user "MKFPTEXT" (at 0 5 0) (layer "F.Cu") (effects (font (size 1 1) (thickness 0.15))))
		(pad "MKPADNUM" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net "/MKSHEET{slash}X/MKNETLINE") (pinfunction "MKPINFUNC") (pintype "passive"))
		(pad "2" smd rect (at 4 0) (size 2 2) (layers "F.Cu") (net "MKNETB"))
		(zone (net "MKNETB") (layer "F.Cu") (uuid "00000000-0000-4000-8000-000000000020") (name "MKFPZONE")
			(hatch edge 0.5) (connect_pads (clearance 0.2)) (min_thickness 0.25) (fill yes (thermal_gap 0.5)
			(thermal_bridge_width 0.5)) (polygon (pts (xy 106.8 104) (xy 109.7 104) (xy 109.7 114) (xy 106.8 114)))
			(filled_polygon (layer "F.Cu") (pts (xy 107 104.5) (xy 109 104.5) (xy 109 109.5) (xy 107 109.5))))
		(model "/srv/MKUSERNAME/MKMODEL.step" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))
	)
	(footprint "MKLIB:MKFOOTPRINTB" (layer "F.Cu") (uuid "00000000-0000-4000-8000-000000000002") (at 125 110)
		(property "Reference" "U2" (at 0 -3 0) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))
		(property "Value" "MKVALUEB" (at 0 3 0) (layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))
		(attr smd)
		(pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net "/MKSHEET{slash}X/MKNETLINE"))
		(pad "2" smd rect (at 4 0) (size 2 2) (layers "F.Cu") (net "MKNETB"))
		(pad "3" smd rect (at 8 0) (size 2 2) (layers "F.Cu") (net "4711-0815"))
	)
	(gr_rect (start 100 100) (end 140 120) (stroke (width 0.1) (type default)) (fill no) (layer "Edge.Cuts") (uuid "00000000-0000-4000-8000-000000000003"))
	(gr_text "MKGRTEXT\nMKSECONDLINE" (at 120 105 0) (layer "F.Cu") (uuid "00000000-0000-4000-8000-000000000004") (effects (font (size 1 1) (thickness 0.15))))
	(gr_text_box "MKTEXTBOX" (start 110 115) (end 118 118) (layer "Dwgs.User") (uuid "00000000-0000-4000-8000-000000000005") (effects (font (size 1 1) (thickness 0.15))))
	(gr_line (start 110 108) (end 110 112) (stroke (width 0.2) (type default)) (layer "F.Cu") (uuid "00000000-0000-4000-8000-000000000006"))
	(segment (start 131 115) (end 133 115) (width 0.3) (layer "F.Cu") (net "MKNETORPHAN") (uuid "00000000-0000-4000-8000-000000000007"))
	(zone (net "MKNETB") (layer "B.Cu") (uuid "00000000-0000-4000-8000-000000000008") (name "MKZONE") (hatch edge 0.5) (connect_pads (clearance 0.2)) (min_thickness 0.25) (fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5)) (polygon (pts (xy 102 114) (xy 108 114) (xy 108 118) (xy 102 118))))
	(group "MKGROUP" (uuid "00000000-0000-4000-8000-000000000009") (members "00000000-0000-4000-8000-000000000006" "00000000-0000-4000-8000-000000000007"))
)
"""

# KiCad refuses this one: a remark after a rule's name. Also a quote that never ends, and names it doesn't know
REFUSED_RULES = """(version 1)
# don't change this for MKDRUCOMMENT
(rule "MKRULE main"  # MKTRAILCOMMENT isn't one
  (condition "A.NetClass == 'MKCLASS' && B.NetClass != 'MKCLASS' && B.NetName != '*MKPARTNET*'")
  (constraint creepage (min 6mm)))
(rule MKRULEBARE (layer "MKLAYERTOP")
  (condition "A.memberOfGroup('MKGR') || A.memberOfSheet('MKSH*') || A.memberOfFootprint('MKLIB:*')")
  (constraint clearance (min 0.3mm)))
(rule MKR3 (condition "A.MKPROPNAME == 'MKPROPVAL' && A.getField('MKPROPNAME')=='x' && A.hasComponentClass('MKCC')")
  (constraint clearance (min 0.3mm)))
(rule MKR4 (constraint assertion "A.MKASSERTPROP == 'x'"))
(rule "it's \\"MKBOTH\\" MKQUOTES" (condition "A.Type == 'Via'") (constraint creepage (min 2mm)))
"""

# KiCad takes this one, so that a command goes on and prints all it has to say
RULES = """(version 1)
# don't change this for MKDRUCOMMENT
(rule "MKRULE main"
  (condition "A.NetClass == 'MKCLASS' && B.NetClass != 'MKCLASS' && B.NetName != '*MKPARTNET*'")
  (constraint creepage (min 6mm)))
(rule MKRULEBARE (layer "F.Cu")
  (condition "A.memberOfGroup('MKGR') || A.memberOfSheet('MKSH*') || A.memberOfFootprint('MKLIB:*')")
  (constraint clearance (min 0.3mm)))
(rule MKR3 (condition "A.NetName == '*MKNETLINE' && B.NetName == 'MKNETB'") (constraint creepage (min 9mm)))
"""

PROJECT = {
    "board": {"design_settings": {"drc_exclusions": ["clearance|1|MKEXCL"], "rules": {}}},
    "text_variables": {"MKVAR": "MKVARVAL"}, "sheets": [["x", "MKPROSHEET"]],
    "net_settings": {
        "meta": {"version": 4},
        "classes": [{"name": "Default", "clearance": 0.2, "track_width": 0.3, "via_diameter": 0.8, "via_drill": 0.4},
                    {"name": "MKCLASS", "clearance": 0.3, "track_width": 0.5, "via_diameter": 0.8, "via_drill": 0.4}],
        "netclass_assignments": {"MKNETB": ["MKASSIGNEDCLASS"]},
        "netclass_patterns": [{"netclass": "MKCLASS", "pattern": "*MKNETLINE"},
                              {"netclass": "MKUNDEFCLASS", "pattern": "MKPATTERN*"}]}}

SETTINGS = """# for MKTOMLREMARK
[route]
poured = ["MKNETB", "MKPOURED"]  # not MKTOMLTAIL
pcb = "MKDIR/MKOTHER.kicad_pcb"
"""


def write(folder: Path, rules: str = RULES) -> Path:
    """Write the board, its project, rules and a creepaware.toml into a new folder in folder; return the board."""
    pcb = folder / "MKFOLDER" / "MKFILE-board.kicad_pcb"
    pcb.parent.mkdir()
    pcb.write_text(BOARD, encoding="utf-8")
    pcb.with_suffix(".kicad_dru").write_text(rules, encoding="utf-8")
    pcb.with_suffix(".kicad_pro").write_text(json.dumps(PROJECT), encoding="utf-8")
    (pcb.parent / "creepaware.toml").write_text(SETTINGS, encoding="utf-8")
    return pcb
