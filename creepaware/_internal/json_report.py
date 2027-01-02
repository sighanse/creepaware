"""Write what a command found as JSON, for other programs (route_signals.py --json, gap_check.py --json).

Each report has "format" (raised when a field changes its meaning or goes), "version" (of these tools), "tool",
"board", "input_id", "ok" and "failed" (why it isn't ok, in fixed words); the rest is the command's own. The text on the
screen stays the same. A run that stops before its verdict leaves a report too: "failed" is then ["stopped"], and
"stopped" says why. Each entry of a list or table has one line: easy to search, and short for a program that pays for
every character.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from creepaware import __version__
from creepaware._internal import notices

FORMAT = 1


@dataclass(frozen=True)
class _Run:
    """A run whose report isn't written yet."""

    path: Path
    tool: str
    board: Path
    current: ClassVar[_Run | None] = None   # the one that goes on in this process


def file_type(ending: str) -> Callable[[str], Path]:
    """Return an argparse type for a file to write: it must end so, or a board or rule file could be replaced."""
    def path_of(text: str) -> Path:
        path = Path(text)
        if path.suffix != ending:
            raise argparse.ArgumentTypeError(f"must be a {ending} file, got {text}")
        return path
    return path_of


json_file = file_type(".json")


def add_options(ap: argparse._ActionsContainer, left_out: str) -> None:
    """Add --json and --json-brief to a command's options; left_out: what the brief report does without."""
    ap.add_argument("--json", type=json_file, metavar="FILE", help="write the result for other programs too")
    ap.add_argument("--json-brief", action="store_true", help=f"leave {left_out} out of the --json report")


def check_options(ap: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Stop when --json-brief stands alone: no report would be written, without a word."""
    if args.json_brief and not args.json:
        ap.error("--json-brief needs --json FILE")


def clear(path: Path | None) -> None:
    """Remove an earlier run's report or picture (or a symlink there): left by a run that stops, it would look new."""
    if path:
        path.unlink(missing_ok=True)


def begin(path: Path | None, tool: str, board: Path) -> None:
    """Start a run: forget the last one's report and warnings. path: where its own report will go, None: nowhere."""
    notices.start()
    clear(path)
    _Run.current = _Run(path, tool, board) if path else None


def stopped(why: str) -> None:
    """Write the report of a run that ends without a verdict, if it asked for one and hasn't written it."""
    if run := _Run.current:
        _Run.current = None
        with contextlib.suppress(OSError):   # a full disk may be why it stopped: that is told already
            write(run.path, run.tool, run.board, ["stopped"], {"stopped": why, "warnings": notices.told()})


def input_id(board: Path) -> str:
    """Return a short fingerprint of a board with its project and rule files: another one, and a report is outdated."""
    total = hashlib.sha256()
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        file = board.with_suffix(ext)
        total.update(hashlib.sha256(file.read_bytes()).digest() if file.is_file() else b"none")
    return total.hexdigest()[:16]


def layout(data: Mapping[str, object]) -> str:
    """Return data as JSON with a line per field, and one per entry of a field that holds lists or tables.

    What isn't printable is spelled out: shown in a terminal, a name from a board must not control it.
    """
    def text(value: object) -> str:
        plain = json.dumps(value, ensure_ascii=False, allow_nan=False)
        return plain if plain.isprintable() else "".join(c if c.isprintable() else json.dumps(c)[1:-1] for c in plain)

    def field(value: object) -> str:
        if isinstance(value, Mapping) and any(isinstance(v, Mapping | list) for v in value.values()):
            return "{\n" + ",\n".join(f"  {text(str(k))}: {text(v)}" for k, v in value.items()) + "\n }"
        if isinstance(value, list) and any(isinstance(v, Mapping | list) for v in value):
            return "[\n" + ",\n".join("  " + text(v) for v in value) + "\n ]"
        return text(value)
    return "{\n" + ",\n".join(f" {text(k)}: {field(v)}" for k, v in data.items()) + "\n}\n"


def write(path: Path | None, tool: str, board: Path, failed: Sequence[str], body: Mapping[str, object]) -> None:
    """Write a report to path; do nothing without one. failed: what is wrong, in fixed words; empty: ok."""
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"format": FORMAT, "version": __version__, "tool": tool, "board": board.name,
            "input_id": input_id(board), "ok": not failed, "failed": list(failed), **body}
    path.write_text(layout(data), encoding="utf-8")
    _Run.current = None
