"""Try one job several ways, the preferred way first, and keep the first that leaves nothing undone.

Each try is a run (the slow part, which tells how much it leaves undone) and a finish (what is wanted of the winner).
With more than one job the tries run ahead in processes of their own, but are judged in the order given, so the answer
is the same as one after the other. A try's result stays in its process, which can be big: only the count comes back,
and from the winner what finish returns. Processes are forked (Linux): run and finish may be any function, closures
too. Elsewhere, and with one job, everything runs here.

A process that hangs is given up and its try run here. Hanging is told by its processor time standing still, never by
how long it takes: a slow try goes on using the processor and is left alone, however slow it is.
"""
from __future__ import annotations

import collections
import ctypes
import multiprocessing
import os
import signal
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from mmap import mmap
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, Generic, TypeAlias, TypeVar

from creepaware._internal import progress

APART = sys.platform == "linux"   # macOS can fork as well, but its system libraries don't bear it
MEMORY = 0.7          # share of the memory free at the start that tries running ahead may fill
LOOK = 5.0            # s, how often a waited-for process is looked at
IDLE = 120            # looks in a row without any processor time used: it hangs (10 minutes)
END = 5.0             # s, how long a process gets to end when asked
PR_SET_PDEATHSIG = 1  # Linux prctl(): the signal a process gets when its parent ends

Item = TypeVar("Item")
Made = TypeVar("Made")
Result = TypeVar("Result")


@dataclass
class Job(Generic[Item, Made, Result]):
    """What to do with an item. run raises ValueError when the item can't be tried, nor any after it."""

    run: Callable[[Item], Made]
    undone: Callable[[Made], int]           # how much a run left undone, 0: nothing
    finish: Callable[[Made], Result]
    size: Callable[[Item], float]           # about how many bytes a run takes
    cost: Callable[[Made], float] = lambda _made: 0.0   # decides between runs that left as much undone: less is better


@dataclass
class Outcome:
    """How a try went: how much it left undone, how long it took (s), or why it couldn't be tried."""

    undone: int = 0
    seconds: float = 0.0
    refused: str = ""
    cost: float = 0.0


class _Here(Generic[Item, Made, Result]):
    """A try in this process, run when its outcome is asked for."""

    def __init__(self, job: Job[Item, Made, Result], item: Item) -> None:
        self.job, self.item = job, item
        self.made: Made | None = None

    def outcome(self) -> Outcome:
        """Run the try; return how it went."""
        t0 = time.monotonic()
        try:
            self.made = self.job.run(self.item)
        except ValueError as e:
            return Outcome(refused=str(e))
        return Outcome(self.job.undone(self.made), time.monotonic() - t0, cost=self.job.cost(self.made))

    def result(self) -> Result:
        """Return what is wanted of the try."""
        if self.made is None:
            raise RuntimeError("this try has not run")
        return self.job.finish(self.made)

    def stop(self) -> None:
        """Let go of what the run made."""
        self.made = None


def _work(pipe: Connection, here: _Here[Any, Any, Any], parent: int, note: mmap) -> None:
    """Run a try in a forked process, send its outcome, and its result when asked for it; note: for progress.say()."""
    progress.leave_in(note)
    signal.signal(signal.SIGINT, signal.SIG_IGN)   # Ctrl-C reaches the parent too, which stops this one
    ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)   # a parent that is killed can't
    if os.getppid() != parent:   # gone already
        return
    pipe.send(here.outcome())
    pipe.recv()
    pipe.send(here.result())


def processor_time(pid: int) -> int:
    """Return the processor time a process has used (clock ticks), -1 when it has ended or can't be asked."""
    try:   # the name, in brackets, may hold spaces; user and system time are the 14th and 15th field
        after_name = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
        return int(after_name[11]) + int(after_name[12])
    except (OSError, ValueError, IndexError):
        return -1


class _Apart(Generic[Item, Made, Result]):
    """A try in a process of its own, begun at once. Should it die or hang, the try is run here instead."""

    def __init__(self, job: Job[Item, Made, Result], item: Item) -> None:
        self.here = _Here(job, item)
        self.lost = False
        fork = multiprocessing.get_context("fork")
        self.pipe, far = fork.Pipe()
        self.note = progress.new_note()
        self.process = fork.Process(target=_work, args=(far, self.here, os.getpid(), self.note), daemon=True)
        self.process.start()
        far.close()   # else the end of the process would not be noticed

    def outcome(self) -> Outcome:
        """Wait for the try; return how it went."""
        try:
            got: Outcome = self._hear()
        except (EOFError, OSError):   # killed for want of memory, an error it has printed, or hanging
            return self._again()
        return got

    def _hear(self) -> Any:
        """Wait for what the process sends; TimeoutError (an OSError) when it hangs.

        Looks are counted, not the clock: while this program is stopped or the computer sleeps, none are made.
        """
        used, idle = -1, 0
        while not self.pipe.poll(LOOK):
            progress.say(progress.read(self.note))
            now = processor_time(self.process.pid or 0)
            idle = idle + 1 if now == used and now >= 0 else 0
            used = now
            if idle >= IDLE:
                raise TimeoutError
        return self.pipe.recv()

    def _again(self) -> Outcome:
        """Run the lost try in this process."""
        self.lost = True
        self._end()   # its memory is needed here
        return self.here.outcome()

    def result(self) -> Result:
        """Return what is wanted of the try."""
        if not self.lost:
            try:
                self.pipe.send(None)
                got: Result = self._hear()
            except (EOFError, OSError):
                self._again()
            else:
                return got
        return self.here.result()

    def stop(self) -> None:
        """End the process, whatever it is doing."""
        self._end()
        self.pipe.close()
        self.here.stop()

    def _end(self) -> None:
        """End the process, by force when it doesn't end by itself."""
        self.process.terminate()
        self.process.join(END)
        if self.process.is_alive():
            self.process.kill()
            self.process.join()


def free_memory(meminfo: Path = Path("/proc/meminfo")) -> float:
    """Return the memory (bytes) that can be had without swapping, 0 where the system doesn't tell."""
    try:
        for line in meminfo.read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return float(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0.0


def cpus() -> int:
    """Return how many processors this process may use."""
    return len(os.sched_getaffinity(0)) if sys.platform == "linux" else os.cpu_count() or 1


_Try: TypeAlias = _Here[Item, Made, Result] | _Apart[Item, Made, Result]


def first_good(items: Sequence[Item], job: Job[Item, Made, Result], jobs: int,
               tell: Callable[[Item, Outcome], None]) -> Result | None:
    """Return the result of the first item that leaves nothing undone, else of the one that leaves least.

    On a tie the lower cost counts, then the earlier item; None: no item could be tried. tell hears how each try went,
    in order. At most jobs run at once, fewer when their sizes together would pass MEMORY of what is free.
    """
    waiting = collections.deque(items)
    running: collections.deque[tuple[Item, _Try[Item, Made, Result]]] = collections.deque()
    best: tuple[tuple[int, float], Item, _Try[Item, Made, Result]] | None = None
    apart = APART and jobs > 1
    room = MEMORY * free_memory() if apart else 0.0

    def start() -> None:
        """Begin as many of the waiting tries as may run at once, one at least."""
        while waiting and len(running) < (jobs if apart else 1):
            held = sum(job.size(item) for item, _try in running) + (job.size(best[1]) if best else 0.0)
            if running and held + job.size(waiting[0]) > room:
                return
            item = waiting.popleft()
            running.append((item, _Apart(job, item) if apart else _Here(job, item)))

    try:
        while waiting or running:
            start()
            item, now = running[0]
            got = now.outcome()
            tell(item, got)
            if got.refused:
                break
            running.popleft()
            if best is None or (got.undone, got.cost) < best[0]:
                if best:
                    best[2].stop()
                best = (got.undone, got.cost), item, now
            else:
                now.stop()
            if not got.undone:
                break
        while running:   # their memory is needed for the result
            running.pop()[1].stop()
        return best[2].result() if best else None
    finally:
        for _item, left in running:
            left.stop()
        if best:
            best[2].stop()
