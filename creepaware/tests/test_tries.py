"""Tests for tries.py: the preferred try wins, one after the other and side by side alike."""
from __future__ import annotations

import os
import signal
import time
from dataclasses import replace
from pathlib import Path

import pytest

from creepaware._internal import tries

SIDE_BY_SIDE = pytest.param(3, marks=pytest.mark.skipif(not tries.APART, reason="forks on Linux only"))


def job(left: dict[str, int], size: float = 0.0, slow: str = "") -> tries.Job[str, tuple[str, int], tuple[str, int]]:
    """Return a job whose tries leave as much undone as left says; its result is the item and the process it ran in."""
    def run(item: str) -> tuple[str, int]:
        if item == slow:
            time.sleep(60)
        if item not in left:
            raise ValueError(f"{item} is too fine")
        return item, os.getpid()
    return tries.Job(run, lambda made: left[made[0]], lambda made: made, lambda _item: size)


@pytest.mark.parametrize("jobs", [1, SIDE_BY_SIDE])
def test_the_first_with_nothing_undone_wins(jobs: int) -> None:
    """Else the one that leaves least, the earlier on a tie; nothing after the winner is told of."""
    told: list[tuple[str, int]] = []

    def pick(left: dict[str, int]) -> str:
        told.clear()
        got = tries.first_good("abcd", job(left), jobs, lambda item, out: told.append((item, out.undone)))
        assert got
        assert (got[1] == os.getpid()) == (jobs == 1)
        return got[0]
    assert pick({"a": 5, "b": 2, "c": 2, "d": 9}) == "b"
    assert told == [("a", 5), ("b", 2), ("c", 2), ("d", 9)]
    assert pick({"a": 5, "b": 0, "c": 0, "d": 0}) == "b"
    assert told == [("a", 5), ("b", 0)]


@pytest.mark.parametrize("jobs", [1, SIDE_BY_SIDE])
@pytest.mark.parametrize(("left", "cost", "best"), [
    ({"a": 2, "b": 2, "c": 2}, {"a": 5.0, "b": 3.0, "c": 4.0}, "b"),   # as much undone: the cheapest
    ({"a": 2, "b": 2, "c": 2}, {"a": 5.0, "b": 3.0, "c": 3.0}, "b"),   # as cheap too: the first
    ({"a": 2, "b": 1, "c": 2}, {"a": 1.0, "b": 9.0, "c": 0.0}, "b")])  # never at the price of something undone
def test_the_cost_decides_a_tie_only(jobs: int, left: dict[str, int], cost: dict[str, float], best: str) -> None:
    """What a try leaves undone counts first, whatever it costs."""
    got = tries.first_good("abc", replace(job(left), cost=lambda made: cost[made[0]]), jobs, lambda _item, _out: None)
    assert got
    assert got[0] == best


@pytest.mark.parametrize("jobs", [1, SIDE_BY_SIDE])
def test_a_refused_item_ends_the_tries(jobs: int) -> None:
    """What went before it counts; with nothing before it there is no result."""
    said: list[str] = []
    got = tries.first_good("abc", job({"a": 3, "c": 0}), jobs, lambda _item, out: said.append(out.refused))
    assert got
    assert got[0] == "a"
    assert said == ["", "b is too fine"]
    assert tries.first_good("b", job({}), jobs, lambda _item, _out: None) is None


@pytest.mark.skipif(not tries.APART, reason="forks on Linux only")
def test_tries_no_longer_needed_are_stopped() -> None:
    """A winner is not kept waiting by a slower try behind it."""
    t0 = time.monotonic()
    got = tries.first_good("ab", job({"a": 0, "b": 0}, slow="b"), 2, lambda _item, _out: None)
    assert got
    assert got[0] == "a"
    assert time.monotonic() - t0 < 30


@pytest.mark.skipif(not tries.APART, reason="forks on Linux only")
def test_a_try_whose_process_dies_is_run_here() -> None:
    """The system kills a process when memory runs out: its try still counts."""
    here = os.getpid()

    def run(item: str) -> str:
        if os.getpid() != here:
            os.kill(os.getpid(), signal.SIGKILL)
        return item
    work = tries.Job[str, str, str](run, lambda _made: 0, lambda made: made + " here", lambda _item: 0.0)
    assert tries.first_good("ab", work, 2, lambda _item, _out: None) == "a here"


@pytest.mark.skipif(not tries.APART, reason="forks on Linux only")
@pytest.mark.parametrize("how", ["sleep", "stop"])
def test_a_try_whose_process_hangs_is_run_here(how: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """It uses no processor time: given up, ended (by force if need be) and tried again."""
    monkeypatch.setattr(tries, "LOOK", 0.1)
    monkeypatch.setattr(tries, "IDLE", 5)
    monkeypatch.setattr(tries, "END", 0.5)
    here = os.getpid()

    def run(item: str) -> str:
        if os.getpid() != here:
            if how == "stop":
                os.kill(os.getpid(), signal.SIGSTOP)
            time.sleep(60)
        return item
    work = tries.Job[str, str, str](run, lambda _made: 0, lambda made: made + " here", lambda _item: 0.0)
    t0 = time.monotonic()
    assert tries.first_good("a", work, 2, lambda _item, _out: None) == "a here"
    assert time.monotonic() - t0 < 30


@pytest.mark.skipif(not tries.APART, reason="forks on Linux only")
def test_a_slow_try_is_never_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """It works for many times as long as a hanging one is given, and is still waited for."""
    monkeypatch.setattr(tries, "LOOK", 0.1)
    monkeypatch.setattr(tries, "IDLE", 5)

    def run(_item: str) -> int:
        end = time.process_time() + 3
        while time.process_time() < end:
            pass
        return os.getpid()
    work = tries.Job[str, int, int](run, lambda _made: 0, lambda made: made, lambda _item: 0.0)
    got = tries.first_good("a", work, 2, lambda _item, _out: None)
    assert got
    assert got != os.getpid()


@pytest.mark.skipif(not tries.APART, reason="forks on Linux only")
def test_an_error_in_a_try_is_raised_here() -> None:
    """A fault that is no refusal must not pass for one."""
    def run(item: str) -> str:
        raise KeyError(item)
    work = tries.Job[str, str, str](run, lambda _made: 0, lambda made: made, lambda _item: 0.0)
    with pytest.raises(KeyError):
        tries.first_good("ab", work, 2, lambda _item, _out: None)


@pytest.mark.skipif(not tries.APART, reason="forks on Linux only")
def test_tries_that_need_much_memory_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two tries of 60 don't fit in 70 percent of 100: the second starts when the first is done and let go."""
    monkeypatch.setattr(tries, "free_memory", lambda: 100.0)
    log: list[str] = []

    class Apart(tries._Apart[str, tuple[str, int], tuple[str, int]]):
        def __init__(self, what: tries.Job[str, tuple[str, int], tuple[str, int]], item: str) -> None:
            log.append("start " + item)
            super().__init__(what, item)
    monkeypatch.setattr(tries, "_Apart", Apart)
    for size, order in ((60.0, ["start a", "a", "start b", "b"]), (30.0, ["start a", "start b", "a", "b"])):
        log.clear()
        tries.first_good("ab", job({"a": 1, "b": 0}, size), 2, lambda item, _out: log.append(item))
        assert log == order


def test_free_memory(tmp_path: Path) -> None:
    """Linux tells it in kB; 0 elsewhere, which leaves one try at a time."""
    info = tmp_path / "meminfo"
    info.write_text("MemTotal: 9 kB\nMemAvailable:    2048 kB\n", encoding="ascii")
    assert tries.free_memory(info) == 2 * 1024 ** 2
    assert tries.free_memory(tmp_path / "none") == 0.0


@pytest.mark.skipif(not tries.APART, reason="forks on Linux only")
def test_tries_end_with_a_parent_that_is_killed(tmp_path: Path) -> None:
    """Killed, the parent can't stop them itself; left alone they would go on for minutes."""
    note = tmp_path / "pid"

    def run(item: str) -> str:
        if item == "b":
            note.write_text(str(os.getpid()), encoding="ascii")
        time.sleep(60)
        return item
    parent = os.fork()
    if not parent:
        tries.first_good("ab", tries.Job[str, str, str](run, lambda _made: 0, str, lambda _item: 0.0), 2,
                         lambda _item, _out: None)
        os._exit(0)
    worker = 0
    for _ in range(100):
        time.sleep(0.1)
        if note.exists() and note.read_text(encoding="ascii"):
            worker = int(note.read_text(encoding="ascii"))
            break
    os.kill(parent, signal.SIGKILL)
    os.waitpid(parent, 0)
    assert worker
    for _ in range(100):
        time.sleep(0.1)
        state = Path(f"/proc/{worker}/stat")
        if not state.exists() or state.read_text(encoding="ascii").rpartition(")")[2].split()[0] == "Z":
            return
    os.kill(worker, signal.SIGKILL)
    pytest.fail("the worker outlived its parent")
