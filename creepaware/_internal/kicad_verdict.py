"""Judge a board by KiCad's own DRC: check --drc puts this beside the safety distances, for one verdict on both.

route and pour ask what is new against their input (final_checks.Drc). Here every fault counts: each error KiCad lists
and every missing connection. Its warnings are listed and fail the run with --strict only, but for the cosmetic ones
(final_checks.COSMETIC), which are just counted. What the project excludes or ignores is told, so that a pass doesn't
say more than it can. An exclusion is a choice someone made in KiCad for one place, so it is no warning. Creepage is
measured by gap_check.py; KiCad is asked for it only where that leaves it something.
"""
from __future__ import annotations

import argparse
import collections
import tempfile
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creepaware._internal import kicad_cli, notices
from creepaware._internal.final_checks import CAP, CAP_OPEN, COSMETIC, drc, ignored, place, uncounted

LIBRARY = frozenset({"lib_footprint_issues", "lib_footprint_mismatch"})   # run without the user's libraries: no news
OPEN = "unconnected_items"
MOST_SHOWN = 10   # faults of a kind that are printed; --json has all


@dataclass(frozen=True)
class Fault:
    """One thing KiCad's DRC lists. x, y: KiCad's page coordinates (mm) of its first item, None: it gives none."""

    kind: str
    error: bool
    text: str
    x: float | None
    y: float | None

    def line(self) -> str:
        """Return it as a line of text."""
        at = "" if self.x is None or self.y is None else f" at ({self.x:.1f}, {self.y:.1f})"
        return f"KICAD {'ERROR' if self.error else 'warning'}: {self.kind}, {self.text}{at}"

    def data(self) -> dict[str, object]:
        """Return it for the JSON report."""
        return {"type": self.kind, "severity": "error" if self.error else "warning", "text": self.text,
                "x_mm": self.x, "y_mm": self.y}


def _fault(entry: dict[str, Any], kind: str) -> Fault:
    """Return an entry of KiCad's report as a fault; what it doesn't call a warning is an error."""
    items = entry.get("items", [])
    text = ": ".join(t for t in (entry.get("description", ""), " / ".join(i["description"] for i in items)) if t)
    where = items[0]["pos"] if items else {"x": None, "y": None}
    if kind == OPEN and items:
        spot = place(entry)
        where = {"x": spot["x_mm"], "y": spot["y_mm"]}
    return Fault(kind, kind == OPEN or entry.get("severity") != "warning", text, where["x"], where["y"])


@dataclass(frozen=True)
class Verdict:
    """What KiCad's DRC says of a whole board."""

    faults: list[Fault]   # errors first; without the cosmetic warnings and what the project excludes
    cosmetic: int         # warnings that are only counted
    excluded: int         # faults the project excludes
    lost: list[str]       # types KiCad may have stopped counting
    off: list[str]        # types the project tells it to ignore

    @classmethod
    def of(cls, report: dict[str, Any], *, creepage: bool) -> Verdict:
        """Return the verdict of a DRC report (final_checks.drc); creepage: whether KiCad was asked for that too."""
        entries = [(v, v["type"]) for v in report.get("violations", []) if v["type"] not in LIBRARY]
        entries += [(u, OPEN) for u in report.get(OPEN, [])]
        counted = [_fault(entry, kind) for entry, kind in entries if not entry.get("excluded")]
        faults = [f for f in counted if f.error or f.kind not in COSMETIC]
        lost = uncounted(report) + ([OPEN] if len(report.get(OPEN, [])) >= CAP_OPEN else [])
        return cls(sorted(faults, key=lambda f: (not f.error, f.kind)), len(counted) - len(faults),
                   len(entries) - len(counted), lost, ignored(report, creepage=creepage))

    @property
    def errors(self) -> list[Fault]:
        """Return the faults that fail a board."""
        return [f for f in self.faults if f.error]

    @property
    def failed(self) -> bool:
        """Return True if something is wrong, or may be."""
        return bool(self.errors or self.lost or OPEN in self.off)

    def tell(self) -> None:
        """Print it, and warn of what leaves a doubt."""
        shown = collections.Counter[tuple[str, bool]]()
        for fault in self.faults:
            key = fault.kind, fault.error
            shown[key] += 1
            if shown[key] <= MOST_SHOWN:
                print(fault.line())
        for (kind, _error), number in shown.items():
            if number > MOST_SHOWN:
                print(f"  and {number - MOST_SHOWN} more of {kind}")
        warnings = len(self.faults) - len(self.errors)
        print(f"KiCad's DRC: {len(self.errors)} error(s), {warnings} warning(s); not listed: {self.cosmetic} "
              f"cosmetic one(s), {self.excluded} the project excludes")
        if self.lost:
            print(f"NOT ALL COUNTED: KiCad stops at some {CAP} of a kind, so others may be missing: "
                  f"{', '.join(self.lost)}")
        if warnings:
            notices.keep(f"KiCad's DRC lists {warnings} warning(s)")
        if self.off:
            notices.warn(f"the project tells KiCad's DRC to ignore {', '.join(self.off)}")

    def data(self, brief: bool) -> dict[str, object]:
        """Return it for the JSON report; brief: only the errors."""
        listed: Sequence[Fault] = self.errors if brief else self.faults
        return {"errors": len(self.errors), "warnings": len(self.faults) - len(self.errors),
                "cosmetic": self.cosmetic, "excluded": self.excluded, "not_all_counted": self.lost,
                "ignored": self.off, "faults": [f.data() for f in listed]}


@contextmanager
def alongside(pcb: Path, *, creepage: bool) -> Iterator[Callable[[], Verdict]]:
    """Run KiCad's DRC on a board file while the caller measures; yield what waits for its verdict.

    KiCad works in a process of its own, so on two processors both take as long as the slower one. If the caller stops,
    KiCad is stopped too. creepage: as for final_checks.drc().
    """
    with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(1) as pool:
        run = pool.submit(drc, pcb, Path(folder) / "drc.json", creepage=creepage)
        try:
            yield lambda: Verdict.of(run.result(), creepage=creepage)
        except BaseException:
            while not run.done():   # it may not have started KiCad yet
                kicad_cli.stop()
                wait([run], timeout=0.2)
            raise


def add_option(ap: argparse._ActionsContainer) -> None:
    """Add the option that asks for KiCad's DRC too."""
    ap.add_argument("--drc", action="store_true", help="run KiCad's DRC on the board as well (kicad-cli), for one "
                    "verdict on both; a big board takes minutes")
