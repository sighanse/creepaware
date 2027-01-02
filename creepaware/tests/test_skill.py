"""Tests for SKILL.md, the instructions for AI assistants that use the tools: what it names exists."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from creepaware.__main__ import COMMANDS

FOLDER = Path(__file__).resolve().parents[1]
TEXT = (FOLDER / "SKILL.md").read_text(encoding="utf-8")
MANUAL = next(p for p in (FOLDER / "MANUAL.md", FOLDER.parent / "MANUAL.md") if p.is_file())


def options(command: str) -> set[str]:
    """Return the options that a command's --help lists."""
    told = subprocess.run([sys.executable, str(FOLDER), command, "--help"], capture_output=True,
                          encoding="utf-8", check=True)
    return set(re.findall(r"--[a-z][a-z-]+", told.stdout))


def test_the_head_is_as_the_format_wants_it() -> None:
    """The name is the folder's, and both texts are within the lengths that agentskills.io allows."""
    head = dict(line.split(": ", 1) for line in TEXT.split("---\n")[1].splitlines())
    assert head["name"] == FOLDER.name
    assert 0 < len(head["description"]) <= 1024
    assert 0 < len(head["compatibility"]) <= 500
    assert not any(": " in value for value in head.values())   # YAML would need quotes round it


def test_every_command_and_option_exists() -> None:
    """A command line has only options of that command; an option in the text belongs to one of them."""
    pytest.importorskip("pcbnew")
    lines = re.findall(r"python FOLDER ([a-z]+)([^`\n]*)", TEXT)
    used = {command for command, _ in lines}
    assert {"rules", "check", "route", "pour"} <= used <= set(COMMANDS)
    known = {command: options(command) for command in used}
    for command, rest in lines:
        assert set(re.findall(r"--[a-z][a-z-]+", rest)) <= known[command], (command, rest)
    assert set(re.findall(r"--[a-z][a-z-]+", TEXT)) <= set().union(*known.values())


def test_its_links_work_from_a_copied_folder() -> None:
    """The folder may be copied alone, so links are whole addresses; their headings are in the manual."""
    links = re.findall(r"\]\(([^)]+)\)", TEXT)
    assert links
    assert all(link.startswith("https://github.com/sighanse/creepaware/blob/main/MANUAL.md") for link in links)
    heads = re.findall(r"^#+ (.+)$", MANUAL.read_text(encoding="utf-8"), re.MULTILINE)
    anchors = {re.sub(r"[^\w -]", "", head.lower()).replace(" ", "-") for head in heads}
    assert {link.partition("#")[2] for link in links} - {""} <= anchors


def test_its_example_rule_is_read(tmp_path: Path) -> None:
    """With numbers put in, the program reads the rule and applies both distances to the mains nets."""
    pytest.importorskip("pcbnew")
    board = tmp_path / "board.kicad_pcb"
    subprocess.run([sys.executable, str(FOLDER), "demo", "--out", str(board)], capture_output=True, check=True)
    rule = TEXT.split("```\n(version 1)")[1].split("```")[0].replace("Xmm", "4mm").replace("Ymm", "7mm")
    board.with_suffix(".kicad_dru").write_text("(version 1)" + rule, encoding="utf-8")
    told = subprocess.run([sys.executable, str(FOLDER), "rules", str(board)], capture_output=True,
                          encoding="utf-8", check=True)
    by = "(rule 'Mains to the rest')"
    assert f"creepage 7 mm {by}, clearance 4 mm {by}: 18 net pairs" in told.stdout
