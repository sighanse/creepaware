# ![creepaware](logo.svg)

[![Latest release](https://img.shields.io/github/v/release/sighanse/creepaware)](https://github.com/sighanse/creepaware/releases/latest)
[![Checks](https://github.com/sighanse/creepaware/actions/workflows/checks.yml/badge.svg)](https://github.com/sighanse/creepaware/actions/workflows/checks.yml)

*Just another KiCad router*, but one that keeps creepage distances.

**Creepage** is the shortest way between two pieces of copper along the board's surface. On a board with mains or other high
voltage it must be long enough, or the surface may start to conduct. **Clearance** is the distance through the air.

![Two pads with a slot between them. Creepage goes round the slot, clearance straight over it. With the short slot creepage is 6.1 mm, too close for a rule of 6.4 mm; with a longer slot it is 6.9 mm.](pictures/creepage-slot.svg)

**Why not KiCad alone?** KiCad fills copper zones to the clearance, not to the creepage. So a ground pour can come too close to
mains, and you have to find and fix every such place yourself. creepaware works on two-layer boards and takes the distances
from your board's own rules:
- **`check` measures** creepage and clearance on a finished board, also round slots and over the board's edge. It doesn't matter
  how the board was routed.
- **`route` draws the signal tracks** so that they keep both distances.
- **`pour` draws a ground pour** that keeps them too.

![The demo board with a ground pour too near the mains side. Three places are numbered, each with a circle as large as the distance required. Close up, place 1 is 4.99 mm from GND to LINE, but the rule requires 6.4 mm.](pictures/demo-checked.svg)

**An early version, tested on Linux only.** A pass is no safety approval: see [What a pass doesn't say](#what-a-pass-doesnt-say).

## What you need
- **KiCad 10.** KiCad 11 doesn't work yet.
- **KiCad's own Python.** You have the right one when `python -c "import pcbnew"` prints nothing. On Ubuntu and Debian the command
  is `python3`, here and below.
- Optional: a C compiler, which makes the router faster.

There is nothing to install: download the zip of the [latest release](https://github.com/sighanse/creepaware/releases/latest),
unpack it, and run the commands in its folder. A clone of this repository works too.

## Try it
Write a small invented board with a mains side, route it, and check the result:

```
python creepaware demo
python creepaware route out/demo/demo.kicad_pcb
python creepaware check out/demo-signals-filled.kicad_pcb --drc
```

The last line should be `verdict on both: nothing wrong found`. Open `out/demo-signals-filled.kicad_pcb` in KiCad to see the
board. `route` never changes the board you give it.

![The demo board before and after routing. The tracks and the ground pour keep away from the mains side.](pictures/demo-routed.svg)

<details>
<summary>What the commands print, and how to ask about two nets</summary>

```
$ python creepaware rules out/demo/demo.kicad_pcb LINE GND
LINE to GND:
  clearance 5 mm, through the air: rule 'Mains to low voltage'
  creepage 6.4 mm, along the surface: rule 'Mains to low voltage'
...
$ python creepaware route out/demo/demo.kicad_pcb
...
routed in 3 s: 8 of 8 nets complete, 0 pads open on 0 nets; 51 segments (236 mm), 0 vias; 5 grid profiles
...
KiCad DRC, new against the input board: none
...
safety distances, pours filled (demo-signals-filled.kicad_pcb, for `check` too): 0 place(s) too close
$ python creepaware check out/demo-signals-filled.kicad_pcb LINE GND
...
LINE / GND on demo-signals-filled.kicad_pcb:
  creepage, along the surface: 8.70 mm, top at (86.0, 49.9); 6.4 mm required (Mains to low voltage)
  clearance, through the air: 8.69 mm, top at (86.0, 50.0); 5 mm required (Mains to low voltage)
...
$ python creepaware check out/demo-signals-filled.kicad_pcb --drc
...
KiCad's DRC: 0 error(s), 0 warning(s); not listed: 0 cosmetic one(s), 0 the project excludes
verdict on both: nothing wrong found
```

</details>

## Use it on your own board
**First write the board's creepage rules:** [Rules for your own board](MANUAL.md#rules-for-your-own-board). Then:

| You want to | `python creepaware ...` |
|---|---|
| see which distances your rules require | `rules BOARD` |
| check a board, however it was routed | `check BOARD --drc` (with KiCad's own rule check, the DRC) |
| see the faults in KiCad | `check BOARD --mark out/marked.kicad_pcb` (a copy with each place marked; `route` and `pour` have it too) |
| know how near two nets come | `check BOARD LINE GND` |
| route the signals | `route BOARD` (into a copy, which is then checked) |
| pour ground | `pour BOARD` (into a copy, which is then checked; `--keep-outline` keeps it inside the ground zone you have drawn) |
| report a fault in creepaware | `report COMMAND ...` (without the board) |

- **Exit code 0** means that nothing **that was measured** is too close, and that every net is complete (`route`) or every pad of
  the net is joined (`pour`).
- **In automatic checks** use `--strict`, so that warnings fail too.
- `COMMAND --help` lists all options by what they are for. The manual has [recipes for common tasks](MANUAL.md#common-tasks), such as a check with every
  Gerber export.

**With an AI assistant:** the folder `creepaware` holds [instructions for it](creepaware/SKILL.md), in the open
[Agent Skills](https://agentskills.io) format. Copy that folder to where your assistant keeps its skills, or tell it to read the
file. It can still make mistakes, so look at the rules and the result yourself.

## What a pass doesn't say
- **It doesn't say that your rules are right.** Run `rules` first, look for each dangerous net in its class, and compare the
  distances with your safety standard.
- **Without creepage rules nothing is measured.** `check` and `route` then stop. For a board that needs none, `route` takes
  `--no-creepage-rules`.
- **Component bodies, screws, washers and dirt aren't seen.** A screw in a hole or slot bridges it.
- **`check` measures only the distances between nets:** creepage, and clearance of 1 mm or more (between two pours also
  less). KiCad's DRC judges everything else: add `--drc` to run it on the same board. `route` does that itself.
- **A pour is measured as it was last filled.** Fill the board (key B in KiCad) and save it before `check`, or use `--fill`.
- **Slots count as at pollution degree 2,** for indoors. For dusty or damp places add `--pollution-degree 3`.

## What it doesn't do
More than two copper layers, differential pairs, length matching and placement. Power nets are better drawn as pours:
`route` leaves a net to its zones when they take in all its pads, and `--poured` names those you will draw later.

## More
- [MANUAL.md](MANUAL.md): common tasks, rules, options, open nets, all limits, and what a new version may change
- [CHANGELOG.md](CHANGELOG.md): what changed in each version
- [CONTRIBUTING.md](CONTRIBUTING.md): how to report a fault, change the code or run the tests
- [SECURITY.md](SECURITY.md): how to report anything that could harm a computer

creepaware is maintained in spare time: best effort, no promises.

**Licence:** [MIT](LICENSE). The routing ideas come from
[KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools) (MIT) and the PathFinder algorithm; the code is
written from scratch.
