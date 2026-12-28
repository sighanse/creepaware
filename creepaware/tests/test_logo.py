"""The logo's two files: pictures only, and the same symbol in both."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parents[1]
TOP = FOLDER if (FOLDER / "logo.svg").exists() else FOLDER.parent   # in its own repository they are at the top
LOGOS = ("logo.svg", "logo-symbol.svg")
SVG = "http://www.w3.org/2000/svg"


@pytest.mark.parametrize("name", LOGOS)
def test_a_logo_draws_and_does_nothing_else(name: str) -> None:
    """No script, no event, nothing fetched from elsewhere, and no text that would need a font."""
    text = (TOP / name).read_text(encoding="utf-8")
    assert set(re.findall(r"<(\w+)", text)) <= {"svg", "title", "style", "path", "circle", "g"}
    assert not re.search(r"\bon\w+=|href|url\(|@import|<!", text.replace("<!--", ""))
    assert re.findall(r"https?://[^\"\s]+", text) == [SVG]


def test_both_logos_show_the_same_symbol() -> None:
    """The shapes of the symbol alone are all in the one with the name, so a change must be made in both."""
    named, alone = ((TOP / name).read_text(encoding="utf-8") for name in LOGOS)
    shapes = [line for line in alone.splitlines() if "<path" in line or "<circle" in line]
    assert len(shapes) == 4
    assert all(line in named.splitlines() for line in shapes)
