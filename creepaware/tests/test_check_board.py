"""Tests for check_board.py: the command around the measuring, and what it leaves behind when it stops."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from creepaware.__main__ import main as creepaware
from creepaware._internal import board_files, check_board, demo_board, gap_check, notices
from creepaware._internal.route_signals import main as route

pytest.importorskip("pcbnew")
IDLE = '(rule "forgotten" (condition "A.NetClass == \'Gone\'") (constraint creepage (min 9mm)))'


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return the demo board without its pour, which needs kicad-cli."""
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)
    monkeypatch.chdir(tmp_path)   # no creepaware.toml here
    pcbnew = pytest.importorskip("pcbnew")
    pcb = tmp_path / "demo.kicad_pcb"
    demo_board.make(pcb)
    board = pcbnew.LoadBoard(str(pcb))
    for zone in list(board.Zones()):
        board.Delete(zone)
    pcbnew.SaveBoard(str(pcb), board)
    return pcb


def report(path: Path) -> dict[str, Any]:
    """Return a JSON report."""
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def add_rule(pcb: Path, text: str) -> None:
    """Put a rule first in a board's rule file: a creepage rule after C1's own would undo that one."""
    rules = pcb.with_suffix(".kicad_dru")
    rules.write_text(rules.read_text(encoding="utf-8").replace("(version 1)", "(version 1)" + text), encoding="utf-8")


def test_strict_fails_on_a_rule_that_fits_nothing(demo: Path, tmp_path: Path) -> None:
    """A forgotten net class is a warning; --strict makes the run fail on it, and the report says why."""
    out = tmp_path / "r.json"
    assert check_board.main([str(demo), "--strict", "--json", str(out)]) == 0
    assert report(out)["warnings"] == []
    add_rule(demo, IDLE)
    assert check_board.main([str(demo), "--json", str(out)]) == 0
    plain = report(out)
    assert (plain["ok"], len(plain["warnings"])) == (True, 1)
    assert "forgotten" in plain["warnings"][0]
    assert check_board.main([str(demo), "--strict", "--json", str(out)]) == 1
    assert report(out)["failed"] == ["warnings"]


def test_strict_counts_for_a_route(demo: Path, tmp_path: Path) -> None:
    """The same rule fails a route that is complete."""
    add_rule(demo, IDLE)
    argv = [str(demo), "--out", str(tmp_path / "r.kicad_pcb"), "--overwrite", "--json", str(tmp_path / "r.json")]
    route([*argv, "--strict"])
    assert "warnings" in report(tmp_path / "r.json")["failed"]
    with pytest.raises(SystemExit):
        route([*argv, "--strict", "--no-drc"])


def test_two_nets_only(demo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The answer says what is asked, what is there, and that it is no verdict on the board."""
    out = tmp_path / "r.json"
    assert check_board.main([str(demo), "LINE", "+12V", "--json", str(out)]) == 0
    said, got = capsys.readouterr().out, report(out)
    assert "only this pair was measured: no verdict on the board" in said
    assert got["only_pair"] == ["LINE", "+12V"]
    assert got["creepage"]["needed_mm"] == 6.4
    assert got["creepage"]["nearest"]["gap_mm"] == pytest.approx(13.4, abs=0.03)
    assert (got["too_close"], got["clearance"]["needed_mm"]) == (0, 5.0)
    rules = demo.with_suffix(".kicad_dru")
    rules.write_text(rules.read_text(encoding="utf-8").replace("6.4mm", "40mm"), encoding="utf-8")
    assert check_board.main([str(demo), "LINE", "+12V", "--json", str(out)]) == 1
    got = report(out)
    assert got["failed"] == ["too_close"]
    assert got["too_close"] == len([g for g in got["gaps"] if not g["accepted_part"]]) > 0


@pytest.mark.parametrize("more", [["LINE"], ["LINE", "LINE"], ["LINE", "GDN"], ["A", "B", "C"],
                                  ["LINE", "GND", "--picture", "p.svg"], ["LINE", "GND", "--drc"],
                                  ["LINE", "GND", "--distances", "d.md"],
                                  ["--json-brief"]])
def test_a_wrong_question_is_no_pass(more: list[str], demo: Path) -> None:
    """Exit 2 for one net, the same net twice, a slip in a name, and options that don't go together."""
    with pytest.raises(SystemExit) as stop:
        check_board.main([str(demo), *more])
    assert stop.value.code == 2


def test_the_distances_as_a_file(demo: Path, tmp_path: Path) -> None:
    """The record and the report hold the same rows; the verdict stays the one without them."""
    out, table = tmp_path / "r.json", tmp_path / "new" / "d.md"
    assert check_board.main([str(demo), "--json", str(out)]) == 0
    assert "nearest" not in report(out)
    assert check_board.main([str(demo), "--distances", str(table), "--json", str(out)]) == 0
    rows, text = report(out)["nearest"], table.read_text(encoding="utf-8")
    assert {(r["kind"], tuple(r["between"])) for r in rows} >= {("creepage", ("Default", "Mains")),
                                                                ("clearance", ("Default", "Mains"))}
    assert sum(line.startswith("| ") for line in text.splitlines()) == len(rows) + 2   # two heads
    assert '(rule "C1 own pads"' in text
    table.write_text("old", encoding="utf-8")
    demo.with_suffix(".kicad_dru").write_text("(version 1)", encoding="utf-8")
    with pytest.raises(SystemExit):
        check_board.main([str(demo), "--distances", str(table)])
    assert not table.exists()   # a run that stops leaves no record of an earlier one


def test_a_run_that_stops_says_why_in_the_report(demo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 capsys: pytest.CaptureFixture[str]) -> None:
    """A board that can't be judged, a wrong option, Ctrl-C, a fault of ours: never ok, and never no report."""
    out = tmp_path / "r.json"
    argv = ["check", str(demo), "--json", str(out)]

    def stops(code: int, why: str, *more: str) -> None:
        try:
            got = creepaware([*argv, *more])
        except SystemExit as e:
            got = e.code if isinstance(e.code, int) else 1
        capsys.readouterr()
        data = report(out)
        assert (got, data["ok"], data["failed"]) == (code, False, ["stopped"])
        assert why in data["stopped"]
        out.unlink()

    stops(2, "wrong option", "LINE")
    stops(2, "no net 'GDN'", "LINE", "GDN")
    for fault, code, why in ((KeyboardInterrupt(), 130, "Ctrl-C"), (OSError(28, "No space left"), 2, "No space left"),
                             (KeyError("x"), 2, "a fault of creepaware itself: KeyError")):
        def broken(*_args: object, fault: BaseException = fault) -> None:
            raise fault
        with monkeypatch.context() as patch:
            patch.setattr(gap_check, "gaps_of", broken)
            stops(code, why)
    demo.with_suffix(".kicad_dru").write_text("(version 1)", encoding="utf-8")
    stops(2, "no creepage rule")
    demo.unlink()
    stops(2, "no such board")


def test_a_finished_run_is_not_reported_as_stopped(demo: Path, tmp_path: Path) -> None:
    """Its report stands when the next run, without one, stops; and that run warns of nothing it hasn't seen."""
    out = tmp_path / "r.json"
    add_rule(demo, IDLE)
    assert creepaware(["check", str(demo), "--json", str(out)]) == 0
    with pytest.raises(SystemExit):
        creepaware(["check", str(demo), "LINE", "GDN"])
    assert report(out)["ok"]
    assert not any("forgotten" in w for w in notices.told())


@pytest.mark.skipif(os.name != "posix", reason="signals")
def test_a_report_from_the_command_line(demo: Path, tmp_path: Path) -> None:
    """The same through a process of its own, as a script would call it."""
    demo.with_suffix(".kicad_dru").write_text("(version 1)(rule", encoding="utf-8")
    root = Path(check_board.__file__).resolve().parents[1]
    run = subprocess.run([sys.executable, str(root), "check", str(demo), "--json", str(tmp_path / "r.json")],
                         capture_output=True, encoding="utf-8", check=False)
    assert run.returncode == 2
    assert report(tmp_path / "r.json")["failed"] == ["stopped"]
    assert report(tmp_path / "r.json")["stopped"].splitlines()[0] in run.stderr
