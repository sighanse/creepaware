"""Judge a routed board: KiCad's own DRC, and the safety distances with the pours filled."""
from __future__ import annotations

import collections
import json
import shutil
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from creepaware._internal import board_copper, gap_check, kicad_cli, notices, progress, surface
from creepaware._internal import kicad_rules as kr
from creepaware._internal.board_files import FILLED, copy_rules, fresh, load_board
from creepaware._internal.errors import BoardError

DRC_TIMEOUT = 1800      # s, one kicad-cli DRC run (a big poured board takes minutes)
CAP = 199               # KiCad stops counting a type of violation there (some go on a little)
CAP_OPEN = 499          # and there the unconnected items
COSMETIC = frozenset({  # types no track or via can cause, so they may well be more than that
    "courtyards_overlap", "footprint", "footprint_filters_mismatch", "footprint_symbol_mismatch",
    "footprint_type_mismatch", "lib_footprint_issues", "lib_footprint_mismatch", "malformed_courtyard",
    "missing_courtyard", "nonmirrored_text_on_back_layer", "mirrored_text_on_front_layer", "silk_edge_clearance",
    "silk_over_copper", "silk_overlap", "text_height", "text_thickness"})
IGNORED = frozenset({   # what a new KiCad 10 project ignores
    "footprint_filters_mismatch", "footprint_type_mismatch", "missing_courtyard", "track_not_centered_on_via",
    "tuning_profile_track_geometries"})
GAP_LIST = 10           # places too close that are printed; --json has all


def drc(pcb: Path, report: Path, *, creepage: bool = True) -> dict[str, Any]:
    """Return KiCad's DRC report (JSON) for a board file (kicad-cli), written fresh to report.

    Faults the project excludes are in it as well, with `excluded` set: KiCad counts them towards CAP. creepage: whether
    KiCad checks that too, which can take very long.
    """
    progress.say(f"KiCad's DRC on {pcb.name}", stage=True)
    report.unlink(missing_ok=True)   # never read a report left over from an earlier run (nor through a symlink)
    try:
        run = (kicad_cli.drc if creepage else kicad_cli.quick)(pcb, report, DRC_TIMEOUT, "--severity-all")
    except FileNotFoundError:
        raise BoardError("kicad-cli not found: it comes with KiCad 10. `route --no-drc` and `check` without --drc "
                         "do without it") from None
    if run.returncode != 0 or not report.exists():
        raise BoardError(f"kicad-cli DRC failed for {pcb}: {run.stderr.strip()[:300]}")
    try:
        data: dict[str, Any] = json.loads(report.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise BoardError(f"kicad-cli DRC report {report} is not JSON: {e}") from None
    return data


def violations(report: dict[str, Any]) -> collections.Counter[tuple[str, tuple[tuple[float, float], ...]]]:
    """Return each violation of a DRC report that the project doesn't exclude.

    Keyed by its type and the places (mm, to 0.01) of its items.
    """
    def place(v: dict[str, Any]) -> tuple[tuple[float, float], ...]:
        return tuple(sorted((round(i.get("pos", {}).get("x", 0.0), 2), round(i.get("pos", {}).get("y", 0.0), 2))
                            for i in v.get("items", [])))
    return collections.Counter((v["type"], place(v)) for v in report.get("violations", [])
                               if not v.get("excluded"))


def _full(report: dict[str, Any]) -> set[str]:
    """Return the types of violation KiCad may have stopped counting."""
    count = collections.Counter(v["type"] for v in report.get("violations", []))
    return {kind for kind, n in count.items() if n >= CAP}


def uncounted(report: dict[str, Any]) -> list[str]:
    """Return those of _full() where a new fault among the ones left out would matter."""
    return sorted(_full(report) - COSMETIC)


def ignored(report: dict[str, Any], *, creepage: bool = True) -> list[str]:
    """Return the types of violation the project tells KiCad to ignore, less those every new project does.

    creepage: as for drc(); False where the distance check measures all of it, so that KiCad was told to leave it out.
    """
    fine = IGNORED | COSMETIC | (set() if creepage else {"creepage"})
    return sorted({str(c.get("key")) for c in report.get("ignored_checks", [])} - fine)


@dataclass(frozen=True)
class Drc:
    """What KiCad's DRC says of a board that it didn't say of the board it was made from."""

    fresh: list[Any]      # the violations, as violations() has them
    lost: list[str]       # types KiCad may have stopped counting
    off: list[str]        # types the project tells it to ignore

    @classmethod
    def between(cls, before: dict[str, Any], after: dict[str, Any], *, creepage: bool = True) -> Drc:
        """Return the difference of two reports. creepage: as for drc().

        Of a cosmetic type that is more common than KiCad counts, another part may be listed each time: no news.
        """
        some = COSMETIC & (_full(before) | _full(after))
        new = violations(after) - violations(before)
        return cls([v for v in new.elements() if v[0] not in some], uncounted(after), ignored(after, creepage=creepage))

    @property
    def failed(self) -> bool:
        """Return True if something is wrong, or may be."""
        return bool(self.fresh or self.lost)

    def tell(self) -> None:
        """Print it, and warn of what the project ignores."""
        print("KiCad DRC, new against the input board: " + (", ".join(f"{k} {v}" for k, v in self._new().most_common())
                                                            or "none"))
        if self.lost:
            print(f"NOT ALL COUNTED: KiCad stops at some {CAP} of a kind, so new ones may be missing: "
                  f"{', '.join(self.lost)}")
        if self.off:
            notices.warn(f"the project tells KiCad's DRC to ignore {', '.join(self.off)}")

    def data(self) -> dict[str, object]:
        """Return it for the JSON report."""
        return {"new_violations": dict(self._new()), "not_all_counted": self.lost, "ignored": self.off}

    def _new(self) -> collections.Counter[str]:
        return collections.Counter(kind for kind, _places in self.fresh)


def unconnected(report: dict[str, Any], nets: set[str]) -> dict[str, list[dict[str, Any]]]:
    """Return KiCad's unconnected items per net, for the nets given; what the project excludes doesn't count."""
    out: dict[str, list[dict[str, Any]]] = {}
    shown = {n.replace("{slash}", "/"): n for n in sorted(nets)}   # as KiCad writes them in a report
    for u in report.get("unconnected_items", []):
        if u.get("excluded"):
            continue
        desc = u["items"][0]["description"] if u.get("items") else ""
        # a net may be named D[0], and so may a part: the longest name that fits, and of those the first in the text
        if hit := [n for n in shown if f"[{n}]" in desc]:
            out.setdefault(shown[min(hit, key=lambda n: (-len(n), desc.index(f"[{n}]")))], []).append(u)
    return out


def open_nets(report: dict[str, Any], pcb: Path, nets: set[str],
              loose: Mapping[str, int]) -> dict[str, list[dict[str, object]]]:
    """Return {net: places} for those of nets whose pads the copper of a board file doesn't join.

    report: KiCad's on that file. loose: the nets with pieces of track that lead to no pad. KiCad lists those as well,
    so for such a net, and for all where KiCad stopped listing, what is joined is asked of the board itself.
    """
    listed = unconnected(report, nets)
    out = {net: [place(u) for u in items] for net, items in listed.items()}
    if doubtful := nets if len(report.get("unconnected_items", [])) >= CAP_OPEN else set(listed) & set(loose):
        groups = pad_groups(load_board(pcb), doubtful)
        for net in sorted(doubtful):
            if len(groups.get(net, ())) > 1:
                out.setdefault(net, [_at_pad(group[0]) for group in groups[net][1:]])
            elif len(out.get(net, ())) <= loose.get(net, 0):
                out.pop(net, None)
    return out


def pad_groups(board: Any, nets: Collection[str]) -> dict[str, list[list[Any]]]:
    """Return per net its pads in groups that copper joins, as KiCad sees it with the zones as they are filled."""
    pads: dict[str, list[Any]] = {}
    for pad in board.GetPads():
        if pad.GetNetname() in nets and pad.IsOnCopperLayer():
            pads.setdefault(pad.GetNetname(), []).append(pad)
    board.BuildConnectivity()
    return {net: joined_groups(board.GetConnectivity(), found) for net, found in pads.items()}


def joined_groups(joined: Any, things: list[Any]) -> list[list[Any]]:
    """Return pads, tracks and vias of one net in groups that copper joins; joined: KiCad's connectivity, built."""
    out, left = [], things
    while left:
        near = {left[0].m_Uuid.AsString(), *(i.m_Uuid.AsString() for i in joined.GetConnectedItems(left[0]))}
        out.append([t for t in left if t.m_Uuid.AsString() in near])
        left = [t for t in left if t.m_Uuid.AsString() not in near]
    return out


def _at_pad(pad: Any) -> dict[str, object]:
    """Return where a pad is, as place() does."""
    import pcbnew
    return {"at": f"Pad {pad.GetNumber()} [{pad.GetNetname()}] of {pad.GetParentFootprint().GetReference()}",
            "x_mm": pcbnew.ToMM(pad.GetX()), "y_mm": pcbnew.ToMM(pad.GetY())}


def place(item: dict[str, Any]) -> dict[str, object]:
    """Return where an unconnected item is: one of its two ends, the one at a pad if there is one, in KiCad's words."""
    ends = item["items"]
    end = next((e for e in ends if " of " in e["description"]), ends[0])
    return {"at": end["description"], "x_mm": end["pos"]["x"], "y_mm": end["pos"]["y"]}


@dataclass
class Distances:
    """What the distance check says of a routed board: the places too close, and which of them were so before."""

    new: list[gap_check.Gap] = field(default_factory=list)      # made by the tracks or the pours
    before: list[gap_check.Gap] = field(default_factory=list)   # as close before: parts, or tracks already drawn
    skipped: str = ""     # why nothing was measured, though that is no fault
    failed: str = ""      # why it couldn't be measured
    how: gap_check.Method | None = None   # None: nothing was measured
    notes: list[str] = field(default_factory=list)   # see gap_check.notes()
    file: str = ""        # the filled copy they were measured on
    apart: dict[str, list[dict[str, object]]] = field(default_factory=dict)   # net -> where its pour doesn't reach
    pours: list[str] = field(default_factory=list)   # nets with a pour that has a place too close along the surface

    @property
    def ok(self) -> bool:
        """Return True if routing left no distance too short or unknown."""
        return not self.new and not self.failed

    def doubts(self) -> list[str]:
        """Return what the lines warn of that fails no run by itself (see notices.py)."""
        out = [*self.notes]
        if self.skipped:
            out.append(f"safety distances not measured: {self.skipped}")
        if self.before:
            out.append(f"{len(self.before)} place(s) were too close before routing")
        return out

    def lines(self) -> list[str]:
        """Return the result as text."""
        return [*(f"note: {note}" for note in self.notes), *self._result()]

    def _result(self) -> list[str]:
        if self.skipped or self.failed:
            return [f"warning: safety distances NOT MEASURED: {self.skipped}" if self.skipped else
                    f"safety distances: NOT CHECKED, {self.failed}"]
        on = f" ({self.file}, for `check` too)" if self.file else ""
        out = [f"safety distances, pours filled{on}: {len(self.new)} place(s) too close"
               + (f", and {len(self.before)} more that were so before routing" if self.before else "")]
        out += _listed(self.new)
        if self.before:
            out += ["NOT NEW, but too close: the parts, or tracks already drawn", *_listed(self.before)]
        if self.pours:
            out.append("  KiCad fills a pour to the clearance, not to the creepage: where one of "
                       f"{', '.join(self.pours)} is too close, draw it with `pour --replace`, or give its zone a "
                       "clearance as large as the creepage")
        return out + (["  " + self.how.text()] if self.how else [])

    def data(self) -> dict[str, object]:
        """Return the result for the JSON report."""
        return {"not_joined_by_pour": self.apart, "skipped": self.skipped or None, "failed": self.failed or None,
                "measuring": self.how.data() if self.how else None,
                "too_close": [gap_check.data(g) for g in self.new],
                "too_close_before": [gap_check.data(g) for g in self.before]}


def _listed(gaps: list[gap_check.Gap]) -> list[str]:
    """Return the first places as lines of text, and how many more there are."""
    more = len(gaps) - GAP_LIST
    return ["  " + gap_check.line(g) for g in gaps[:GAP_LIST]] + ([f"  and {more} more"] if more > 0 else [])


def distances(source: Path, routed: Path, book: kr.RuleBook, degree: int = surface.DEGREE,
              poured: Collection[str] = (), loose: Mapping[str, int] | None = None) -> Distances:
    """Fill the pours of a copy of the routed board and measure its safety distances (gap_check.py).

    poured: the nets left to pours; what the filled copper doesn't join of them is told, too. loose: see open_nets().

    KiCad's filling keeps the clearance to other nets, not the creepage distance, so a pour can come too close where
    every track is right. A place that is as close on the source board with its pours taken off is told apart: there
    the parts themselves, or what was drawn before, are too close.
    """
    start = load_board(source)
    told = gap_check.notes(book, start, gap_check.idle_rules(book, start))
    skipped = "" if gap_check.asks(book) else "the board has no creepage rule"
    if skipped and not poured:
        return Distances(notes=told, skipped=skipped)
    copy = fresh(routed.with_name(routed.stem + FILLED))
    shutil.copyfile(routed, copy)
    copy_rules(routed, copy)
    try:
        apart = open_nets(gap_check.settle(copy), copy, set(poured), loose or {})
        if skipped:
            return Distances(notes=told, skipped=skipped, apart=apart)
        return against(start, copy, book, degree, Distances(notes=told, file=copy.name, apart=apart))
    except BoardError as e:
        return Distances(failed=str(e), notes=told)


def against(start: Any, pcb: Path, book: kr.RuleBook, degree: int, known: Distances) -> Distances:
    """Return known with the safety distances of a filled board file, told apart from those of start.

    start: the board as it was, loaded; its pours don't count.
    """
    board = load_board(pcb)
    full = [z for z in board_copper.zones_of(board) if board_copper.filled(*z)]   # KiCad leaves some empty for good
    bad = [g for g in gap_check.check(board, book, full, degree) if not g.part]
    if bad:
        progress.say("the board as it was, without pours:", stage=True)
    old = gap_check.check(start, book, [], degree) if bad else []
    before = [any(gap_check.same_place(g, o) for o in old) for g in bad]
    new = [g for g, was in zip(bad, before, strict=True) if not was]
    pours = {z.GetNetname() for z, _layer in full} & {n for g in new if g.kind == gap_check.CREEPAGE
                                                      for n in (g.net, g.other)}
    return replace(known, new=new, before=[g for g, was in zip(bad, before, strict=True) if was],
                   how=gap_check.method_of(board, degree), pours=sorted(pours))
