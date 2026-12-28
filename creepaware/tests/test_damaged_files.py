"""Damage a board's files at random and run the commands on them: a message or a verdict, never a crash or a false pass.

A few damages run with the other tests. For many more, from the folder that holds creepaware/ (about 1 s each):
  python -m creepaware.tests.test_damaged_files 0 500     # a line for each that stopped badly or passed; exit 1 if any
The board has places too close. Fewer of them, or none, need a reason: the damage took away a rule, a net or copper, and
KiCad reads the file the same way. That is for a person to judge, so main() only lists them.
"""
from __future__ import annotations

import concurrent.futures
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

pytest.importorskip("pcbnew")

from creepaware._internal import BESIDE, board_files
from creepaware.tests.test_turned_boards import with_parts

FILES = ("parts.kicad_pcb", "parts.kicad_pro", "parts.kicad_dru")
SEED = 6              # the board of random_boards.py: mains and low-voltage parts, too close for its stricter rules
LIMIT = 120           # s, for one command
NUMBERS = ("0", "-1", "1e9", "1e400", "nan", "inf", "99999999999999", "0.0000001", "", "x", "1,5", "0x10")
TEXTS = ("", " ", "é", "\u202e", "x" * 5000, "'", "*", "%s", "\\\\", "A\\nB", "GND", "Mains")
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?')
ENCODED = ("utf-16", "utf-8-sig", "latin-1")


def damage(rng: random.Random, text: str) -> tuple[bytes, str]:
    """Return a file's text damaged in one way, and what was done."""
    kind = rng.choice(("cut", "hole", "form", "twice", "token", "token", "token", "noise", "bracket", "encoding"))
    at, end = sorted(rng.randrange(len(text)) for _ in range(2))
    match kind:
        case "cut":
            return text[:at].encode(), f"cut off after {at} of {len(text)}"
        case "hole":
            end = min(end, at + rng.randrange(1, 200))
            return (text[:at] + text[end:]).encode(), f"without {text[at:end]!r}"
        case "form" | "twice":
            start, stop = form(text, at)
            more = text[start:stop] * 2 if kind == "twice" else ""
            return (text[:start] + more + text[stop:]).encode(), f"{kind}: {text[start:stop]!r}"
        case "token":
            m = rng.choice(list(TOKEN.finditer(text)))
            new = f'"{rng.choice(TEXTS)}"' if m[0][0] == '"' else rng.choice(NUMBERS)
            what = f"{near(text, m.start())!r}: {m[0]} is {new[:20]}"
            return (text[:m.start()] + new + text[m.end():]).encode(), what
        case "noise":
            raw = bytearray(text.encode())
            for _ in range(rng.randrange(1, 6)):
                raw[rng.randrange(len(raw))] = rng.randrange(256)
            return bytes(raw), "random bytes"
        case "bracket":
            m = rng.choice(list(re.finditer(r"[(){}\[\]]", text)))
            return (text[:m.start()] + text[m.end():]).encode(), f"no {m[0]} at {near(text, m.start())!r}"
        case _:
            code = rng.choice(ENCODED)
            return text.encode(code), code


def form(text: str, at: int) -> tuple[int, int]:
    """Return where the (...) or {...} that begins next after a place starts and ends."""
    start = min((k for k in (text.find("(", at), text.find("{", at)) if k >= 0), default=0)
    depth = 0
    for k in range(start, len(text)):
        depth += {"(": 1, "{": 1, ")": -1, "}": -1}.get(text[k], 0)
        if depth == 0:
            return start, k + 1
    return start, len(text)


def near(text: str, at: int) -> str:
    """Return the text just before a place."""
    return " ".join(text[max(0, at - 60):at].split())


def run(folder: Path, *command: str) -> tuple[int, str]:
    """Return the exit code (-99: took too long) and the text of a command on the board in folder."""
    try:
        done = subprocess.run([sys.executable, "-m", "creepaware", *command], cwd=BESIDE, check=False,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=LIMIT,
                              env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(folder)})
    except subprocess.TimeoutExpired:
        return -99, f"over {LIMIT} s"
    return done.returncode, done.stdout + done.stderr


def undamaged(folder: Path) -> Path:
    """Make the board with its rules; return its file."""
    case = with_parts(SEED, folder)
    case.pcb.with_suffix(".kicad_dru").write_text(case.dru, encoding="utf-8")
    return case.pcb


def close(text: str) -> int:
    """Return how many places a check's text calls too close."""
    return text.count("TOO CLOSE")


def findings(seed: int, source: Path, places: int) -> list[str]:
    """Damage a file of the board in folder source, which has so many places too close; return what needs a look."""
    rng = random.Random(seed)  # noqa: S311 (test boards)
    name = rng.choice(FILES)
    with tempfile.TemporaryDirectory(dir=source.parent) as temp:
        folder = Path(temp)
        for file in FILES:
            shutil.copyfile(source / file, folder / file)
        raw, what = damage(rng, (source / name).read_text(encoding="utf-8"))
        (folder / name).write_bytes(raw)
        pcb, out = str(folder / FILES[0]), []
        for command in (("check", pcb), ("route", "--pcb", pcb, "--out", str(folder / "r.kicad_pcb"), "--no-drc")):
            code, text = run(folder, *command)
            if code not in (0, 1, 2) or "Traceback" in text:
                out.append(f"{seed} {name} {what[:300]}: {command[0]} ended with {code}: {text.strip()[-300:]}")
            elif code != 2 and command[0] == "check" and close(text) < places:
                out.append(f"{seed} {name} {what[:300]}: FEWER, {close(text)} of {places}: {text.strip()[-150:]}")
            elif code == 2 and not text.strip():
                out.append(f"{seed} {name} {what[:300]}: {command[0]} stopped without a word")
    return out


@pytest.fixture(scope="module")
def board(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, int]:
    """Return the folder of the undamaged board, and how many of its places are too close."""
    source = tmp_path_factory.mktemp("damaged") / "source"
    source.mkdir()
    code, text = run(source, "check", str(undamaged(source)))
    assert code == 1
    assert close(text) > 0
    return source, close(text)


@pytest.mark.parametrize("seed", range(4))
def test_a_damaged_file_gives_a_message_or_a_verdict(board: tuple[Path, int], seed: int) -> None:
    """No crash, odd exit code or silent stop. Fewer places can be right (a rule taken away), so those are left out."""
    assert [line for line in findings(seed, *board) if ": FEWER, " not in line] == []


@pytest.mark.parametrize("name", FILES)
@pytest.mark.parametrize("part", [0.3, 0.9])
def test_a_file_cut_off_stops_the_check(board: tuple[Path, int], tmp_path: Path, name: str, part: float) -> None:
    """Half a file is never judged, whichever of the three it is, and the message names it."""
    for file in FILES:
        shutil.copyfile(board[0] / file, tmp_path / file)
    raw = (tmp_path / name).read_bytes()
    (tmp_path / name).write_bytes(raw[:int(len(raw) * part)])
    code, text = run(tmp_path, "check", str(tmp_path / FILES[0]))
    assert code == 2, text
    assert name in text
    assert "Traceback" not in text


def main(start: int, end: int) -> int:
    """Try the damages of seeds start to end - 1; return 1 if any needs a look."""
    source = board_files.OUT_DIR / "damaged" / "source"
    source.mkdir(parents=True, exist_ok=True)
    code, text = run(source, "check", str(undamaged(source)))
    assert code == 1
    some = 0
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        for lines in pool.map(lambda seed: findings(seed, source, close(text)), range(start, end)):
            some += bool(lines)
            for line in lines:
                print(line.replace("\n", " | "), flush=True)
    print(f"{some} of {end - start} to look at")
    return int(some > 0)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
