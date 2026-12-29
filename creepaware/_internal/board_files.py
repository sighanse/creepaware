"""Write a routed board and the files beside it, and see that no input is ever overwritten."""
from __future__ import annotations

import math
import os
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from creepaware._internal import BESIDE, drawings
from creepaware._internal.board_copper import NO_NET
from creepaware._internal.board_model import Route
from creepaware._internal.errors import BoardError
from creepaware._internal.geometry import Pt, arc_middle
from creepaware._internal.kicad_rules import need_one_line
from creepaware._internal.router_rules import BoardRules

OUT_DIR = BESIDE / "out"   # what is in it may be replaced unasked
OFF_CENTRE = 0.001   # mm, how far the point on an arc track may lie from its middle: KiCad's own are rounded
FILLED = "-filled.kicad_pcb"   # ends the name of the copy whose pours are filled


def need_file(path: Path, what: str) -> Path:
    """Return path if it is a file; exit with a message naming what is missing otherwise."""
    if not path.is_file():
        raise SystemExit(f"{what} {path} missing")
    return path


def load_board(pcb: Path) -> Any:
    """Return a board file as a pcbnew board; raise BoardError when there is none or KiCad can't read it."""
    import pcbnew

    if not pcb.is_file():
        raise BoardError(f"no such board: {pcb}")
    try:
        text = pcb.read_bytes().strip()
        if text.startswith(b"(") and not text.endswith(b")"):   # KiCad 10 hangs on one that ends inside a layer list
            raise BoardError(f"KiCad can't read {pcb}: the file is cut off, its last closing bracket is missing")
        board = pcbnew.LoadBoard(str(pcb))
    except (OSError, RuntimeError) as e:   # what KiCad's own errors arrive as
        raise BoardError(f"KiCad can't read {pcb}: {e}") from None
    if board is None:   # KiCad 10 says no more than this of a file that is no board
        raise BoardError(f"KiCad can't read {pcb}: not a board, or a damaged one")
    try:
        need_one_line("net", (str(name) for name in board.GetNetsByName()))
        need_one_line("part", (f.GetReference() for f in board.GetFootprints()))
        need_one_line("pad", (p.GetNumber() for f in board.GetFootprints() for p in f.Pads()))
        need_one_line("zone", (z.GetZoneName() for z in drawings.zones(board)))
    except ValueError as e:
        raise BoardError(f"{pcb}: {e}") from None
    if odd := next((n for n in map(str, board.GetNetsByName()) if n.startswith(NO_NET)), None):
        raise BoardError(f"{pcb}: a net is called {odd!r}, as copper without a net is here: rename it")
    centre_arcs(board)
    return board


def centre_arcs(board: Any) -> None:
    """Move the point that gives an arc its bulge to the arc's middle, for tracks and drawings.

    KiCad puts it there itself, other programs may put it anywhere on the arc. KiCad's DRC takes that right, but its
    polygon of the arc, from which distances are measured, then lies elsewhere. Raise BoardError for a track with half a
    circle or more on one side of the point: KiCad's Gerber files hold another arc than its DRC looks at.
    """
    import pcbnew

    for arc in board.GetTracks():
        if isinstance(arc, pcbnew.PCB_ARC):
            if (middle := _off_centre(arc, arc.GetMid())) is None:
                x, y = pcbnew.ToMM(arc.GetStart())
                raise BoardError(f"the arc track from {x:.3f}, {y:.3f} (net {arc.GetNetname()}) is stored so that "
                                 "KiCad's Gerber files hold another arc than its DRC checks: draw it again")
            arc.SetMid(pcbnew.VECTOR2I_MM(*middle))
    for item in (*board.GetDrawings(), *(i for part in board.GetFootprints() for i in part.GraphicalItems())):
        if (isinstance(item, pcbnew.PCB_SHAPE) and item.GetShape() == pcbnew.SHAPE_T_ARC
                and (middle := _off_centre(item, item.GetArcMid()))):   # KiCad settles the odd ones as it loads them
            item.SetArcGeometry(item.GetStart(), pcbnew.VECTOR2I_MM(*middle), item.GetEnd())


def _off_centre(arc: Any, mid: Any) -> Pt | None:
    """Return where the point mid on an arc belongs (mm), itself when it is close enough; None: see arc_middle()."""
    start, at, end = ((p.x / 1e6, p.y / 1e6) for p in (arc.GetStart(), mid, arc.GetEnd()))
    middle = at if start == end else arc_middle(start, at, end)
    return at if middle and math.dist(at, middle) <= OFF_CENTRE else middle


def fresh(path: Path) -> Path:
    """Return path after removing a symlink there, so a write lands beside --out and never follows a planted link."""
    if path.is_symlink():
        path.unlink()
    return path


def written(out: Path) -> list[Path]:
    """Return every file a run with this --out may write: the routed board, its filled copy and the DRC reports."""
    boards = (out, out.with_name(out.stem + FILLED))
    return [*(b.with_suffix(ext) for b in boards for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru")),
            out.with_name(out.stem + "-input.drc.json"), out.with_suffix(".drc.json")]


def default_out(pcb: Path, what: str = "signals") -> Path:
    """Return where the routed copy of a board, or the one with what else was made, goes when --out doesn't say."""
    return OUT_DIR / f"{pcb.stem}-{what}.kicad_pcb"


def check_out(out: Path, inputs: Iterable[Path], overwrite: bool, files: Iterable[Path] | None = None) -> None:
    """Stop when writing to out would replace an input board, or files outside OUT_DIR nobody said may go.

    files: all that the run may write, those of written() when not given.
    """
    if out.suffix != ".kicad_pcb":
        raise SystemExit("--out must be a .kicad_pcb file")
    home = next(p for p in out.resolve().parents if p.exists())   # better now than after minutes of routing
    if not (home.is_dir() and os.access(home, os.W_OK)):
        raise SystemExit(f"--out {out}: can't write in {home}")
    keep = {p.with_suffix(ext).resolve() for p in inputs for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru")}
    files = written(out) if files is None else list(files)
    if lost := [p for p in files if p.resolve() in keep]:
        raise SystemExit(f"--out {out} would replace {lost[0].name} of --pcb or --reserve: input boards are never "
                         "overwritten")
    there = [p for p in files if p.exists() or p.is_symlink()]
    if there and not overwrite and not out.resolve().is_relative_to(OUT_DIR.resolve()):
        raise SystemExit(f"--out {out} would replace {', '.join(p.name for p in there)}: name another file, or say "
                         "--overwrite")


def write_routes(board: Any, routes: dict[str, Route], rules: BoardRules) -> tuple[int, int]:
    """Add the routes' tracks and vias to a pcbnew board; return (tracks, vias) added."""
    import pcbnew

    def vec(x: float, y: float) -> Any:
        return pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))

    n_t = n_v = 0
    for net, route in routes.items():
        nc = board.FindNet(net)
        for layer, cap in route.tracks:
            if (cap.x1, cap.y1) == (cap.x2, cap.y2):
                continue
            t = pcbnew.PCB_TRACK(board)
            t.SetStart(vec(cap.x1, cap.y1))
            t.SetEnd(vec(cap.x2, cap.y2))
            t.SetWidth(pcbnew.FromMM(2 * cap.r))
            t.SetLayer(pcbnew.F_Cu if layer == 0 else pcbnew.B_Cu)
            t.SetNet(nc)
            board.Add(t)
            n_t += 1
        dia, drill = rules.via(net)
        for v in route.vias:
            via = pcbnew.PCB_VIA(board)
            via.SetPosition(vec(v.x, v.y))
            via.SetWidth(pcbnew.FromMM(dia))
            via.SetDrill(pcbnew.FromMM(drill))
            via.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
            via.SetNet(nc)
            board.Add(via)
            n_v += 1
    return n_t, n_v


def save(board: Any, source: Path, out: Path) -> None:
    """Write board to out, with copies of the net classes and rules beside source; BoardError when KiCad can't.

    An older board of that name would then still be there, and be judged instead of this one.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    if not board.Save(str(fresh(out))):   # KiCad raises nothing
        raise BoardError(f"KiCad could not write {out}: is the disk full, or the folder read-only?")
    copy_rules(source, out)


def copy_rules(source: Path, out: Path) -> None:
    """Copy the net classes and rules beside the board source to beside out, where KiCad reads them; either may lack."""
    for ext in (".kicad_pro", ".kicad_dru"):
        if source.with_suffix(ext).exists():
            shutil.copyfile(source.with_suffix(ext), fresh(out.with_suffix(ext)))
        else:   # a copy left from an earlier run would give the output rules the input doesn't have
            fresh(out.with_suffix(ext)).unlink(missing_ok=True)
