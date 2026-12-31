"""Tests for api.py: what it promises is there, and it refuses what the commands refuse."""
from __future__ import annotations

import dataclasses
import inspect
import re
from pathlib import Path

import pytest

from creepaware import api
from creepaware._internal import demo_board, gap_check

FIELDS = {   # the first ones in order: a caller may give them by place
    "Gap": "net other layer need gap x y part rule",
    "Obstacle": "net layers shape kind ref pad clearance opening",
    "Checked": "gaps kicad", "Fault": "kind error text x y", "Verdict": "faults cosmetic excluded lost off",
    "Pad": "net layers shape x y ref tht name inside",
    "Board": "area obstacles pads",
    "OpenBoard": "board rules router plane_nets",
    "Circle": "x y r", "Capsule": "x1 y1 x2 y2 r", "Polygon": "pts",
}
SIGNATURES = {   # parameters without their types; a new one may only come last, and with a default
    api.open_board: "pcb reserve=None settings=Settings() plane_nets=('GND',) degree=2",
    api.distances: "pcb degree=2",
    api.check_board: "pcb degree=2",
    api.drc: "pcb report creepage=True",
    api.zone_filled: "zone layer",
    api.arc_points: "a m b step",
    api.compiled: "source",
    api.OpenBoard.nets: "self poured=() planes=False",
    api.OpenBoard.check: "self routes",
    api.Router.negotiate: "self nets rounds=None",
    api.Router.run: "self nets",
    api.Router.pad_cells: "self pad net",
    api.Router.plane_cells: "self net",
    api.Router.plane_islands: "self net",
    api.Grid.centre: "self idx",
    api.Grid.nearest: "self x y",
    api.Grid.cells_within: "self shape reach",
    api.BoardRules.width: "self net",
    api.BoardRules.via: "self net",
    api.BoardRules.least_width: "self net",
}


def signature(of: object) -> str:
    """Return a function's parameters with their plain defaults."""
    assert callable(of)
    return " ".join(p.name + ("" if p.default is p.empty else "=Settings()" if p.default == api.Settings()
                              else f"={p.default!r}")
                    for p in inspect.signature(of).parameters.values())


def test_the_names_and_parameters_are_the_promised_ones() -> None:
    """A change here breaks other programs: raise the version's middle number and say so in CHANGELOG.md."""
    assert {n for n in api.__all__ if not hasattr(api, n)} == set()
    assert api.__all__ == sorted(api.__all__, key=lambda n: (not n.isupper(), n[0].islower(), n))
    for name, fields in FIELDS.items():
        found = [f.name for f in dataclasses.fields(getattr(api, name))]
        assert found[:len(fields.split())] == fields.split(), name
    assert {f.__qualname__: signature(f) for f in SIGNATURES} == {f.__qualname__: s for f, s in SIGNATURES.items()}


def test_only_the_public_modules_are_at_the_top() -> None:
    """Whoever opens the folder sees where to start; the rest is in _internal/."""
    assert {p.name for p in Path(api.__file__).parent.glob("*.py")} == {"__init__.py", "__main__.py", "api.py"}


def test_every_member_the_docstring_names_is_there() -> None:
    """The list a reader goes by is no longer or other than the classes."""
    grid = api.Grid((0.0, 0.0, 2.0, 1.0), 0.5)
    board = api.Board((0.0, 0.0, 2.0, 1.0), [], [])
    there = {"Router": set(dir(api.Router)) | {"grid", "routes", "pads_of"}, "Grid": set(dir(grid)),
             "Verdict": set(dir(api.Verdict)) | {f.name for f in dataclasses.fields(api.Verdict)},
             "BoardRules": set(dir(api.BoardRules)), "Board": set(dir(board))}
    for name, members in there.items():
        line = re.search(rf"^    {name} +(\w.*)$", api.__doc__ or "", re.MULTILINE)
        assert line, name
        assert set(re.findall(r"\w+", line[1])) <= members, name


@pytest.fixture
def demo(tmp_path: Path) -> Path:
    """Return the demo board, not filled."""
    pytest.importorskip("pcbnew")
    pcb = tmp_path / "demo.kicad_pcb"
    demo_board.make(pcb, demo_board.POUR_X)
    return pcb


def test_a_board_is_routed_and_checked_and_stays_as_it_was(demo: Path) -> None:
    """The example of the docstring, on the demo board."""
    before = {p.name: p.read_bytes() for p in demo.parent.iterdir()}
    opened = api.open_board(demo)
    nets = opened.nets(poured=demo_board.MAINS)
    assert nets == ["+12V", "BASE", "COIL", "DRIVE", "LED_A"]
    assert opened.nets(poured=demo_board.MAINS, planes=True) == [*nets, "GND"]
    routes = opened.router.negotiate(nets)
    assert {net for net, r in routes.items() if r.open} == set()
    assert opened.check(routes.values()) == []
    assert len(opened.router.pads_of["LED_A"]) == 2
    assert opened.router.routes == routes
    assert opened.router.grid.cell == api.Settings().cell
    with pytest.raises(TypeError, match="not one name"):
        opened.nets(poured="GND")
    assert len(opened.board.GetTracks()) == 0
    assert {p.name: p.read_bytes() for p in demo.parent.iterdir()} == before


def test_a_ground_of_another_name(demo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Told its name, the ground is a plane as GND is; not told, it is a signal like any other."""
    pcbnew = pytest.importorskip("pcbnew")
    board = pcbnew.LoadBoard(str(demo))
    board.FindNet("GND").SetNetname("/main/0V")
    board.Save(str(demo))
    opened = api.open_board(demo, plane_nets=["*/0V"])
    assert opened.plane_nets == ("/main/0V",)
    assert opened.rules.width("/main/0V") == 0.5
    assert "/main/0V" not in opened.nets()
    assert opened.nets(planes=True)[-1] == "/main/0V"
    assert "matches no net" not in capsys.readouterr().err
    assert "/main/0V" in api.open_board(demo, plane_nets=["0V"]).nets()
    assert "plane net '0V' matches no net" in capsys.readouterr().err
    with pytest.raises(TypeError, match="not one name"):
        api.open_board(demo, plane_nets="0V")


def test_a_route_too_close_is_told(demo: Path) -> None:
    """The check is given a track through the mains side."""
    opened = api.open_board(demo)
    x0, y0, _x1, _y1 = opened.model.area
    bad = api.Route("LED_A", tracks=[(0, api.Capsule(x0 + 8, y0 + 5, x0 + 8, y0 + 15, 0.15))])
    assert any("LINE" in text for text in opened.check([bad]))


def test_reserved_zones_are_kept_clear(demo: Path) -> None:
    """Each zone of the other board is an obstacle more."""
    without, kept = api.open_board(demo).model.obstacles, api.open_board(demo, reserve=demo).model.obstacles
    assert {ob.kind for ob in kept[len(without):]} == {"zone"}


def test_distances_on_a_good_and_a_bad_board(demo: Path) -> None:
    """No answer is no pass: an unfilled board raises."""
    with pytest.raises(api.BoardError, match="not filled"):
        api.distances(demo)
    gap_check.fill(demo)
    assert [g for g in api.distances(demo) if not g.part] == []
    demo_board.make(demo, demo_board.CLOSE_X)
    gap_check.fill(demo)
    assert [g for g in api.distances(demo) if not g.part]


def test_what_the_commands_refuse_is_refused(demo: Path) -> None:
    """Inner layers, no rules, rules that can't be read, no board: a BoardError each, never a SystemExit."""
    pcbnew = pytest.importorskip("pcbnew")
    for use in (api.open_board, api.distances):
        with pytest.raises(api.BoardError, match="no such board"):
            use(demo.with_name("none.kicad_pcb"))
    with pytest.raises(api.BoardError, match="no such board"):
        api.open_board(demo, reserve=demo.with_name("none.kicad_pcb"))
    for use in (api.open_board, api.distances):
        with pytest.raises(ValueError, match="pollution degree"):
            use(demo, degree=4)
    with pytest.raises(ValueError, match="cell"):
        api.open_board(demo, settings=api.Settings(cell=0.0))
    rules = demo.with_suffix(".kicad_dru")
    text = rules.read_text(encoding="utf-8")
    rules.write_text("(rule", encoding="utf-8")
    with pytest.raises(api.BoardError, match=r"demo\.kicad_dru"):
        api.open_board(demo)
    rules.write_text(text, encoding="utf-8")
    board = pcbnew.LoadBoard(str(demo))
    for line in list(board.GetDrawings()):
        if line.GetLayer() == pcbnew.Edge_Cuts:
            board.Delete(line)
    bare = demo.with_name("bare.kicad_pcb")
    board.Save(str(bare))
    for ext in (".kicad_pro", ".kicad_dru"):
        bare.with_suffix(ext).write_bytes(demo.with_suffix(ext).read_bytes())
    with pytest.raises(api.BoardError, match="outline is not closed"):
        api.open_board(bare)
    board = pcbnew.LoadBoard(str(demo))
    board.SetCopperLayerCount(4)
    board.Save(str(demo))
    for use in (api.open_board, api.distances):
        with pytest.raises(api.BoardError, match="4 copper layers"):
            use(demo)
