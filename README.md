# ![creepaware](logo.svg)

*Just another KiCad router*, but one that keeps creepage distances.

Creepage is the shortest way between two pieces of copper along the board's surface. On a board with mains or other high
voltage it must be long enough, or the surface may start to conduct.

![Two pads with a slot between them. Creepage goes round the slot, clearance straight over it. With the short slot creepage is 6.1 mm, too close for a rule of 6.4 mm; with a longer slot it is 6.9 mm.](pictures/creepage-slot.svg)

creepaware routes the signals of two-layer KiCad boards and keeps both creepage and clearance, the distance through the air.
Then it measures these distances on the finished board, also round slots and over the board's edge. The distances come from
your board's own rules.

**An early version, tested on Linux only.** A pass is no safety approval: see [What a pass doesn't say](#what-a-pass-doesnt-say).

## What you need
- **KiCad 10** and its Python (3.11 or newer). **KiCad 11 doesn't work yet:** it no longer has `pcbnew`, the Python module
  creepaware is built on. You have the right Python when `python -c "import pcbnew"` prints nothing.
  Where there is no `python` command, as on Ubuntu and Debian, write `python3` instead, here and below.
- Optional: a C compiler, which makes the router faster.

There is nothing to install: download the zip of the [latest release](https://github.com/sighanse/creepaware/releases/latest),
unpack it, and run the commands in its folder. A clone of this repository works too.

## Try it
`demo` writes a small invented board with a mains side, to try the other commands on:

```
$ python creepaware demo
$ python creepaware rules out/demo/demo.kicad_pcb LINE GND
LINE to GND:
  clearance 5 mm, through the air: rule 'Mains to low voltage'
  creepage 6.4 mm, along the surface: rule 'Mains to low voltage'
...
$ python creepaware route out/demo/demo.kicad_pcb
...
routed in 3 s: 8 of 8 nets complete, 0 pads open on 0 nets; 57 segments (236 mm), 0 vias; 5 grid profiles
...
KiCad DRC, new against the input board: none
...
safety distances, pours filled (demo-signals-filled.kicad_pcb, for `check` too): 0 place(s) too close
$ python creepaware check out/demo-signals-filled.kicad_pcb LINE GND
...
LINE / GND on demo-signals-filled.kicad_pcb:
  creepage, along the surface: 8.70 mm, top at (86.0, 49.9); 6.4 mm asked (Mains to low voltage)
  clearance, through the air: 8.69 mm, top at (86.0, 50.0); 5 mm asked (Mains to low voltage)
...
$ python creepaware check out/demo-signals-filled.kicad_pcb --drc
...
KiCad's DRC: 0 error(s), 0 warning(s); not listed: 0 cosmetic one(s), 0 the project excludes
verdict on both: nothing wrong found
```

![The demo board before and after routing. The tracks and the ground pour keep away from the mains side.](pictures/demo-routed.svg)

Open `out/demo-signals-filled.kicad_pcb` in KiCad to see the result yourself. `route` never changes the board you give it.

For your own board, first write its creepage rules: [Rules for your own board](MANUAL.md#rules-for-your-own-board).

## Commands
| `python creepaware ...` | What it does |
|---|---|
| `rules BOARD [NET NET]` | Shows which nets are in which class and the distances the rules ask, or those between two nets and which rule asks them |
| `route BOARD` | Routes the signals into a copy, then runs KiCad's DRC on it and measures the distances with the pours filled |
| `pour BOARD` | Draws a ground pour that keeps the creepage distances, in a copy, with vias between its two sides, and checks it the same way |
| `check BOARD` | Measures the distances on any filled board; `--fill` fills the pours in a copy first |
| `check BOARD --drc` | Runs KiCad's DRC on the board as well and gives one verdict on both |
| `check BOARD NET NET` | Shows how near two nets come, and where |
| `demo` | Writes the demo board |
| `report COMMAND ...` | Runs one of these commands and writes what a fault report needs, without the board |

- `COMMAND --help` lists all options.
- **Together with your Gerbers:** a KiCad jobset can run `check` too, and gives no files if it fails:
  [In a KiCad jobset](MANUAL.md#in-a-kicad-jobset).
- `route`, `pour` and `check` can also write the result for other programs (`--json FILE`); `route` and `check` can draw
  every problem (`--picture FILE.svg`), or a copy of the board with each place marked (`check --mark FILE.kicad_pcb`).
- `check --distances FILE.md` writes a record for a product's documentation: how near the net classes come, even where
  that is far enough.
- **In automatic checks use `--strict`:** `route`, `pour` and `check` then also fail on a warning, such as a rule that fits nothing.
- **Exit code 0** means that nothing **that was measured** is too close and that every net is complete (`route`) or
  every pad of the net is joined (`pour`).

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
- [MANUAL.md](MANUAL.md): rules, options, open nets, all limits, and what a new version may change
- [CHANGELOG.md](CHANGELOG.md): what changed in each version
- [CONTRIBUTING.md](CONTRIBUTING.md): how to report a fault, change the code or run the tests
- [SECURITY.md](SECURITY.md): how to report anything that could harm a computer

creepaware is maintained in spare time: best effort, no promises.

**Licence:** [MIT](LICENSE). The routing ideas come from
[KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools) (MIT) and the PathFinder algorithm; the code is
written from scratch.
