"""Run one of the board tools: python creepaware COMMAND [options] (KiCad's Python; --help: more)."""
from __future__ import annotations

import importlib
import io
import os
import sys
import traceback
from pathlib import Path
from typing import ClassVar, TextIO

COMMANDS = {"rules": ("show_rules", "show which distances the board's rules require, and which rule does"),
            "check": ("check_board", "measure the distances on a finished board, however it was routed"),
            "route": ("route_signals", "route the signal nets so that they keep those distances"),
            "pour": ("pour_board", "draw a ground pour that keeps them too"),
            "demo": ("demo_board", "write a small invented board to try the tools on"),
            "report": ("fault_report", "run one of these and write what a fault report needs, without the board")}
ABOUT = "Keep creepage and clearance on two-layer KiCad boards, by the board's own rules."
HINTS = """
To start:
  python creepaware demo                         # a board to try the tools on
  python creepaware rules my-board.kicad_pcb     # first: are the rules read as you meant them?
  python creepaware check my-board.kicad_pcb --drc

`COMMAND --help` lists the options of a command, `--version` tells the version. MANUAL.md has the rest."""

STOPPED = 130   # the exit code of a program stopped with Ctrl-C
TRACE = "CREEPAWARE_TRACE"   # set by `report`: tell where in the code a stopped run stood as well


class Plain(io.TextIOBase):
    """A text stream with control characters shown, not sent: a net's name could steer the terminal.

    So are the marks that turn the writing direction, which could show a name other than it is.
    """

    HIDDEN: ClassVar = {**{c: f"\\x{c:02x}" for c in (*range(32), *range(127, 160)) if chr(c) not in "\n\t"},
                        **{c: f"\\u{c:04x}" for c in (0x061c, 0x200e, 0x200f, *range(0x2028, 0x202f),
                                                   *range(0x2066, 0x206a))}}

    def __init__(self, stream: TextIO) -> None:
        """Wrap stream."""
        self.stream = stream

    def write(self, text: str) -> int:
        """Write text with its control characters spelt out."""
        self.stream.write(text.translate(self.HIDDEN))
        return len(text)

    def flush(self) -> None:
        """Pass everything on."""
        self.stream.flush()

    def isatty(self) -> bool:
        """Return whether the wrapped stream is a terminal."""
        return self.stream.isatty()


def _stopped(why: str) -> None:
    """Leave the reason in the JSON report, where the run asked for one."""
    importlib.import_module("creepaware._internal.json_report").stopped(why)


def main(argv: list[str]) -> int:
    """Hand the options to the command named first; exit 2 when there is none of that name."""
    if argv[:1] == ["--version"]:
        print("creepaware", importlib.import_module("creepaware").__version__)
        return 0
    if not argv or argv[0] not in COMMANDS:
        asked = bool(argv) and argv[0] in {"-h", "--help"}
        if argv and not asked:
            print(f"creepaware: no command {argv[0]!r}", file=sys.stderr)
        print("usage: python creepaware COMMAND [options]", "", ABOUT, "",
              *(f"  {name:8}{what}" for name, (_mod, what) in COMMANDS.items()), HINTS,
              sep="\n", file=sys.stdout if asked else sys.stderr)
        return 0 if asked else 2
    try:
        command = importlib.import_module(f"creepaware._internal.{COMMANDS[argv[0]][0]}").main
        if said := importlib.import_module("creepaware._internal.areas").note():
            print(said, file=sys.stderr)
        with importlib.import_module("creepaware._internal.progress").shown():
            return int(command(argv[1:]))
    except SystemExit as e:   # a BoardError has left its report already
        if e.code:
            _stopped(e.code if isinstance(e.code, str) else "a wrong option: the text on stderr says which")
        raise
    except KeyboardInterrupt:
        _stopped("stopped with Ctrl-C")
        if os.environ.get(TRACE):
            traceback.print_exc()
        print("\nstopped: nothing here is a verdict on the board", file=sys.stderr)
        return STOPPED
    except OSError as e:   # a full disk, a folder that can't be written
        _stopped(str(e))
        if os.environ.get(TRACE):
            traceback.print_exc()
        print(f"{e}\nstopped: nothing here is a verdict on the board", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 (any fault of ours: Python would end with 1, which check uses for a verdict)
        if isinstance(e, ModuleNotFoundError) and e.name == "pcbnew":
            print(f"this Python ({sys.executable}) has no pcbnew, KiCad's own module. Run creepaware with the Python "
                  "that KiCad 10 uses: there, python -c 'import pcbnew' says nothing. KiCad 11 has no pcbnew and "
                  "can't be used yet", file=sys.stderr)
            return 2
        if isinstance(e, importlib.import_module("creepaware._internal.errors").BoardError):   # while loading
            _stopped(str(e))
            print(e, file=sys.stderr)
            return 2
        _stopped(f"a fault of creepaware itself: {type(e).__name__}: {e}")
        traceback.print_exc()
        print("\ncreepaware stopped by a fault of its own, so nothing here is a verdict on the board. `report` before "
              "the same command writes what a fault report needs", file=sys.stderr)
        return 2


if __name__ == "__main__":
    if not __package__:   # run as a folder: Python then looks for modules inside it, not beside it
        sys.path[0] = str(Path(__file__).resolve().parents[1])
    sys.stdout, sys.stderr = Plain(sys.stdout), Plain(sys.stderr)
    sys.exit(main(sys.argv[1:]))
