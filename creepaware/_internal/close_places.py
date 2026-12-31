"""Find every place where two pieces of copper come too close, not only the nearest (for gap_check.py; needs pcbnew).

A place is where the two are nearer than anywhere round it. One mended place would otherwise only show the next one, run
after run. The two are cut to what lies within a distance of the other, and that distance grows step by step: a piece
that turns up away from all the earlier ones is a place of its own. Copper that runs alongside is one place, however
long. Two places whose copper only parts for less than a step (1/STEPS of what is asked) count as one, the nearer.

Near a slot or an edge the way is searched for (surface.py). Then a place is also each opening the way can go through,
and each end of a slot it can go round.

How near the nearest one is doesn't hang on any of this: it is measured first, on the uncut copper.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any, NamedTuple

from creepaware._internal import board_copper as bc
from creepaware._internal import surface

STEPS = 16   # between nothing and the distance asked
Pair = tuple[Any, Any]          # a piece of each of the two
Path = tuple[surface.Stop, ...]


class Found(NamedTuple):
    """A place: the gap and how much more it may be (mm), where it is (VECTOR2I), and the way between the two."""

    gap: float
    slack: float
    at: Any
    path: Path


def pairs(one: Any, two: Any, near: float) -> Iterator[Pair]:
    """Yield the pieces of two shapes that lie within near (mm) of each other, each with each."""
    for piece in bc.spots(bc.meet(two, one, near)):
        for other in bc.spots(bc.meet(piece, two, near)):
            yield piece, other


def _touch(a: Pair, b: Pair) -> bool:
    """Return True if two pairs have copper of both shapes in common."""
    return all(not bc.apart(x, y, 0) and bc.common(x, y).OutlineCount() for x, y in zip(a, b, strict=True))


def straight(one: Any, two: Any, at: Any, layer: int = 0) -> Path:
    """Return the straight way between two shapes at the place distance() gave: its ends. layer: 0 top, 1 bottom."""
    end = surface.foot(two, *surface.foot(one, *surface.foot(two, at.x, at.y)))
    return (*surface.foot(one, *end), layer), (*end, layer)


def apart(one: Any, two: Any, below: float, asked: float, layer: int = 0) -> Iterator[tuple[Found, Pair]]:
    """Yield each place where two shapes known to be closer than below (mm) are closer than asked, with its pieces.

    When they are not that close anywhere, the nearest place is all.
    """
    gap, at = bc.distance(one, two, below)
    if gap >= asked:
        yield Found(gap, bc.SLACK, at, straight(one, two, at, layer)), (one, two)
        return
    before: list[Pair] = []
    step, found = asked / STEPS, False
    one = bc.common(surface.around(two, asked), one)   # a whole pour is slow to grow
    for k in range(int(gap / step) + 1, STEPS + 1):
        now = list(pairs(one, two, min(k * step, asked - bc.ROUND)))
        for pair in now:
            if not any(_touch(pair, old) for old in before):
                far, where = bc.distance(*pair, below)
                yield Found(far, bc.SLACK, where, straight(*pair, where, layer)), pair
                found = True
        before = now
    if not found:   # less than ROUND short
        yield Found(gap, bc.SLACK, at, straight(one, two, at, layer)), (one, two)


def _of_way(way: surface.Way, place: Any) -> Found:
    """Return a way as a place; place: the copper it leads to, for one that has no point of its own."""
    import pcbnew
    middle = place.BBox().Centre()
    x, y = way.at or (middle.x, middle.y)
    return Found(way.mm, bc.ROUND, pcbnew.VECTOR2I(round(x), round(y)), way.path)


def _ways(ground: surface.Surface, one: Any, two: Any, below: float, asked: float, through: bool) -> Iterator[Found]:
    """Yield the places between two shapes near a wall, or on two sides of the board: as measured() does for one."""
    limit = below - bc.ROUND
    first = ground.way(bc.meet(two, one, below), two, limit, through)
    if first is None:
        return
    if first.mm >= asked:
        yield _of_way(first, two)
        return
    found = False
    for pair in pairs(one, two, below):
        best = ground.way(*pair, limit, through)
        if best is None:
            continue
        ways = [best, *ground.more_ways(*pair, min(asked, below) - bc.ROUND, best, through)]
        for way in ways:
            yield _of_way(way, pair[1])
        found = True
        if not through:   # those with nothing in between, but for the one that is among the ways
            plain = [way.path for way in ways if len(way.path) == 2]
            for place, pieces in apart(*pair, below, asked):
                if place.gap < asked and ground.free(place.path) and not any(_ends_in(p, pieces) for p in plain):
                    yield place
    if not found:
        yield _of_way(first, two)


def _ends_in(path: Path, pieces: Pair) -> bool:
    """Return True if a way leads from one of two pieces to the other."""
    import pcbnew
    return all(piece.Collide(pcbnew.VECTOR2I(round(x), round(y)), pcbnew.FromMM(bc.SLACK))
               for piece, (x, y, _side) in zip(pieces, path, strict=True))


def _named(found: Found, sides: tuple[int, int]) -> Found:
    """Return a place whose way has the real sides, not the one it starts on and the other."""
    return found._replace(path=tuple((x, y, sides[side]) for x, y, side in found.path))


def through_air(ground: surface.Surface, one: Any, two: Any, below: float, asked: float, start: int) -> Iterator[Found]:
    """Yield where shape one is closer than below (mm) through the air to shape two on the other side of the board.

    Every place closer than asked, by the pieces and by the opening, else the nearest. start: the side of one.
    """
    limit, sides = below - bc.ROUND, (start, 1 - start)
    first = ground.through_air(bc.meet(two, one, below), two, limit)
    if first is None:
        return
    ways = [first]
    if first.mm < asked:
        ways = [way for pair in pairs(one, two, below) for way in ground.through_each(*pair, limit)
                if way.mm < asked] or ways
    for way in ways:
        yield _named(_of_way(way, two), sides)


def measured(ground: surface.Surface, one: Any, places: Iterable[Any], below: float, asked: float,
             sides: tuple[int, int]) -> Iterator[Found]:
    """Yield where shape one is closer than below (mm) to each of places.

    That is every place closer than asked, else the nearest one.
    sides: that of one and that of the places, 0 top and 1 bottom; on two sides the way goes over a wall.
    """
    through = sides[0] != sides[1]
    for place in places:
        if not through and ground.open_round(place, below):
            yield from (found for found, _pieces in apart(one, place, below, asked, sides[0]))
        else:
            for found in _ways(ground, one, place, below, asked, through):
                yield _named(found, sides)
