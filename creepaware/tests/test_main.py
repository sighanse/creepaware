"""Tests for the creepaware command: it starts from any folder and names its commands."""
from __future__ import annotations

import io
import re
import subprocess
import sys
from pathlib import Path

import pytest

from creepaware import __main__ as command
from creepaware import __version__

FOLDER = Path(__file__).resolve().parents[1]


def test_an_unknown_command_lists_the_known_ones(capsys: pytest.CaptureFixture[str]) -> None:
    """No command or a wrong one is exit 2 with the list on stderr; asking for help is no error."""
    assert command.main([]) == command.main(["rout"]) == 2
    said = capsys.readouterr().err
    assert all(name in said for name in command.COMMANDS)
    assert command.main(["--help"]) == 0


def test_the_version_is_told_run_as_a_folder(tmp_path: Path) -> None:
    """A fault report starts with it."""
    done = subprocess.run([sys.executable, str(FOLDER), "--version"], cwd=tmp_path, capture_output=True,
                          encoding="utf-8", timeout=60, check=True)
    assert done.stdout == f"creepaware {__version__}\n"


@pytest.mark.parametrize("name", command.COMMANDS)
def test_each_command_runs_from_another_folder(name: str, tmp_path: Path) -> None:
    """Run as a folder, the package finds its own modules wherever it is started."""
    done = subprocess.run([sys.executable, str(FOLDER), name, "--help"], cwd=tmp_path, capture_output=True,
                          encoding="utf-8", timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith(f"usage: creepaware {name} ")


def test_the_documents_name_only_options_that_exist() -> None:
    """An option in README.md or the manual is one a command's --help lists; those of other programs are named here."""
    pytest.importorskip("pcbnew")
    known = {"--help", "--version", "--stop-on-error"}   # the last is kicad-cli's
    for name in command.COMMANDS:
        told = subprocess.run([sys.executable, str(FOLDER), name, "--help"], capture_output=True, encoding="utf-8",
                              check=True).stdout
        assert "pcbnew" not in told   # help is for users: what the code needs stands in the modules
        known |= set(re.findall(r"^  (?:-\w, )?(--[a-z][a-z-]+)", told, re.MULTILINE))
    for document in ("README.md", "MANUAL.md"):
        text = next(p for p in (FOLDER / document, FOLDER.parent / document) if p.is_file()).read_text(encoding="utf-8")
        assert set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text)) <= known, document


def test_a_fault_of_our_own_is_no_verdict(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Python ends with 1 for an error nobody catches, and 1 from check means: places too close."""
    def broken(_argv: list[str]) -> int:
        raise OverflowError("too large")
    monkeypatch.setattr("creepaware._internal.check_board.main", broken)
    assert command.main(["check", "x.kicad_pcb"]) == 2
    said = capsys.readouterr().err
    assert "OverflowError: too large" in said
    assert "nothing here is a verdict" in said


@pytest.mark.parametrize(("stop", "code", "said"), [
    (KeyboardInterrupt(), command.STOPPED, "stopped"), (PermissionError(13, "not allowed", "x.json"), 2, "x.json")])
def test_a_run_cut_short_says_so_in_a_line(stop: BaseException, code: int, said: str, monkeypatch: pytest.MonkeyPatch,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    """Ctrl-C, or a file that can't be written: no traceback, and no exit code of a verdict."""
    def cut(_argv: list[str]) -> int:
        raise stop
    monkeypatch.setattr("creepaware._internal.check_board.main", cut)
    assert command.main(["check", "x.kicad_pcb"]) == code
    text = capsys.readouterr().err
    assert said in text
    assert "nothing here is a verdict" in text
    assert "Traceback" not in text


def test_control_characters_are_shown_not_sent() -> None:
    """A net named with an escape sequence can't clear the screen or hide a line; text and line ends pass."""
    out = io.StringIO()
    print("net \x1b[2J\r\x9b1m Ω\u202e\tend", file=command.Plain(out))
    assert out.getvalue() == "net \\x1b[2J\\x0d\\x9b1m Ω\\u202e\tend\n"


def test_what_could_steer_the_terminal_is_spelt_out() -> None:
    """Colours, a carriage return, and the marks that make a name read as another."""
    out = io.StringIO()
    command.Plain(out).write("a\x1b[2Jb\rc\u202ed\u061ce\u200ff\n")
    assert out.getvalue() == "a\\x1b[2Jb\\x0dc\\u202ed\\u061ce\\u200ff\n"


@pytest.mark.parametrize(("missing", "said"), [("pcbnew", "KiCad 11 has no pcbnew"),
                                               ("numpy", "nothing here is a verdict")])
def test_a_python_without_kicads_module_is_told_so(missing: str, said: str, monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    """That is the wrong Python, no fault of ours; any other missing module is one. Neither ends with 1, a verdict."""
    def without(_argv: list[str]) -> int:
        raise ModuleNotFoundError(f"No module named {missing!r}", name=missing)
    monkeypatch.setattr("creepaware._internal.check_board.main", without)
    assert command.main(["check", "x.kicad_pcb"]) == 2
    assert said in capsys.readouterr().err


def test_the_texts_links_lead_somewhere() -> None:
    """Every link from one of the texts to a file here, and to a heading in it, has its target."""
    top = Path(__file__).resolve().parents[1]
    if not (top / "README.md").is_file():   # in a repository of its own the texts are one folder up
        top = top.parent
    links = [(text, *found) for text in sorted(top.glob("*.md"))
             for found in re.findall(r"\]\(([\w.-]*)(?:#([\w-]+))?\)", text.read_text(encoding="utf-8"))]
    assert len(links) > 10
    for text, name, heading in links:
        target = top / name if name else text
        assert target.is_file(), (text.name, name)
        if heading:
            heads = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.MULTILINE)
            anchors = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in heads}
            assert heading in anchors, (text.name, heading)


def test_no_module_runs_what_python_3_11_lacks(tmp_path: Path) -> None:
    """array.array takes a type in brackets from Python 3.12 only; neither mypy nor ruff tells."""
    code = """if True:
        import array, importlib.util, pathlib, sys
        class Old(array.array):
            __class_getitem__ = None
        array.array = Old
        folder = pathlib.Path(sys.argv[1])
        sys.path.insert(0, str(folder.parent))
        for file in sorted((folder / "_internal").rglob("*.py")):
            if file.stem == "own_areas" and not importlib.util.find_spec("pyclipper"):
                continue   # loaded only by who asks for it
            importlib.import_module(".".join(file.relative_to(folder.parent).with_suffix("").parts))
        import creepaware.api"""
    done = subprocess.run([sys.executable, "-c", code, str(FOLDER)], cwd=tmp_path, capture_output=True,
                          encoding="utf-8", check=False)
    assert done.returncode == 0, done.stderr


def test_the_manuals_example_rules_are_the_demos() -> None:
    """The demo's rules are tried with KiCad, so the ones to copy from the manual are known to work."""
    from creepaware._internal import demo_board
    manual = next(p for p in (FOLDER / "MANUAL.md", FOLDER.parent / "MANUAL.md") if p.is_file())
    example = manual.read_text(encoding="utf-8").split("```\n(version 1)")[1].split("```")[0]
    assert demo_board.RULES.startswith("(version 1)" + example)
