"""Tests for _internal/kicad/: the only modules that know KiCad's Python module, whose numbers they repeat."""
from __future__ import annotations

import ast
import random
import subprocess
import sys
from pathlib import Path

import pytest

from creepaware._internal.geometry import mm, nm
from creepaware._internal.kicad import board as kb

PACKAGE = Path(__file__).resolve().parents[1]


def imported(file: Path) -> set[str]:
    """Return the modules a file imports anywhere in it."""
    out: set[str] = set()
    for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {name.name for name in node.names}
        elif isinstance(node, ast.ImportFrom):
            out |= {node.module or "", *(f"{node.module}.{name.name}" for name in node.names)}
    return out


def test_no_other_module_uses_pcbnew() -> None:
    """KiCad 11 has no pcbnew: what has to be replaced stays in one folder, and the raw module with it."""
    inside = PACKAGE / "_internal" / "kicad"
    files = [f for f in [*PACKAGE.glob("*.py"), *(PACKAGE / "_internal").rglob("*.py")] if inside not in f.parents]
    assert len(files) > 50
    wrong = {"pcbnew", "creepaware._internal.kicad.module"}
    assert [f.name for f in files if imported(f) & wrong] == []
    assert "pcbnew" in imported(inside / "module.py")   # the test sees an import where there is one


def test_every_module_loads_without_kicad() -> None:
    """Help, options and rules are of use without a board; GitHub's checks have no KiCad either."""
    code = """if True:
        import importlib.util, pathlib, sys
        sys.modules["pcbnew"] = None   # as if it were not installed
        folder = pathlib.Path(sys.argv[1])
        sys.path.insert(0, str(folder.parent))
        for file in sorted((folder / "_internal").rglob("*.py")):
            if file.stem == "own_areas" and not importlib.util.find_spec("pyclipper"):
                continue   # loaded only by who asks for it
            importlib.import_module(".".join(file.relative_to(folder.parent).with_suffix("").parts))
        import creepaware.api"""
    done = subprocess.run([sys.executable, "-c", code, str(PACKAGE)], capture_output=True, encoding="utf-8",
                          check=False)
    assert done.returncode == 0, done.stderr


def test_the_numbers_are_kicads() -> None:
    """Layers have numbers of their own here, and lengths are turned into whole nanometres the same way."""
    pcbnew = pytest.importorskip("pcbnew")
    assert (pcbnew.F_Cu, pcbnew.B_Cu) == (kb.TOP, kb.BOTTOM)
    assert (pcbnew.F_Mask, pcbnew.B_Mask) == kb.MASKS
    rng = random.Random(1)   # noqa: S311 (test lengths)
    for length in [0.0, 0.1, 0.29, -0.29, 1.6, *(rng.uniform(-300, 300) for _ in range(5000))]:
        assert nm(length) == pcbnew.FromMM(length)
        assert mm(nm(length)) == pcbnew.ToMM(pcbnew.FromMM(length))
