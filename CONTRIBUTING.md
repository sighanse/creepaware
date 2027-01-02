# Helping with creepaware

creepaware is maintained in spare time: **best effort, no promises.** A report may have to wait, and not every wish fits.
Differential pairs, length matching, more than two copper layers and placing parts are left out on purpose.

## Report a fault
The worst fault is a **distance that passes although it is too small**. Report it even if you aren't sure.

1. Run the same command with `report` before it:
   `python creepaware report check my-board.kicad_pcb`
2. Read `creepaware-report.md`. It holds the versions, options, net classes, rules and the output, but not the board.
   Names of nets, rules, files and so on are replaced; usual references and pads (`U3.12`), places and sizes are not.
   Nothing is sent.
3. Open an issue, paste the report, and say what you expected and what happened.

**Don't attach a board that is confidential:** issues are public. A small invented board that shows the fault helps most;
`python creepaware demo` writes one to start from.

If a board could harm the computer of someone who opens it, don't open a public issue: see `SECURITY.md`.

## Change the code
You need KiCad 10 with its Python (3.11 or newer). A C compiler is optional.

```
python -m pip install -r requirements-dev.txt     # pytest, ruff, mypy, pyclipper
python -m pytest creepaware/tests     # some minutes; without pcbnew, a C compiler or pyclipper their tests are skipped
ruff check .
mypy creepaware
```

GitHub runs the same on every pull request, without KiCad: run the tests with KiCad yourself.

- Talk about anything large in an issue first.
- A fix comes with a test that fails without it.
- If the demo board or its tracks change, draw the pictures again: `python -m creepaware.tests.readme_pictures`.
- Standard library and `pcbnew` only. The one exception is `pyclipper`, and only when it is asked for (below).
- Only the modules in `_internal/kicad/` may use `pcbnew`, which KiCad 11 no longer has. The others work with the
  items and areas these give; a board itself they only pass on.
- KiCad's geometry goes with `pcbnew`, so there is a second one on trial: `CREEPAWARE_GEOMETRY=pyclipper` before a command or
  the tests makes them use `_internal/own_areas.py`. It must give the same answers: change it together with
  `_internal/kicad/shapes.py`, and run the tests both ways. Without that setting nobody needs `pyclipper`.
- What other programs may use is in `api.py`; everything else goes into `_internal/`.
- `sigsearch.c` and its Python twin must give the same routes; `test_sigsearch.py` compares them.
- If the code can't judge something, it says so and fails. It never counts that as a pass.
- A change that users can notice gets a line in `CHANGELOG.md` under *Unreleased*. If a board that passed may now fail, start
  the line with **Measure your boards again**. `MANUAL.md` says what a version may change.
- How a release is made: `RELEASING.md`.
- Your change is published under the MIT licence (`LICENSE`).

## The tests
The tests are in the repository, not in the zip of a release. `python -m pytest creepaware/tests` runs them all.

Some make boards at random. Each of these can also be run alone, over as many boards as you like; give the first and the last
number:

| `python -m creepaware.tests.` | What it does |
|---|---|
| `test_random_boards 0 200` | Routes boards with parts, cut-outs and every kind of rule the router reads, and lets KiCad's DRC judge them. About 20 minutes per 60 boards on one processor |
| `test_random_pours 0 100` | Routes such boards, pours ground on them and lets KiCad's DRC judge the result, its creepage check included. About 12 s each |
| `test_random_gaps 0 500` | Measures boards with the distance check and with a second calculation that shares no code with it |
| `test_nearest 0 100` | The same for the nearest places of `check BOARD NET NET` and `--distances`, which are farther apart |
| `test_air_gaps 0 300` | Measures the clearance on random boards and compares it with a second calculation |
| `test_pours 0 300` | Has KiCad fill the zones of random boards, and measures the gaps between them a second time. 1 to 3 s each |
| `test_random_rules 0 200` | Puts pairs of copper under random rules and compares the distance read here with the one KiCad's DRC names. About 2 s each |
| `test_turned_boards 0 200` | Moves, turns and flips boards and renames their nets: the distances must stay the same. Add a board file of your own at the end to test that |
| `test_damaged_files 0 200` | Cuts off and scrambles the board, project and rule files: the commands must stop with a message or give a verdict. It lists every damage after which fewer places are too close, for you to judge |

`test_examples.py` routes six of KiCad's own example boards (package `kicad-demos`, or their folder in `KICAD_DEMOS`).
