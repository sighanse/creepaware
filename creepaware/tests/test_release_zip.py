"""Tests for .github/release_zip.py and release_checks.py: a user's zip is whole, and no release test is left out."""
from __future__ import annotations

import re
import runpy
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from creepaware import __version__

FOLDER = Path(__file__).resolve().parents[1]
TOP = FOLDER.parent
pytestmark = pytest.mark.skipif(not (TOP / ".github" / "release_zip.py").exists() or not (TOP / ".git").exists(),
                                reason="only in creepaware's own repository")


@pytest.fixture
def unpacked(tmp_path: Path) -> Path:
    """Return the folder a user gets from the zip of the last commit."""
    made = runpy.run_path(str(TOP / ".github" / "release_zip.py"))["make"]("HEAD", tmp_path)
    with zipfile.ZipFile(made) as whole:
        whole.extractall(tmp_path)
    folder: Path = tmp_path / made.stem
    return folder


def test_the_zip_runs_and_has_no_tests(unpacked: Path) -> None:
    """The commands start from it as the README says."""
    assert not (unpacked / "creepaware" / "tests").exists()
    assert not (unpacked / "CLAUDE.md").exists()
    assert (unpacked / "creepaware" / "SKILL.md").is_file()
    run = subprocess.run([sys.executable, "creepaware", "--version"], cwd=unpacked, capture_output=True,
                         encoding="utf-8", check=True)
    assert run.stdout.strip() == f"creepaware {__version__}" == unpacked.name.replace("-", " ")


def test_every_link_in_its_texts_leads_somewhere(unpacked: Path) -> None:
    """What a text links to is in the zip."""
    links = {(text.name, link) for text in unpacked.glob("*.md")
             for link in re.findall(r"\]\(([^)#:]+)(?:#[^)]*)?\)", text.read_text(encoding="utf-8"))}
    assert ("README.md", "MANUAL.md") in links
    assert {link for link in links if not (unpacked / link[1]).exists()} == set()


def test_the_release_checks_run_every_random_test() -> None:
    """Each test with boards of its own numbers is among them; a version has numbers no other version has."""
    checks = runpy.run_path(str(TOP / ".github" / "release_checks.py"))
    alone = {p.stem for p in Path(__file__).parent.glob("test_*.py")
             if re.search(r"^if __name__ == .__main__.:\n(?:    .*\n)*.*int\(sys\.argv\[2\]\)",
                          p.read_text(encoding="utf-8"), re.MULTILINE)}
    assert alone == set(checks["RANDOM"])
    assert (checks["first_of"]("0.3.0"), checks["first_of"]("0.3.1")) == (300000, 301000)
    assert max(checks["RANDOM"].values()) < 1000
    assert checks["MISSING"].search("SKIPPED [2] creepaware/tests/test_x.py:3: needs kicad-cli to fill the pour")
    assert checks["MISSING"].search("SKIPPED [3] creepaware/tests/test_x.py:3: needs pyclipper")
