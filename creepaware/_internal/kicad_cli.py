"""Run KiCad's design rule check (kicad-cli) on a board file: the one place that starts it."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

from creepaware._internal.errors import BoardError


def drc(board: Path, report: Path, timeout: float, *options: str) -> subprocess.CompletedProcess[str]:
    """Run the check on board, with its JSON report (mm) in report; FileNotFoundError without kicad-cli.

    With an empty settings folder of its own: else KiCad first reads every footprint library of the user, 8 to 17 s for
    each run. A board's rules and severities stand in its own files, so the only thing that may differ is what is said
    of footprints that differ from their library. Raise BoardError when it takes longer than timeout (s).

    KiCad also writes its view settings (.kicad_prl) beside the board; they are put back as they were.
    """
    view = board.resolve().with_suffix(".kicad_prl")
    if view.is_symlink():
        raise BoardError(f"{view} is a link: KiCad would write to where it points. Remove it first")
    before = view.read_bytes() if view.is_file() else None
    try:
        return _run(board, report, timeout, options)
    finally:
        if before is not None:
            view.write_bytes(before)
        elif view.is_file():
            view.unlink()


def quick(board: Path, report: Path, timeout: float, *options: str) -> subprocess.CompletedProcess[str]:
    """Run drc() without KiCad's creepage check, which takes from minutes to hours where there is much copper.

    It runs on a copy whose project tells KiCad to ignore that type of fault, and never the unconnected items: whether
    a pour reaches its pads is read from them. Nothing else of the check depends on it, nor does the filling of zones:
    with --save-board among the options the board file is replaced by the copy.
    """
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / board.name
        for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
            if board.with_suffix(ext).is_file():
                shutil.copyfile(board.with_suffix(ext), copy.with_suffix(ext))
        _set_severities(copy.with_suffix(".kicad_pro"))
        done = _run(copy, report, timeout, options)
        if "--save-board" in options and not done.returncode:
            shutil.copyfile(copy, board)
        return done


def _set_severities(project: Path) -> None:
    """Have KiCad ignore creepage faults and report unconnected items; without the file it has no rules either."""
    if not project.is_file():
        return
    try:
        data = json.loads(project.read_text(encoding="utf-8"))
        place = data
        for key in ("board", "design_settings", "rule_severities"):
            place = place.setdefault(key, {})
        place |= {"creepage": "ignore", "unconnected_items": "error"}
    except (ValueError, AttributeError, TypeError):
        raise BoardError(f"{project.name} can't be read as a KiCad project") from None
    project.write_text(json.dumps(data), encoding="utf-8")


def _run(board: Path, report: Path, timeout: float, options: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run the check, see drc()."""
    with tempfile.TemporaryDirectory() as settings:
        try:
            return subprocess.run(["kicad-cli", "pcb", "drc", "--format", "json", "--units", "mm", *options,
                                   "-o", str(report), str(board.resolve())], check=False, capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=timeout,
                                  env={**os.environ, "KICAD_CONFIG_HOME": settings})
        except subprocess.TimeoutExpired:
            raise BoardError(f"kicad-cli took over {timeout:g} s on {board.name}: stopped") from None
