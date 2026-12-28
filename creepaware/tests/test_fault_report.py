"""Tests for fault_report.py: the report holds what is needed and no name of the board."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from creepaware._internal import board_settings, gap_check
from creepaware._internal import fault_report as fr
from creepaware._internal.plain_rules import plain_condition, plain_rules
from creepaware.tests import marked_board

FOLDER = Path(__file__).resolve().parents[1]
BOARD = r"""(kicad_pcb
	(generator_version "10.0")
	(net 1 "/secret{slash}psu/HEATER")
	(footprint "x"
		(pad "1" smd rect
			(net "HEATER_EN")
		)
		(pad "2" smd rect
			(net "GND")
		)
	)
	(gr_text "Moon \"rover\" 3"
	)
	(segment
		(width 0.3)
	)
	(zone
		(name "big pour")
	)
)
"""
RULES = """(version 1)
# for the Moon rover
(rule "Heater to rest"
  (condition "A.NetClass == 'Hot' && B.NetName != '/sec*' && A.Type == 'Pad' && !A.memberOfFootprint('C1')")
  (constraint creepage (min 6.4mm)))
(rule bare (constraint clearance (min 1mm)))
"""
PROJECT = {"net_settings": {"classes": [{"name": "Default", "clearance": 0.2}, {"name": "Hot", "clearance": 3}]}}


@pytest.fixture
def board(tmp_path: Path) -> Path:
    """Return a board file with names of every kind, as text only."""
    pcb = tmp_path / "rover.kicad_pcb"
    pcb.write_text(BOARD, encoding="utf-8")
    pcb.with_suffix(".kicad_dru").write_text(RULES, encoding="utf-8")
    pcb.with_suffix(".kicad_pro").write_text(json.dumps(PROJECT), encoding="utf-8")
    return pcb


@pytest.fixture
def names(board: Path) -> fr.Names:
    """Return the names of that board."""
    out = fr.Names()
    fr.learn_board(out, board)
    return out


@pytest.mark.parametrize(("text", "hidden"), [
    ("pad U3.1 (net HEATER_EN) and HEATER at (1.5, 3)", "pad U3.1 (net net2) and net1 at (1.5, 3)"),
    ("/secret{slash}psu/HEATER is /secret/psu/HEATER", "net1 is net1"),   # one net, however it is written
    ("GND in class Default, HEATERS", "GND in class Default, HEATERS"),   # harmless names, and part of another word
    ("rule 'Heater to rest', bare: Hot", "rule 'rule1', rule2: class1"),
    ('PCB text \'Moon "rover" 3\' in zone big pour', "PCB text 'text1' in zone zone1"),
    ("wrote rover-routed.kicad_pcb from rover.kicad_pcb", "wrote board1-routed.kicad_pcb from board1")])
def test_each_kind_of_name_is_hidden(names: fr.Names, text: str, hidden: str) -> None:
    """The same name gives the same word, the longest name wins, and places and references stay."""
    assert names.hide(text) == hidden


def test_what_is_told_of_a_board(board: Path, names: fr.Names) -> None:
    """Counts, classes and rules are there, without names and remarks; KiCad's words and parts are kept."""
    text = "\n".join(fr.about_board(board, names))
    assert "3 nets, 1 parts, 2 pads, 1 tracks, 0 curved tracks, 0 vias, 1 zones" in text
    assert "net class class1: clearance 3" in text
    assert "A.NetClass == 'class1' && B.NetName != 'name1' && A.Type == 'Pad' && !A.memberOfFootprint('C1')" in text
    assert not any(word in text.lower() for word in ("rover", "heater", "secret", "hot"))


def test_names_given_as_options_are_hidden(tmp_path: Path) -> None:
    """Wildcards, NET=MM and files in options are names too; options and numbers aren't."""
    names = fr.Names()
    fr.learn_words(names, ["--neck", "LAMP=0.4", "--nets", "MOT*", "--cell", "0.1", f"--json={tmp_path / 'plan.json'}"])
    said = names.hide(f"--neck LAMP=0.4 --nets MOT* --cell 0.1 --json={tmp_path / 'plan.json'} plan")
    assert said == "--neck name1=0.4 --nets name2 --cell 0.1 --json=file1 file1"


def test_the_result_is_no_input(board: Path) -> None:
    """The board --out names is left out, written either way."""
    old = board.with_name("old.kicad_pcb")
    old.touch()
    for given in (["--pcb", str(board), "--out", str(old)], [f"--pcb={board}", f"--out={old}"]):
        assert list(fr.boards_in(given, Path())) == [board]


def test_a_broken_board_still_gives_a_report(board: Path, monkeypatch: pytest.MonkeyPatch,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    """A command that fails is what a report is for: exit 0, with its own end and output in the report."""
    pytest.importorskip("pcbnew")
    monkeypatch.chdir(board.parent)
    monkeypatch.setattr(board_settings, "FILE", board.parent / "creepaware.toml")
    board.with_suffix(".kicad_pro").write_text("{", encoding="utf-8")
    assert fr.main(["check", board.name, "--no-such-option"]) == 0
    text = Path("creepaware-report.md").read_text(encoding="utf-8")
    assert text.startswith(fr.HEAD)
    assert "exit code 2" in text
    assert "--no-such-option" in text
    assert "no net classes read" in text
    assert "rover" not in text
    assert str(board.parent) not in text
    assert "report written" in capsys.readouterr().out
    assert fr.main(["--names", "check", board.name, "--no-such-option"]) == 0   # an earlier report is replaced
    assert "rover" in Path("creepaware-report.md").read_text(encoding="utf-8")


def test_only_a_report_is_replaced(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Another file of that name, another ending or a missing folder stops it before the command runs."""
    notes = tmp_path / "notes.md"
    notes.write_text("mine", encoding="utf-8")
    for wrong in (notes, tmp_path / "x.kicad_pcb", tmp_path / "none" / "r.md"):
        with pytest.raises(SystemExit):
            fr.main(["--out", str(wrong), "check"])
    assert notes.read_text(encoding="utf-8") == "mine"
    assert "is no report" in capsys.readouterr().err


def test_a_long_output_keeps_both_ends() -> None:
    """The first and last lines stay, and the gap is told."""
    lines = [str(k) for k in range(1000)]
    short = fr.shortened(lines)
    assert (short[0], short[-1], len(short)) == ("0", "999", fr.FIRST + fr.LAST + 1)
    assert "500 lines left out" in short[fr.FIRST]
    assert fr.shortened(lines[:500]) == lines[:500]


def test_output_cannot_end_its_block() -> None:
    """A line of the block's own mark in the output doesn't close it."""
    for more in range(8):
        text = fr.compose([("Output", [fr.FENCE + "~" * more, "## Versions"])], replaced=False)
        assert [line for line in text.splitlines() if line.startswith(fr.FENCE)] == [fr.FENCE] * 2


@pytest.mark.skipif(sys.platform == "win32", reason="no such signal")
def test_a_run_stopped_by_hand_is_reported(tmp_path: Path) -> None:
    """Ctrl-C in a run that hangs still gives a report, with the place it stood at."""
    pytest.importorskip("pcbnew")
    pcb = tmp_path / "b.kicad_pcb"
    from creepaware._internal import demo_board
    demo_board.main(["--out", str(pcb)])
    with subprocess.Popen([sys.executable, str(FOLDER), "report", "route", "--pcb", str(pcb), "--out",
                           str(tmp_path / "o.kicad_pcb")], cwd=tmp_path, stdout=subprocess.PIPE, encoding="utf-8",
                          start_new_session=True) as p:
        assert p.stdout is not None
        p.stdout.readline()       # the route has begun
        time.sleep(0.2)
        os.killpg(p.pid, signal.SIGINT)
        p.communicate(timeout=60)
    text = (tmp_path / "creepaware-report.md").read_text(encoding="utf-8")
    assert p.returncode == 0
    assert "stopped by hand" in text
    assert "KeyboardInterrupt" in text


def test_a_boards_folder_is_hidden_for_files_beside_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A message may name the project file, which isn't there: its folder is no less private."""
    (tmp_path / "acme").mkdir()
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    board = Path("../acme/lonely.kicad_pcb")
    board.write_text("(kicad_pcb)", encoding="utf-8")
    names = fr.Names()
    fr.learn_board(names, board)
    for path in (board, board.with_suffix(".kicad_pro"), board.resolve().with_suffix(".kicad_dru")):
        assert "acme" not in names.hide(f"no project file {path}: missing")


COMMANDS = (["check", "BOARD"], ["check", "BOARD", "--ignore-inner-layers"], ["rules", "BOARD"],
            ["rules", "BOARD", "MKNETLINE", "MKNETB"], ["rules", "BOARD", "MKNETLIN", "MKNETB"],
            ["route", "--pcb", "BOARD", "--out", "../MKOUTDIR/MKOUT.kicad_pcb"],
            ["route", "--pcb", "BOARD", "--nets", "MKNOSUCH*"])


@pytest.mark.parametrize("rules", [marked_board.RULES, marked_board.REFUSED_RULES], ids=["taken", "refused"])
@pytest.mark.parametrize("argv", COMMANDS)
def test_no_name_of_a_marked_board_is_in_the_report(argv: list[str], rules: str, tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Every place that holds text has a word of its own there: none of them may show up."""
    pytest.importorskip("pcbnew")
    board = marked_board.write(tmp_path, rules)
    gap_check.fill(board)   # else the distance check stops there
    (tmp_path / "MKOUTDIR").mkdir()
    monkeypatch.chdir(board.parent)
    monkeypatch.setattr(board_settings, "FILE", board.parent / "creepaware.toml")
    assert fr.main([board.name if a == "BOARD" else a for a in argv]) == 0
    text = Path("creepaware-report.md").read_text(encoding="utf-8")
    assert [line for line in text.splitlines() if marked_board.MARK in line] == []
    assert "constraint creepage (min 6mm)" in text   # what a fault needs is still there
    assert "route.poured = " in text
    if rules == marked_board.RULES and "MKNOSUCH*" not in argv and "MKNETLIN" not in argv:   # it ran to its end
        assert {"check": "TOO CLOSE", "rules": "net1", "route": "pads part1.pad1, U2.1"}[argv[0]] in text
    assert ("KiCad can't read" in text) == (rules == marked_board.REFUSED_RULES)   # else the output is a full one


def test_a_rule_keeps_kicads_words_and_nothing_else() -> None:
    """Also in a file with a slip: what isn't known is hidden, never passed on."""
    def hide(kind: str, _name: str) -> str:
        return kind.upper()

    assert plain_condition("A.Type == 'Pad' && B.Layer=='F.Cu' && !A.memberOfFootprint('U1')", hide) == (
        "A.Type == 'Pad' && B.Layer=='F.Cu' && !A.memberOfFootprint('U1')")
    assert plain_condition("A.secret == 'x' && A.memberOfGroup('AB1') && secret(1.5mm)", hide) == (
        "A.MEMBER == 'NAME' && A.memberOfGroup('NAME') && MEMBER(1.5mm)")
    assert plain_condition("A.NetName == 'secret plan", hide) == "A.NetName == ?MEMBER MEMBER"
    assert plain_rules("(rule clearance (constraint cleerance (min 6,4mm))) # x", hide) == [
        "(rule RULE (constraint NAME (min 6,4mm)))"]
    assert "secret" not in "".join(plain_rules('(rule "a (condition "A.NetName == \'secret\'") secret', hide))


def test_a_settings_file_with_a_slip_is_not_shown(tmp_path: Path) -> None:
    """Neither one that is no TOML nor a key these tools don't know."""
    assert fr.about_settings('[route]\npoured = ["ACME')[0].startswith("not readable: ")
    assert "ACME" not in fr.about_settings('[route]\npoured = ["ACME')[0]
    assert fr.about_settings('[route]\nacme = "x"\n[acme]\npcb = "x"') == ["a table or key these tools don't know"] * 2
    assert fr.setting_words('[route]\nacme = "x"') == ["acme"]
    assert fr.about_settings("") == ["none"]
    names = fr.Names()
    fr.learn_words(names, [str(tmp_path / "ACMEdir" / "plan.kicad_pcb")])
    assert "ACME" not in names.hide(f"fill {tmp_path / 'ACMEdir' / 'plan-filled.kicad_pcb'} failed")


def test_names_of_digits_and_with_escapes_are_hidden() -> None:
    """A long number is a name; a short one stands in every distance. A name is known however it is printed."""
    names = fr.Names()
    names.add("net", "4711-0815")
    names.add("net", "2024")
    names.add("rule", "ACME\\motor")
    names.add("text", "ACME\nrover")
    assert names.hide("4711-0815, 2024") == "net1, 2024"
    assert names.hide(f"{'ACME' + chr(92) + 'motor'!r} rover") == "'rule1' text1"
    assert names.hide(json.dumps("ACME\nrover")) == '"text1"'


def test_a_link_is_not_written_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Also one that leads nowhere yet."""
    monkeypatch.chdir(tmp_path)
    Path("creepaware-report.md").symlink_to(tmp_path / "victim.txt")
    with pytest.raises(SystemExit):
        fr.main(["check", "none.kicad_pcb"])
    assert not (tmp_path / "victim.txt").exists()
