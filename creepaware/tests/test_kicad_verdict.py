"""Tests for kicad_verdict.py: what KiCad's DRC says of a whole board, and one verdict on that and the distances."""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from creepaware import api
from creepaware._internal import board_files, check_board, demo_board, final_checks, gap_check, kicad_cli, notices
from creepaware._internal.errors import BoardError
from creepaware._internal.kicad_verdict import MOST_SHOWN, Verdict, alongside
from creepaware._internal.route_signals import main as route

needs_kicad = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli")


def entry(kind: str, severity: str = "error", at: float = 1.0, **more: object) -> dict[str, Any]:
    """Return a violation as KiCad's report has it."""
    return {"type": kind, "severity": severity, "description": f"about {kind}",
            "items": [{"description": f"Track at {at}", "pos": {"x": at, "y": 2.0}}], **more}


def said(*violations: dict[str, Any], missing: int = 0, off: tuple[str, ...] = ()) -> dict[str, Any]:
    """Return a DRC report with missing unconnected items and these types ignored."""
    return {"violations": list(violations), "ignored_checks": [{"key": key} for key in off],
            "unconnected_items": [entry("unconnected_items", "warning", at) for at in range(missing)]}


def verdict(report: dict[str, Any], *, creepage: bool = False) -> Verdict:
    """Return the verdict of a report."""
    return Verdict.of(report, creepage=creepage)


def test_only_a_clean_report_passes() -> None:
    """Every error and missing connection fails, whether it is new or not, and whatever the project calls the latter."""
    assert not verdict(said()).failed
    assert verdict(said(entry("clearance"))).failed
    assert verdict(said(entry("courtyards_overlap"))).failed   # cosmetic for a router, but an error in this project
    assert verdict(said(missing=1)).failed
    assert verdict(said({"type": "new_in_kicad_11", "items": []})).failed   # no severity, no place: still a fault


def test_a_report_that_may_miss_faults_is_no_pass() -> None:
    """KiCad stops counting, warnings too, and what is excluded counts towards that; or the project hides open pads."""
    many = [entry("track_dangling", "warning", at, excluded=True) for at in range(final_checks.CAP)]
    got = verdict(said(*many))
    assert (got.failed, got.lost, got.faults) == (True, ["track_dangling"], [])
    assert not verdict(said(*many[1:])).failed
    assert verdict(said(missing=final_checks.CAP_OPEN)).lost == ["unconnected_items"]
    assert verdict(said(off=("unconnected_items",)), creepage=True).failed


def test_warnings_and_choices_are_told(capsys: pytest.CaptureFixture[str]) -> None:
    """A warning and an ignored type count for --strict; an exclusion and a cosmetic warning are only counted."""
    notices.start()
    got = verdict(said(entry("silk_overlap", "warning"), entry("clearance", excluded=True),
                       entry("lib_footprint_issues", "warning")))
    got.tell()
    assert (got.failed, got.cosmetic, got.excluded, notices.told()) == (False, 1, 1, [])
    assert "0 error(s), 0 warning(s); not listed: 1 cosmetic one(s), 1 the project excludes" in capsys.readouterr().out
    got = verdict(said(entry("track_dangling", "warning"), off=("clearance", "creepage", "missing_courtyard")))
    got.tell()
    assert not got.failed
    assert notices.told() == ["KiCad's DRC lists 1 warning(s)", "the project tells KiCad's DRC to ignore clearance"]
    assert verdict(said(off=("creepage",)), creepage=True).off == ["creepage"]   # KiCad was asked for it, and didn't


def test_the_list_is_short_on_the_screen_only(capsys: pytest.CaptureFixture[str]) -> None:
    """Errors come first, each kind is cut after some, and the report has them all; the brief one has no warnings."""
    got = verdict(said(entry("a_warning", "warning"), *(entry("clearance", at=at) for at in range(MOST_SHOWN + 3))))
    got.tell()
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "KICAD ERROR: clearance, about clearance: Track at 0 at (0.0, 2.0)"
    assert "  and 3 more of clearance" in lines
    assert len([line for line in lines if line.startswith("KICAD ERROR")]) == MOST_SHOWN
    full, brief = got.data(brief=False), got.data(brief=True)
    assert isinstance(full["faults"], list)
    assert isinstance(brief["faults"], list)
    assert (len(full["faults"]), len(brief["faults"]), brief["warnings"]) == (MOST_SHOWN + 4, MOST_SHOWN + 3, 1)
    assert brief["faults"][0] == {"type": "clearance", "severity": "error", "text": "about clearance: Track at 0",
                                  "x_mm": 0, "y_mm": 2.0}


@pytest.fixture
def routed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return the demo board, routed and filled."""
    pytest.importorskip("pcbnew")
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)
    monkeypatch.chdir(tmp_path)   # no creepaware.toml here
    drawn, out = tmp_path / "demo.kicad_pcb", tmp_path / "routed.kicad_pcb"
    demo_board.make(drawn)
    assert route([str(drawn), "--out", str(out), "--planes", "--poured", "--no-drc"]) == 0
    gap_check.fill(out)
    return out


def check(pcb: Path, *more: str) -> tuple[int, dict[str, Any]]:
    """Return the exit code and the JSON report of check --drc."""
    out = pcb.with_name("r.json")
    code = check_board.main([str(pcb), "--drc", "--json", str(out), *more])
    return code, json.loads(out.read_text(encoding="utf-8"))


def change(pcb: Path, what: str) -> None:
    """Spoil the longest track of a board: "thin" or "gone"."""
    import pcbnew
    board = pcbnew.LoadBoard(str(pcb))
    track = max(board.GetTracks(), key=lambda t: t.GetLength())
    if what == "thin":
        track.SetWidth(pcbnew.FromMM(0.05))
    else:
        board.Delete(track)
    pcbnew.SaveBoard(str(pcb), board)


@needs_kicad
def test_one_verdict_on_both(routed: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A sound board passes, also filled anew; the board file and what lies beside it stay as they are."""
    before = {p: p.read_bytes() for p in routed.parent.glob("routed*")}
    for more in ((), ("--fill",)):
        code, got = check(routed, *more)
        assert (code, got["ok"], got["drc"]["errors"]) == (0, True, 0)
        assert "verdict on both: nothing wrong found" in capsys.readouterr().out
    assert {p: p.read_bytes() for p in routed.parent.glob("routed*")} == before


@needs_kicad
@pytest.mark.parametrize(("what", "kind"), [("thin", "track_width"), ("gone", "unconnected_items")])
def test_what_only_kicad_sees_fails(routed: Path, what: str, kind: str, capsys: pytest.CaptureFixture[str]) -> None:
    """The distances are fine and check alone passes; with --drc it fails, says why and draws the place."""
    change(routed, what)
    assert check_board.main([str(routed)]) == 0
    picture = routed.with_name("p.svg")
    code, got = check(routed, "--picture", str(picture))
    assert (code, got["failed"], got["too_close"]) == (1, ["kicad_drc"], 0)
    assert kind in {f["type"] for f in got["drc"]["faults"]}
    assert "verdict on both: FAILED, KiCad's DRC" in capsys.readouterr().out
    assert kind in picture.read_text(encoding="utf-8")
    assert check(routed, "--fill")[1]["failed"] == ["kicad_drc"]   # from the report of the fill


@needs_kicad
def test_without_an_answer_there_is_no_pass(routed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exit 2 without kicad-cli, or when its check doesn't run through."""
    def missing(*_args: object) -> None:
        raise FileNotFoundError
    monkeypatch.setattr(kicad_cli, "_run", missing)
    with pytest.raises(SystemExit) as stop:
        check(routed)
    assert stop.value.code == 2
    with pytest.raises(BoardError):
        api.check_board(routed)


@needs_kicad
def test_the_same_verdict_from_python(routed: Path) -> None:
    """api.check_board() says what the command does, on a sound board and on one with a net open."""
    got = api.check_board(routed)
    assert (got.ok, got.kicad.faults) == (True, [])
    assert {gap.part for gap in got.gaps} == {"C1"}   # accepted, no fault
    change(routed, "gone")
    got = api.check_board(routed)
    assert not got.ok
    assert [f.kind for f in got.kicad.errors] == ["unconnected_items"]


@pytest.mark.skipif(os.name != "posix", reason="a shell script stands in for kicad-cli")
def test_kicad_stops_with_the_measuring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fault or Ctrl-C while the distances are measured doesn't wait for KiCad, which may take minutes."""
    fake = tmp_path / "bin" / "kicad-cli"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexec sleep 60\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake.parent), prepend=":")
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("", encoding="utf-8")

    def stopped_after(seconds: float) -> None:
        with alongside(pcb, creepage=False):
            time.sleep(seconds)
            raise KeyboardInterrupt

    start = time.monotonic()
    for seconds in (0, 1):   # before KiCad has started, and while it runs
        with pytest.raises(KeyboardInterrupt):
            stopped_after(seconds)
    assert time.monotonic() - start < 20
    assert not kicad_cli._running
