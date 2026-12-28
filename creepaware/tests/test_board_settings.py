"""Tests for board_settings.py: a project's defaults for the routing and distance commands."""
from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from creepaware._internal import board_settings as bs


def write(folder: Path, text: str) -> Path:
    """Return a settings file with text."""
    file = folder / "creepaware.toml"
    file.write_text(text, encoding="utf-8")
    return file


def test_paths_start_at_the_file(tmp_path: Path) -> None:
    """Paths are taken from the file's own folder, wherever the command is run."""
    file = write(tmp_path, '[route]\npcb = "a/b.kicad_pcb"\npoured = ["GND", "+48V"]\n'
                 'full_width = ["Mains"]\n[check]\npcb = "c.kicad_pcb"\n')
    assert bs.load("route", file) == bs.Defaults(tmp_path / "a" / "b.kicad_pcb", None, ("GND", "+48V"),
                                                   ("Mains",))
    assert bs.load("check", file) == bs.Defaults(tmp_path / "c.kicad_pcb")


def test_the_pollution_degree_holds_for_both_commands(tmp_path: Path) -> None:
    """[board] is read whichever command asks; degree 2 without it."""
    file = write(tmp_path, "[board]\npollution_degree = 3\n[check]\npcb = 'c.kicad_pcb'\n")
    assert [bs.load(table, file).degree for table in ("route", "check")] == [3, 3]
    assert bs.load("route", write(tmp_path, "")).degree == 2


def test_the_ground_is_gnd_unless_the_project_names_others(tmp_path: Path) -> None:
    """An empty list is a choice too: no net is a plane."""
    for text, nets in (("", ("GND",)), ("plane_nets = ['/GND', '0V']\n", ("/GND", "0V")), ("plane_nets = []\n", ())):
        assert bs.load("route", write(tmp_path, "[route]\n" + text)).plane_nets == nets


def test_no_file_gives_no_defaults(tmp_path: Path) -> None:
    """The file is optional."""
    assert bs.load("route", tmp_path / "none.toml") == bs.Defaults()


@pytest.mark.parametrize(("text", "says"), [
    ("[route", "creepaware.toml"), ("[router]\n", "'router'"), ("pcb = 'x'\n", "'pcb'"),
    ("[route]\npored = []\n", "route.pored"), ("[route]\npoured = 'GND'\n", "list of strings"),
    ("[route]\npoured = [1]\n", "list of strings"),
    ("[route]\nplane_nets = '0V'\n", "list of strings"),
    ("[route]\nfull_width = 'Mains'\n", "list of strings"), ("[check]\npcb = 3\n", "must be a string"),
    ("[board]\npollution_degree = 4\n", "1, 2, 3"), ("[board]\npollution_degree = true\n", "1, 2, 3")])
def test_a_mistake_is_named(tmp_path: Path, text: str, says: str) -> None:
    """A misspelt or wrong entry stops the command instead of leaving a default out."""
    with pytest.raises(ValueError, match=r"creepaware\.toml") as error:
        bs.load("route", write(tmp_path, text))
    assert says in str(error.value)


def test_the_manual_lists_every_key() -> None:
    """Its example can be copied: it is read without a complaint and holds each table and key there is."""
    text = next(p for p in (bs.FILE.with_name("MANUAL.md"), Path(bs.__file__).parents[1] / "MANUAL.md") if p.is_file())
    example = text.read_text(encoding="utf-8").split("```toml\n")[1].split("```")[0]
    assert {name: set(body) for name, body in tomllib.loads(example).items()} == {n: set(k) for n, k in bs.KEYS.items()}
