"""Tests for .github/release_notes.py: a release gets its own part of the changelog, and only with the right tag."""
from __future__ import annotations

import runpy
from pathlib import Path

import pytest

from creepaware import __version__

FOLDER = Path(__file__).resolve().parents[1]
TOP = FOLDER if (FOLDER / "CHANGELOG.md").exists() else FOLDER.parent   # in its own repository they are at the top
notes = runpy.run_path(str(TOP / ".github" / "release_notes.py"))["notes"]
LOG = ("# Changelog\n\n## [Unreleased]\nNothing yet.\n\n## [0.2.0] - 2027-01-31\n### Fixed\n- b\n\n"
       "## [0.1.0] - 2026-12-28\nFirst.\n")


def test_a_version_gets_its_own_part() -> None:
    """Neither the versions around it nor their headings come along, whether it is in the middle or last."""
    assert notes("v0.2.0", "0.2.0", LOG) == "### Fixed\n- b\n"
    assert notes("v0.1.0", "0.1.0", LOG) == "First.\n"


@pytest.mark.parametrize(("tag", "version", "log", "said"), [
    ("v0.2.0", "0.1.0", LOG, "__version__ is 0.1.0"), ("0.1.0", "0.1.0", LOG, "the tag is 0.1.0"),
    ("v0.3.0", "0.3.0", LOG, "no text"), ("v0.2.0", "0.2.0", LOG.replace(" - 2027-01-31", ""), "no text"),
    ("v0.2.0", "0.2.0", LOG.replace("### Fixed\n- b\n", ""), "no text"),
    ("v0.1.0", "0.1.0", "## [0x1.0] - 2026-12-28\nx", "no text")])
def test_a_tag_that_does_not_fit_stops(tag: str, version: str, log: str, said: str) -> None:
    """Another number, no v, no part, no date, an empty part, or a number that only looks alike."""
    with pytest.raises(ValueError, match=said):
        notes(tag, version, log)


def test_this_version_has_notes() -> None:
    """The changelog as it is now has a part for the code's version."""
    assert notes(f"v{__version__}", __version__, (TOP / "CHANGELOG.md").read_text(encoding="utf-8"))
