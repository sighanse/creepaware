# Changelog

What users can notice, newest first, in the form of [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
What a new version may change is in [MANUAL.md](MANUAL.md#what-a-version-may-change).

**Measure your boards again** marks a change that can turn a pass into a fail: a board that passed before may have a place
that is too close.

## [Unreleased]

## [0.5.0] - 2027-01-02
### Added
- `creepaware/SKILL.md` tells an AI assistant how to use the tools, and what it must not do to get a pass.
- `pour --keep-outline` replaces the net's own zones and stays inside their outlines, so that ground drawn on the low-voltage side
  doesn't spread between the mains parts.
- `route --mark FILE.kicad_pcb` and `pour --mark FILE.kicad_pcb` write a copy of the board for KiCad with each problem marked, as
  `check --mark` does: what is too close, KiCad's new errors and the pads that aren't joined.

### Changed
- The help of each command groups its options by what they are for, and `--help` alone says how to start. No existing option
  has changed.
- The manual has a table for choosing where ground goes, lists the fields of the JSON report by command, and shows a marked board. It no
  longer suggests `pour --replace` first, which lets ground go between mains parts.
- In the list of `--mark` and the picture of `--picture` a place no longer says twice that it is too close.
- `route --tries` takes the tidiest of the orders that leave as many pads open: shorter tracks, fewer vias and bends. Until now it
  took the first of them.
- The list beside the marks of `--mark` says why the run failed, and `route --picture` also shows pads that a pour or a track doesn't
  join once KiCad has filled the board.
- `check` and `route` work out distances round slots and edges faster, most of all on boards with many of them; the results are the
  same.
- `pour` names `--no-creepage-rules` when it stops because a board has no creepage rule, as `route` does.

### Fixed
- The manual says where the safety distances are in the JSON report of `route` and `pour`, under `distances`, and names every field of a
  gap.

## [0.4.0] - 2027-01-02
### Added
- `check --mark FILE.kicad_pcb` writes a copy of the board for KiCad, with each place that is too close marked: its number, a
  circle as large as the distance required, the measured way, and a list beside the board.
- `route` tidies its tracks at the end: fewer vias and bends, no small steps, and straight ends into the pads. On the board it
  was made for, 14 of 191 vias and a third of the bends went. Every distance is kept as before. A run takes longer;
  `--no-tidy` leaves it out.
- `route --edge-room` keeps tracks off the board's edge where another way isn't much longer, so that a ground pour can run along
  it.
- `pour` lists the pads that have fewer than four thermal spokes, and what is in the way of each missing one: a track, the next pad,
  the board's edge. The JSON report has them under `few_spokes`.
- The manual starts with recipes for common tasks. The README shows what `check` finds, and sorts the commands by what you want to
  do.

### Changed
- The text on the screen says "required" where it said "asked", such as `6.4 mm required`; so does the file of `--distances`. The
  JSON report is as before. A program should read that, not the text.
- `route` is a little faster on boards with slots or creepage round the board's edge; the routes are the same.

### Fixed
- `pour` picks the right angle for the thermal spokes of pads that aren't round. KiCad turns those the other way, so such a pad could
  end up with a spoke fewer than possible. The spokes were counted right, so this never gave a wrong pass.

## [0.3.1] - 2027-01-01
**Needs KiCad 10.** KiCad 11 no longer has the Python module that creepaware is built on.

### Changed
- `check` is much faster on a board with a big pour: 18 s instead of 84 s on the board it was made for. It grows only the part
  of a pour that is near the other net; the distances are the same.
- `pour`, and `route` on a board with pours and teardrops, have KiCad do its full rule check once, on the finished board, not
  with every fill in between.

### Fixed
- `pour` no longer turns a pad's thermal spokes when that cuts off a piece of the pour. It took the angle with the most spokes, and
  could then end with `NOT JOINED`; it never gave a wrong pass.
- `pour` finds the best angle also for a pad with copper on one side only, where it could miss a spoke.
- A board saved by a newer KiCad is called that, no longer "not a board, or a damaged one", and the message says how to make a
  copy that KiCad 10 can read.

## [0.3.0] - 2026-12-31
### Added
- `check --drc` runs KiCad's DRC on the board as well and gives one verdict on both: 0 only when neither finds anything wrong.
  `creepaware.api.check_board()` does the same from Python.
- `check`, `route` and `pour` list every place that is too close, where they listed one for each piece of copper: mending it only
  showed the next one. More places are listed than before on the same board.
- The way between the two nets is drawn in every close-up of `--picture`, and is in the `--json` report (`path`).

### Fixed
- **Measure your boards again** if you went by `route` alone: it could miss that a new track is too close, when the same two pieces
  of copper were closer still somewhere else before routing. It listed only that old place, as `NOT NEW`, and could end with 0.
  `check` failed such a board all the same.
- `route` and `pour` could fail on a board with some 200 or more messages of a cosmetic kind, such as footprints whose library KiCad
  doesn't find: KiCad lists only 199 of them, and not the same ones before and after.

### Changed
- `pour` turns every pad's thermal spokes to the angle that gives it the most, not only those of pads KiCad finds joined too
  weakly, and no longer takes the first angle KiCad accepts. It takes longer where pads lack spokes: KiCad fills the board up
  to four times more.
- `pour` draws its outline in seconds where it took minutes: round zones of other nets, whose rounded edges have thousands of
  short sides.

## [0.2.0] - 2026-12-30
**Its `route` can end with 0 on a board that is too close:** see the fault fixed in 0.3.0. Its `check` finds such a place.

### Added
- `pour`: draws a ground pour that keeps the creepage distances too, which KiCad's own fill doesn't, with vias that join
  its two sides, and checks the result. The board you give it stays as it is.

### Fixed
- **Measure your boards again:** the distance check could miss a clearance to copper on the other side of the board, round its
  edge or through a slot, cut-out or unplated hole, when the way through the air slants and only little was missing. In trials
  on 1.6 mm boards that was up to 0.6 mm at slots and 0.1 mm at a plain edge.
- **Measure your boards again** if they have teardrops: `check --fill` and `route` filled the pours once before measuring, but
  KiCad fits its teardrops to a changed pour only in the next fill. One that came too close could be missing, and the board
  passed. They now fill until nothing changes, so a board with teardrops takes longer.
- `route` keeps the clearance to copper on the other side of the board too, where the way through the air slants across a
  slot, cut-out or unplated hole. It kept only the way along the surface; the distance check then reported the place.
- `route` heeds a `physical_hole_clearance` rule both ways within one net. It kept a via's hole off a pad of its own net, but
  not the via's ring off that pad's hole, nor two vias off each other, and its exact check passed what KiCad's DRC then
  reported.

## [0.1.0] - 2026-12-28
The first release, tested on Linux only. **Its `check` can pass a board that is too close:** see the first two faults fixed in
0.2.0, and measure such boards again.

### Added
- `route`: routes the signal nets of a two-layer KiCad 10 board and checks the result.
- `check`: measures creepage and clearance between nets and compares them with the board's rules; on request for two nets
  only, or with a record of the nearest places (`--distances`).
- `rules`: shows how the board's rules are read, and which nets are in which class.
- `demo`: writes a small board to try the commands on.
- `report`: writes a fault report without the board and without its names.
- `--picture`: draws the board with a number at every problem.
- `--json` for other programs, also when a run stops, and `--strict`, which fails `route` and `check` on any warning.
- `creepaware.api`: the same from Python.
