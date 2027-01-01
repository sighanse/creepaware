"""Tests for errors.py and board_files.load_board(): a program gets an exception, a command its text and exit code."""
from __future__ import annotations

from pathlib import Path

import pytest

from creepaware._internal import check_board, show_rules
from creepaware._internal.board_files import load_board
from creepaware._internal.errors import BoardError, as_exit
from creepaware._internal.kicad import module


def test_a_command_ends_with_the_text_and_its_code(capsys: pytest.CaptureFixture[str]) -> None:
    """Every call of a decorated main() does; its return value passes through."""
    @as_exit(2)
    def main(broken: bool) -> int:
        if broken:
            raise BoardError("why")
        return 7

    assert main(broken=False) == 7
    for _ in range(2):
        with pytest.raises(SystemExit) as stop:
            main(broken=True)
        assert stop.value.code == 2
        assert capsys.readouterr().err == "why\n"


def test_other_faults_are_not_dressed_up() -> None:
    """A fault in the program itself keeps its traceback."""
    with pytest.raises(ZeroDivisionError), as_exit(2):
        raise ZeroDivisionError


@pytest.mark.parametrize("text", ["", "no board", "(kicad_pcb (version 20241229)"])
def test_a_file_that_is_no_board(text: str, tmp_path: Path) -> None:
    """KiCad hands back nothing, or complains: both are a BoardError with the file's name."""
    pytest.importorskip("pcbnew")
    pcb = tmp_path / "b.kicad_pcb"
    with pytest.raises(BoardError, match="no such board"):
        load_board(pcb)
    pcb.write_text(text, encoding="utf-8")
    with pytest.raises(BoardError, match=r"can't read .*b\.kicad_pcb"):
        load_board(pcb)


@pytest.mark.parametrize(("saved_by", "newer"), [("99.0", True), ("10.99", True), ("10.0", False), ("9.0", False)])
def test_a_board_of_a_newer_kicad_is_no_damaged_one(saved_by: str, newer: bool, tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """KiCad 10 tells the two apart no better than with None; who saved the file is in its first lines."""
    pytest.importorskip("pcbnew")
    monkeypatch.setattr(module.pcbnew, "GetMajorMinorVersion", lambda: "10.0")
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(f'(kicad_pcb\n\t(version 20991231)\n\t(generator "pcbnew")\n\t(generator_version "{saved_by}")\n)\n',
                   encoding="utf-8")
    with pytest.raises(BoardError, match=r"can't read .*b\.kicad_pcb") as stop:
        load_board(pcb)
    assert (f"KiCad {saved_by} saved it" in str(stop.value)) == newer
    assert ("downgrade --target 10.0" in str(stop.value)) == newer


@pytest.mark.parametrize("end", ["", "\n", '"', ' "*.Mask"'])
def test_a_board_cut_off_never_reaches_kicad(end: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """KiCad 10 hangs for ever on a file that ends inside a layer list."""
    pytest.importorskip("pcbnew")
    monkeypatch.setattr(module.pcbnew, "LoadBoard", lambda _: pytest.fail("KiCad was asked to read it"))
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (footprint "t" (pad "1" thru_hole circle (layers "*.Cu"' + end, encoding="utf-8")
    with pytest.raises(BoardError, match=r"can't read .*b\.kicad_pcb: the file is cut off"):
        load_board(pcb)


def test_the_commands_say_so_instead_of_crashing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Exit 2, no pass: the rules beside the file may be fine."""
    pytest.importorskip("pcbnew")
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("no board", encoding="utf-8")
    pcb.with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")
    pcb.with_suffix(".kicad_dru").write_text("(version 1)(rule r (constraint creepage (min 5mm)))", encoding="utf-8")
    for command in (check_board.main, show_rules.main):
        with pytest.raises(SystemExit) as stop:
            command([str(pcb)])
        assert stop.value.code == 2
        assert "KiCad can't read" in capsys.readouterr().err
