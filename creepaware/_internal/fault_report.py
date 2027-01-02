"""Run a command and write what a fault report needs: versions, options, rules and output, without the board.

  python creepaware report check my-board.kicad_pcb            # runs the check, writes creepaware-report.md
  python creepaware report --out r.md route my.kicad_pcb --cell 0.1    # its own options go before the command

Names are replaced by net1, class1, rule1 and so on, the same one each time: a board can be confidential. That covers
the names of nets, net classes, rules, zones, layers, files and folders, texts on the board, and names given as options.
Of the rules and settings only KiCad's and these tools' own words stay, without the remarks. What stays besides: usual
references and pads (U3.12), places, sizes, distances, names that are a number of up to four digits, and the names GND
and Default. Nothing is sent anywhere. Read the file before you pass it on: a name in a place of the output not thought
of here may still be in it. --names keeps every name.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import platform
import re
import signal
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path

from creepaware import __version__
from creepaware._internal import BESIDE, areas, board_settings, fitness, sigsearch
from creepaware._internal.kicad import board as kb
from creepaware._internal.plain_rules import PART, plain_rules, unquoted

FOLDER = Path(__file__).parents[1]   # what Python is given to run a command: creepaware/, links in it as they are
HEAD = "# creepaware fault report"
COMMANDS = ("route", "pour", "check", "rules", "demo")
PLAIN = {"", "GND", "Default", "out"}   # names that tell nothing of a board; "out" is also a word of the output
FIELDS = {"Reference", "Value", "Footprint", "Datasheet", "Description"}   # every part has these
FIRST, LAST = 100, 400           # lines of output kept from the start and the end of a long run
FENCE = "~~~~~~"
TEXT = r'"((?:[^"\\]|\\.)*)"'
IN_BOARD = {"net": re.compile(rf"\(net (?:\d+ )?{TEXT}\)"), "zone": re.compile(rf"\(name {TEXT}\)"),
            "part": re.compile(rf"\((?:property \"Reference\"|fp_text reference) {TEXT}"),
            "pad": re.compile(rf"\(pad {TEXT}"), "layer": re.compile(rf"\(\d+ \"[^\"]*\" \w+ {TEXT}\)"),
            "group": re.compile(rf"\(group {TEXT}"),
            "text": re.compile(rf"\((?:gr_text(?:_box)?|fp_text(?:_box)? (?!reference)\w+|property {TEXT}) {TEXT}")}
USUAL = {"part": PART, "text": PART, "pad": re.compile(r"[A-Z]{0,2}\d{0,4}")}   # what stays
COUNTED = {what: re.compile(rf"\({word}\s") for what, word in (
    ("parts", "footprint"), ("pads", "pad"), ("tracks", "segment"), ("curved tracks", "arc"), ("vias", "via"),
    ("zones and rule areas", "zone"))}
SIZES = ("clearance", "track_width", "via_diameter", "via_drill")
OPTION = re.compile(r"-{1,2}[A-Za-z][\w-]*")
NUMBER = re.compile(r"[-+]?[\d.]+")
SHORT = re.compile(r"[-+]?\d{0,4}(?:\.\d*)?|\W*")   # would be replaced in every distance as well, or says nothing
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class Names:
    """The names to hide, each with what stands in its place."""

    def __init__(self) -> None:
        """Start with none."""
        self.stand_in: dict[str, str] = {}
        self._count: dict[str, int] = {}
        self._look: re.Pattern[str] | None = None

    def add(self, kind: str, name: str, *also: str) -> str:
        """Hide name, and other ways to write it, behind one new word of this kind; a known name keeps its own.

        Return what stands in its place, the name itself when that tells nothing.
        """
        every = [form for n in (name, *also) for form in (
            n, repr(n)[1:-1], json.dumps(n)[1:-1], json.dumps(n, ensure_ascii=False)[1:-1],
            CONTROL.sub(lambda m: f"\\x{ord(m[0]):02x}", n), *(n.splitlines() if CONTROL.search(n) else ()))]
        forms = [n for n in dict.fromkeys(every) if n not in PLAIN and not SHORT.fullmatch(n)]
        if not forms:
            return name
        word = self.stand_in.get(forms[0])
        if word is None:
            self._count[kind] = self._count.get(kind, 0) + 1
            word = f"{kind}{self._count[kind]}"
        for form in forms:
            self.stand_in.setdefault(form, word)
        self._look = None
        return word

    def hide(self, text: str) -> str:
        """Return text with every known name replaced, the longest first, where it stands as a word of its own."""
        if not self.stand_in:
            return text
        if self._look is None:
            longest = sorted(self.stand_in, key=len, reverse=True)
            self._look = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, longest))})(?!\w)")
        return self._look.sub(lambda m: self.stand_in[m[0]], text)


def _read(path: Path) -> str:
    """Return a file's text, "" when there is none; what isn't UTF-8 is replaced, for a broken file may be the fault."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def classes_of(project: str) -> list[dict[str, object]]:
    """Return the net classes in the text of a .kicad_pro, none when it can't be read."""
    try:
        found = json.loads(project)["net_settings"]["classes"]
    except (ValueError, KeyError, TypeError):
        return []
    return [c for c in found if isinstance(c, dict)] if isinstance(found, list) else []


def given_classes(project: str) -> tuple[list[str], list[str]]:
    """Return the net classes a .kicad_pro gives to nets, and the nets and patterns it gives them to."""
    try:
        given = json.loads(project)["net_settings"]
        rows = [r for r in given.get("netclass_patterns") or [] if isinstance(r, dict)]
        some = dict(given.get("netclass_assignments") or {})
    except (ValueError, KeyError, TypeError, AttributeError):
        return [], []
    listed = [n for c in classes_of(project) if isinstance(some_nets := c.get("nets"), list) for n in some_nets]
    return ([str(r.get("netclass")) for r in rows]
            + [str(c) for cls in some.values() for c in (cls if isinstance(cls, list) else [cls])],
            [str(r.get("pattern")) for r in rows] + [str(n) for n in (*some, *listed)])


def learn_file(names: Names, kind: str, path: Path) -> None:
    """Add a file in all the ways a message may name it or one made beside it, and its folder."""
    whole = path.resolve()
    names.add(kind, str(path), str(whole), path.name, path.stem, str(path.with_suffix("")), str(whole.with_suffix("")))
    if path.parent != Path():
        names.add("folder", str(path.parent), str(whole.parent))


def learn_board(names: Names, board: Path) -> None:
    """Add the names in a board's three files, read as text: a board KiCad can't load may be the fault."""
    learn_file(names, "board", board)
    text, project = _read(board), _read(board.with_suffix(".kicad_pro"))
    for kind, look in IN_BOARD.items():
        found = itertools.chain.from_iterable(f if isinstance(f, tuple) else (f,) for f in look.findall(text))
        for name in dict.fromkeys(map(unquoted, found)):
            shown = name.replace("{slash}", "/")
            if name not in FIELDS and not (kind in USUAL and USUAL[kind].fullmatch(name)):
                names.add(kind, name, shown, *([shown.rsplit("/", 1)[-1]] if kind == "net" else []))
    classes, nets = given_classes(project)
    for name in (*(str(c.get("name", "")) for c in classes_of(project)), *classes):
        names.add("class", name)
    for name in nets:
        names.add("name", name, name.replace("{slash}", "/"))
    plain_rules(_read(board.with_suffix(".kicad_dru")), names.add)


def learn_words(names: Names, words: Iterable[str]) -> None:
    """Add what stands in options or settings: files by their ending or folder, else names; NET=MM gives NET."""
    for word in words:
        for part in word.split("=") if not Path(word).is_file() else [word]:
            path = Path(part)
            if OPTION.fullmatch(part) or NUMBER.fullmatch(part) or part in COMMANDS:
                continue
            if path.suffix or path.is_dir():
                learn_file(names, "file", path)
            else:
                names.add("name", part)


def settings(text: str) -> Iterator[tuple[str, str, object]]:
    """Yield (table, key, value) of a creepaware.toml, value None for an unknown key; ValueError when it is no TOML."""
    for table, body in tomllib.loads(text).items():
        for key, value in body.items() if isinstance(body, dict) else (("", None),):
            yield table, key, value if key in board_settings.KEYS.get(table, {}) else None


def setting_words(text: str) -> list[str]:
    """Return every string in a creepaware.toml, a name these tools don't know included; none when it can't be read."""
    try:
        found = list(settings(text))
    except ValueError:
        return []
    known = {*board_settings.KEYS, *(key for table in board_settings.KEYS.values() for key in table)}
    odd = [name for table, key, _value in found for name in (table, key) if name and name not in known]
    return [*odd, *(w for _table, _key, v in found for w in (v if isinstance(v, list) else [v]) if isinstance(w, str))]


def about_settings(text: str) -> list[str]:
    """Return a creepaware.toml's settings, a line each: only keys these tools know, and no remarks."""
    try:
        found = list(settings(text))
    except ValueError as e:
        return [f"not readable: {e}"]
    return [f"{table}.{key} = {json.dumps(value, ensure_ascii=False)}" if value is not None else
            "a table or key these tools don't know" for table, key, value in found] or ["none"]


def boards_in(words: Iterable[str], folder: Path) -> Iterator[Path]:
    """Yield the boards named in words, with paths from folder; what --out names is a result, no input."""
    before = ""
    for word in words:
        option, _, value = f"{before}={word}".rpartition("=")
        before = word
        path = folder / value
        if path.suffix == ".kicad_pcb" and path.is_file() and not option.endswith("--out"):
            yield path


def computer() -> list[str]:
    """Return the versions of all that takes part, one per line."""
    try:
        kicad = kb.build()
        said = fitness.caution(kb.version())
    except ImportError as e:
        kicad, said = f"not found by this Python ({e})", ""
    lib, what = sigsearch.load()
    return [f"creepaware {__version__}", f"KiCad {kicad}", f"Python {platform.python_version()}",
            f"system {platform.system()} {platform.release()} {platform.machine()}, {os.cpu_count()} processors",
            f"C loops {'in use' if lib else f'not in use: {what}'}", *([f"warning: {said}"] if said else []),
            *filter(None, [areas.note()])]


def about_board(board: Path, names: Names | None) -> list[str]:
    """Return a board's size in numbers, its net classes and its rules; names: those to hide, None: keep them."""
    text, project = _read(board), _read(board.with_suffix(".kicad_pro"))
    wrote = re.search(r'\(generator_version "([^"]*)"\)', text)
    nets = len(set(IN_BOARD["net"].findall(text)) - {""})
    out = [f"{board.name}: written by KiCad {wrote[1] if wrote else '?'}, {len(text) / 1e6:.1f} MB, {nets} nets, "
           + ", ".join(f"{len(look.findall(text))} {what}" for what, look in COUNTED.items())]
    out += [f"net class {c.get('name')}: " + ", ".join(f"{k} {c[k]}" for k in SIZES if k in c)
            for c in classes_of(project)] or ["no net classes read"]
    rules = _read(board.with_suffix(".kicad_dru"))
    return [*(map(names.hide, out) if names else out), "",
            *((plain_rules(rules, names.add) if names else rules.splitlines()) or ["no custom rules"])]


def run(argv: Sequence[str]) -> tuple[list[str], str]:
    """Run a command of these tools, showing its lines as they come; return them and how it ended."""
    env = os.environ | {"PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "PYTHONFAULTHANDLER": "1",
                        "CREEPAWARE_TRACE": "1"}
    start, lines, stopped = time.monotonic(), [], ""
    with subprocess.Popen([sys.executable, str(FOLDER), *argv], env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace") as p:
        try:
            for line in p.stdout or ():
                print(line, end="", flush=True)
                lines.append(line.rstrip("\n"))
        except KeyboardInterrupt:   # a run that hangs is a fault worth a report too
            stopped = ", stopped by hand"
            try:    # the terminal stops the command as well: its last lines say where it stood
                lines += (p.communicate(timeout=10)[0] or "").splitlines()
            except subprocess.TimeoutExpired:
                p.kill()
    code = p.returncode
    try:
        ended = f"exit code {code}" if code >= 0 else f"ended by {signal.Signals(-code).name}"
    except ValueError:
        ended = f"ended by signal {-code}"
    return lines, f"{ended} after {time.monotonic() - start:.0f} s{stopped}"


def shortened(lines: list[str]) -> list[str]:
    """Return a long output's start and end, with how much is left out between them."""
    left = len(lines) - FIRST - LAST
    return lines if left <= 0 else [*lines[:FIRST], f"... {left} lines left out ...", *lines[-LAST:]]


def report_file(text: str) -> Path:
    """Return text as the report's path (argparse type): a .md file, and no other file than a report is replaced."""
    path = Path(text)
    if path.suffix != ".md":
        raise argparse.ArgumentTypeError(f"must be a .md file, got {text}")
    if path.is_symlink():   # writing would go wherever it points
        raise argparse.ArgumentTypeError(f"{text} is a link, not a file")
    if path.exists() and not (path.is_file() and _read(path).startswith(HEAD)):
        raise argparse.ArgumentTypeError(f"{text} is there already and is no report")
    if not path.parent.is_dir():
        raise argparse.ArgumentTypeError(f"no such folder: {path.parent}")
    return path


def compose(sections: Iterable[tuple[str, list[str]]], replaced: bool) -> str:
    """Return the report as Markdown; replaced: whether the names in it are."""
    hidden = "Names are replaced, places and sizes are not" if replaced else "Names are kept"
    out = [HEAD, "", f"{hidden}. Read it before you pass it on. What did you expect, and what happened instead?", ""]
    for title, lines in sections:
        out += [f"## {title}", FENCE, re.sub(f"{FENCE}+", "~~~", "\n".join(lines)), FENCE, ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    """Run the command given and write its report; return 0 once that is written, however the command ended."""
    ap = argparse.ArgumentParser(
        prog="creepaware report", usage="%(prog)s [--out FILE.md] [--names] COMMAND [its options]",
        description="Run a command and write what a fault report needs: versions, options, rules and output, without "
        "the board and with its names replaced. Nothing is sent: read the file before you pass it on.")
    # as text, not a Path: argparse then looks at the default as well
    ap.add_argument("--out", type=report_file, default="creepaware-report.md", metavar="FILE.md",
                    help="where to write it (default: %(default)s in this folder); only an earlier report is replaced")
    ap.add_argument("--names", action="store_true", help="keep the names of nets, rules, files and so on")
    ap.add_argument("command", choices=COMMANDS, help="the command to run")
    ap.add_argument("options", nargs=argparse.REMAINDER, help="its options, as without report")
    args = ap.parse_args(argv)

    toml = _read(board_settings.FILE)
    given, preset = list(args.options), setting_words(toml)
    boards = list(dict.fromkeys(boards_in(given, Path())))
    usual = list(dict.fromkeys(boards_in(preset, board_settings.FILE.parent)))
    lines, ended = run([args.command, *given])

    names = Names()
    for path, word in ((FOLDER, "creepaware"), (BESIDE / "creepaware", "creepaware"), (BESIDE, "beside creepaware"),
                       (Path.cwd(), "folder"), (Path.home(), "home")):
        names.stand_in.setdefault(str(path), f"<{word}>")
    for board in (*boards, *usual):
        learn_board(names, board)
    learn_words(names, [*given, *preset])
    known = None if args.names else names
    about = [line for board in boards or usual for line in (*about_board(board, known), "")]
    hide: Callable[[str], str] = names.hide if known else str
    text = compose((("Versions", list(map(hide, computer()))),
                    ("Command", [hide(" ".join(["creepaware", args.command, *given])), ended]),
                    ("Settings (creepaware.toml)", list(map(hide, about_settings(toml)))),
                    ("Boards", about or ["none found among the options"]),
                    ("Output", hide("\n".join(shortened(lines))).splitlines())), not args.names)
    args.out.write_text(text, encoding="utf-8")
    print(f"\n{ended}; report written: {args.out}\nRead it before you pass it on"
          + ("." if args.names else ": names are replaced where they are known, places and sizes stay."))
    return 0
