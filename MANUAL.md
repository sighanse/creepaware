# creepaware: the manual

Start with [README.md](README.md). `python creepaware COMMAND --help` lists every option.

- [Common tasks](#common-tasks)
- [Rules for your own board](#rules-for-your-own-board)
- [How the rules are read](#how-the-rules-are-read)
- [Routing](#routing)
- [Pouring ground](#pouring-ground)
- [Defaults for a project](#defaults-for-a-project): `creepaware.toml`
- [When a net stays open](#when-a-net-stays-open)
- [Checking](#checking)
- [Results](#results): exit codes, `--json`, pictures, marks in a copy of the board
- [In a KiCad jobset](#in-a-kicad-jobset): the check together with your Gerbers
- [Use from Python](#use-from-python)
- [Limits](#limits)
- [What a version may change](#what-a-version-may-change)

## Common tasks
All of them need the board's creepage rules first: [Rules for your own board](#rules-for-your-own-board).

**Check a board you routed yourself.** Fill the pours and save, then:
```
python creepaware rules my-board.kicad_pcb
python creepaware check my-board.kicad_pcb --drc --mark out/marked.kicad_pcb
```
In the output of `rules`, check that every dangerous net is in its class. If the check fails, open `out/marked.kicad_pcb` in KiCad: each
fault with a place is marked. More: [Checking](#checking).

**Route a board and pour ground:**
```
python creepaware route my-board.kicad_pcb
python creepaware pour out/my-board-signals.kicad_pcb
python creepaware check out/my-board-signals-poured.kicad_pcb --drc
```
If the board has a ground zone already, add `--keep-outline` to `pour` (ground stays where you drew it) or `--replace` (ground goes
wherever the rules let it). More: [Routing](#routing), [Pouring ground](#pouring-ground).

**Get a net complete that stays open.** Read the reason `route` gives, then let it try finer grids, or other orders of the nets:
```
python creepaware route my-board.kicad_pcb --auto
python creepaware route my-board.kicad_pcb --tries
```
More: [When a net stays open](#when-a-net-stays-open).

**Check in a script or on a server:**
```
python creepaware check my-board.kicad_pcb --fill --drc --strict --json out/check.json
```
Exit code 0 is a pass. More: [Results](#results).

**Check with every Gerber export:** [In a KiCad jobset](#in-a-kicad-jobset).

## Rules for your own board
The tools bring no distances of their own. You set both parts in KiCad, under Board Setup:
1. **Net Classes:** add a class for the dangerous nets, here `Mains`, and give it its nets by name or pattern on the same
   page.
2. **Custom Rules:** say what distance such a class keeps from the rest. KiCad saves this as `<board>.kicad_dru`:

```
(version 1)
(rule "Mains to mains"
  (condition "A.NetClass == 'Mains' && B.NetClass == 'Mains' && A.NetName != B.NetName")
  (constraint clearance (min 2.5mm))
  (constraint creepage (min 3.0mm)))
(rule "Mains to low voltage"
  (condition "A.NetClass == 'Mains' && B.NetClass != 'Mains'")
  (constraint clearance (min 5.0mm))
  (constraint creepage (min 6.4mm)))
```

3. **Your numbers:** these are only an example. Take yours from the standard for your product, voltage and surroundings.
4. Save the board, then look at how the tools read the rules, before you trust a pass:

```
$ python creepaware rules my-board.kicad_pcb LINE GND
LINE to GND:
  clearance 5 mm, through the air: rule 'Mains to low voltage'
  creepage 6.4 mm, along the surface: rule 'Mains to low voltage'
```

Without the two nets, `rules` lists each net class with its nets. **Look there for every dangerous net:** one that was
forgotten stands under `Default` and gets the distances of a harmless one. No tool can notice that for you.

With two nets it lists every rule that fits. For a rule about one kind of copper or one part, it also says which. If a net's name
starts with a minus, put `--` before the names: `rules BOARD -- -HV GND`.

**A separate distance for one part.** The pads of a transistor or an optocoupler may lie closer than its nets have to, or
have to keep more. Give that part a rule, as the last one in the file:

```
(rule "Q1 own pads"
  (condition "A.memberOfFootprint('Q1') && B.memberOfFootprint('Q1')")
  (constraint creepage (min 2.5mm)))
```

- It holds between the pads of that part only. A track that joins one is judged by the nets' rules, as is any other part.
- `check` lists pads closer than the nets' rule but within this one as `accepted, own pads of Q1`.
- Write the reference without `*` or `?`. A creepage rule for anything else after it cancels it, as KiCad takes the last.
- Pads without a net count too. For copper drawn inside the part a stricter rule can't be judged, and `check` stops.
- Two parts with the same reference count as one.
- It covers creepage. A clearance for one part is read like any other clearance rule.

**Pollution degree** says how much dirt and damp the board meets (IEC 60664-1). Dirt bridges a narrow slot, so a slot counts
only from 0.25, 1 or 1.5 mm wide, for degree 1, 2 or 3. The default is 2, for indoors; take 3 for dusty or damp places. Set it
with `--pollution-degree`, or as `pollution_degree` in the `[board]` table of `creepaware.toml`. It doesn't change the
distances in your rules, so choose those for the same degree.

## How the rules are read
**When several rules fit:**
- **Clearance:** the last one in the file decides, as in KiCad, even if it requires less than an earlier one or the net class.
  So write the strict rules last, or leave the strict nets out of the later ones.
- **Creepage:** the largest one counts. KiCad takes the last.

**KiCad may ignore the whole rule file.** One mistake in a `.kicad_dru` (an unknown unit, no unit, the same constraint twice in
a rule) makes KiCad 10 drop every rule in it. `kicad-cli` says nothing, and its DRC then passes whatever the rules require. So
`route`, `check` and `rules` first try the file on a tiny board, which takes about a second, and stop with the name of the
faulty rule. Without `kicad-cli` they only say that the file wasn't tested.

**Conditions in KiCad 10** can surprise. The tools read them the same way:
- **`||` comes before `&&`,** the opposite of most languages: `a && b || c` means `a && (b || c)`. Write the parentheses; the
  tools warn when they are missing.
- `==` and `!=` ignore upper and lower case, and take `*` and `?` on the right side only. `memberOfFootprint()`,
  `hasNetclass()` and net class patterns are case-sensitive.
- A net is in its own classes and in `Default`. `A.NetClass == 'X'` fits any of them. `'X' == A.NetClass` fits only the whole
  list, such as `'Mains,Default'`.
- `A.Net` is a number: compare it with `B.Net`, or use `A.NetName` for a name.
- **Copper drawn without a net** (a line, a logo) is in `Default`, but `A.NetClass != B.NetClass` is true for it next to
  anything. A text has no net or class at all, so neither `==` nor `!=` fits it. The tools don't tell the two apart: if a
  condition fits either, they apply the rule.
- `isPlated()` is true only for through-hole pads and vias. Only pads have a `Hole_Size_X`; for a via use `A.Hole`.

**Warnings about mistakes:** a wrong name in a rule or class drops a distance, and KiCad says nothing. The exit code stays the
same, because a rule may have no use on this board. **With `--strict`, any warning fails `route` and `check`:** they end with
1, list the warnings again, and `failed` holds `warnings`. Use it in automatic checks, where nobody reads the text. It needs
the last checks of `route`, so it can't go with `--no-drc`.
- All commands name a net class that nets are given but the project doesn't define.
- `check` and `route` name each creepage rule, and each clearance rule of 1 mm or more, that fits no copper on the board. In
  the JSON of `check` they are in `rules_idle`. All warnings are in `warnings`.
- `route` warns when the project tells KiCad's DRC to ignore a type of fault that a new project doesn't ignore. KiCad then
  finds no faults of that type.
- `route` says so when a net is left to a pour but the board has no zone of that net.

## Routing
`route` never replaces the input board. The routed board goes to `out/` beside the `creepaware/` folder, or to any place given
with `--out`. Copies of the `.kicad_pro` and `.kicad_dru`, a copy with the pours filled and KiCad's report go with it. Files
outside `out/` are only replaced with `--overwrite`. A folder that can't be written stops the run before it starts.

**A partly routed board:** tracks and vias already drawn stay as they are. Pads they join count as joined, so such a net gets no
second track, and new tracks may start from drawn ones. As in KiCad, two pieces are joined where the end of one lies in the
other. The router doesn't check drawn tracks against the rules; the DRC and the distance check at the end do, and list what was
wrong before separately. Pieces that lead to no pad are named, since KiCad reports each as unconnected.

**Rule areas** keep out of the route what they forbid: tracks, vias or both. `--planes`, which works out how far a ground pour
reaches, goes by whether an area forbids pours: an area without tracks may still hold ground copper.

**The ground plane** is known by its net's name: `GND`, or the names given with `--plane-nets` (wildcards work, such as
`"*GND"`) or as `plane_nets` in `creepaware.toml`. It is left to its pour and not routed unless you give `--planes`; the
command says so. With `--planes` its pads count as joined only if the tracks and the board's own zones, once filled, join
them all. On a board without such a zone yet, `route` says `OPEN` and ends with 1 if the tracks alone don't. A ground with any
other name is routed as a signal, with a note if the name looks like one (`0V`, `/GND`).

**Nets with their own zones:** a net whose copper zones take in every pad of it is left to those zones, and the command says so.
- `--ignore-zones` routes such nets too; `--nets` routes the ones you name.
- If the zones miss a pad, the net is routed as usual. `--poured NET` leaves it to its zones all the same.
- Teardrops, which KiCad also keeps as zones, don't count.
- The zones are judged by their outlines first. Once KiCad has filled them, `route` checks that the copper really gets to
  every pad. If it doesn't, the run fails with `NOT JOINED by its pour` and names the first places: make the zone larger, or
  use `--ignore-zones`. For the ground plane and the nets you name with `--poured` it says the same, but doesn't fail.
- With `--no-drc` nothing is filled, so this isn't checked.

**Pins left open:** KiCad names the net of such a pin `unconnected-(...)`. If one has several pads, they aren't joined, and
the command says so; `--nets` routes them.

**Pours:** KiCad fills them to the clearance, not to the creepage. `route` therefore fills a copy (`<out>-filled.kicad_pcb`) and
measures it as `check` does. Places that are as close without any track or pour are counted separately. If a pour comes too
close, let [`pour`](#pouring-ground) draw it, give its zone a clearance as large as the creepage, or draw it smaller.

**KiCad's DRC** runs at the end, and `route` fails on faults the input didn't have.
- It runs without KiCad's own creepage check, which can take very long on a board with much copper; the distance check here
  measures creepage instead. For KiCad's answer too, run its DRC on the filled copy. Only a creepage rule for parts under
  1 mm, which the check here can't measure, still goes to KiCad.
- **Joined or not** is read from KiCad's list of open items. It ends at 499; for the nets after that, `route` asks KiCad's own
  record of what copper joins what.
- **It stops counting** at about 199 faults of a type. If a type is that common on the routed board, a new fault could be
  among those left out, so `route` fails: `failed` holds `kicad_drc`, and `drc` names the types under `not_all_counted`.
  Fix the old ones first. Types that no track can cause, such as silkscreen and courtyards, don't count here.
- `--no-drc` skips the DRC and the measured distances. Only the router's own check of tracks and vias is left, and the
  command says so.

**Long runs** report their progress on stderr. The first line comes after 10 seconds, the next ones at growing
intervals of at most 5 minutes. A run of an hour prints about 20 of them. `-v` shows what is done with each net instead.

```
[1:20] routing: net 34 of 93, 2 not complete
```

**Some nets only, or room for later copper:** `--nets` routes only the nets you name, and `--exclude` leaves nets out. With
`--reserve BOARD` the router keeps off the zones of another board, where you have planned the power pours.

## Pouring ground
KiCad fills a zone to the clearance, not to the creepage. `pour` draws zones that keep both, on both sides of the board, and
joins them with vias:

```
$ python creepaware route my-board.kicad_pcb
$ python creepaware pour out/my-board-signals.kicad_pcb --replace
$ python creepaware check out/my-board-signals-poured.kicad_pcb
```

**Route first.** The pour goes round the tracks that are there. If you route again, start from the board without the pour and
pour again. The input board is never changed: the result goes to `out/<board>-poured.kicad_pcb` or to `--out`, already filled,
with copies of the `.kicad_pro` and `.kicad_dru`.

**Which net:** the ground plane, known by its name as for `route`; `--net` names any other.

**Zones that are there already**
- The net's own zones stay as they are. They may be too close themselves, and where a pad lies between such a zone and the pour,
  KiCad counts its thermal spokes for each of the two and may find too few. `--replace` takes them off first, except those that
  belong to a part.
- `--keep-outline` takes them off too, and keeps the new pour inside their outlines, on each side of the board. Use it when ground
  belongs on one part of the board only, such as the low-voltage side. A pad outside gets no copper: draw a track to it, or draw the
  zone larger.
- The zones of other nets stay, and the pour keeps its distance from their outlines, filled or not.
- Rule areas keep out what they forbid: pours, vias or both.

**The pour goes wherever the rules let it,** also between two mains nets if there is room for the distances. If you don't want
ground there, draw a zone where you do want it and use `--keep-outline`, or draw a rule area that forbids pours.

**Options**

| Option | What it sets |
|---|---|
| `--pitch MM` | About how far apart the vias stand, 5 mm if not given. Where the copper is in small pieces, more are added so that each is joined |
| `--width MM` | The narrowest neck of copper, 0.5 mm if not given, or what the rules require of the net's tracks if that is more |
| `--cell MM` | The grid step, 0.2 mm if not given. A finer one finds narrower ways and takes longer |

**Vias and pads:** a via of the pour has the size of the net's class. Its ring stays 0.5 mm off every pad of the net, so it
doesn't carry off the heat the pad's thermal spokes are there to keep.

**Thermal spokes** join a pad to the pour. KiCad draws four on each pad and drops those that meet no copper, for example near the
pour's edge. `pour` turns the spokes of such a pad to where more of them reach the pour, and says which it turned:

![A pad at the edge of a ground pour. Upright, three of its four spokes reach the pour; turned by 45 degrees, all four do.](pictures/thermal-spokes.svg)

- It looks at twelve angles for every pad. A pad that gains nothing keeps its angle.
- KiCad then fills the board again, up to four times, and the spokes are counted. A pad that got fewer than expected tries another
  angle or goes back. So do the pads round one that is still joined too weakly.
- A pad also goes back if turning it would cut off a piece of the pour, even where another angle has more spokes.
- Pads of one part with the same number turn together. Only pads of the poured net turn.
- A pad that still has fewer than four is listed with what stands where the missing ones would meet the pour, such as
  `C3.2 top: 3 of 4; a track of +12V`. Move that, and the pad gets its spoke. `the pour ends there` means that nothing is near:
  the pour's edge is there for another reason, such as copper on the other side of a slot. Fewer spokes are no fault in themselves;
  `pour` ends with 1 only where KiCad finds too few.

**The result** is filled and judged as in `route`: KiCad's DRC may find nothing new, every pad of the net must be joined, and the
filled copper must keep the distances. Otherwise it ends with 1, but still writes the board so that you can look at it. A pad stays
`NOT JOINED` when nothing wide enough gets to it, or no spoke does: move a part or a track, or draw a track to the pad.
Pieces of copper under 1 mm² and those joined to no pad are left out.

## Defaults for a project
A file `creepaware.toml` beside the `creepaware/` folder saves typing the same options every time. Every line is optional, an
option on the command line overrides it, and paths are relative to the file's folder:

```toml
[board]
pollution_degree = 3            # --pollution-degree of route, pour and check

[route]
pcb = "my-board.kicad_pcb"      # the board, when none is named
out = "out/routed.kicad_pcb"    # --out
poured = ["+48V"]               # --poured
plane_nets = ["/GND"]           # --plane-nets; also the net pour takes
full_width = ["Mains"]          # --full-width

[check]
pcb = "out/routed-filled.kicad_pcb"   # the board, when none is named
```

A misspelt table or key stops the command.

## When a net stays open
For each open pad `route` gives the cause, the place (KiCad's page coordinates, mm), the calculation and what may help:

```
VCC: pad U9.G12 not reached (grid_too_coarse): the gap is wide enough by the rules, but too tight for this grid
  at (168.27, 81.28) bottom, pad U9.F11 (net /SLCTIN-) and pad U9.G11 (net GND) are 1.140 mm apart; a 0.5 mm track
  between them needs 0.254 + 0.5 + 0.254 = 1.008 mm (both gaps: net class 'Power')
  try: --cell 0.088 or finer, or --auto
```

| Cause | Meaning |
|---|---|
| `too_narrow` | Fixed parts of the board leave less room than the rules require |
| `crossing` | Something fixed blocks the way on both sides |
| `grid_too_coarse` | Wide enough by the rules, but not for this grid |
| `other_tracks` | Only tracks of other nets are in the way; each is named with its place |
| `free_now`, `search_limit` | There is a way: the net was tried too early, or the search gave up |

The tight places are on the way that breaks the rules least; there may be others. The advice is a hint and hasn't been tried
out.

**Finer grids:** `--auto` tries grids from 0.2 to 0.05 mm until every net is complete, and keeps the best. That takes some minutes
on a dense board. On Linux up to four grids run at once, as far as the free memory allows; `--jobs 1` runs them one by one,
with the same result. A grid whose process uses no processor time at all for 10 minutes is started again. One that is only
slow is never stopped.

**Negotiation:** with `--negotiate` nets may cross at first, and a crowded place costs more each round until only one net uses
it. It takes longer and often completes boards where routing one net at a time doesn't. `--auto` always does this.

**Other net orders:** nets are routed shortest first, and one that comes too late may find its way blocked. `--tries` routes
again in up to 8 other orders (`--tries N` for another number) while pads stay open. It keeps the one with the
fewest open pads, of equals the one with the shortest tracks and fewest vias and bends, and prints the options that repeat it
(`--order N`). It stops when nothing is open, or when only pads are left that fixed parts block, which no order
can reach. Each try takes about as long as the first run. It helps most without `--negotiate`; with `--auto` it runs on the best
grid.

**Tidying:** when the nets are done, each one is routed once more, as what forced it into a detour may be gone by then. Its lines
are then straightened: fewer bends, and ends that meet the pads at multiples of 45°. A change is only kept if every distance is
still kept, no pad comes loose, and a ground pour would not fall into more pieces. It makes a run longer, on a dense
board up to about twice as long. `--no-tidy` leaves it out.

**Room for ground along the edge:** a track close to the board's edge can leave a strip that is too thin for the ground pour.
`--edge-room` keeps tracks 2 mm off the outline, or as many mm as you give, where another way isn't much longer. A track still
runs there if it must. Cut-outs don't count. It changes which nets find a way first, so if a net stays open, try `--tries`.

**Thinner tracks:** `--neck NET=MM` lets a net you name be thinner where its full width doesn't fit. It keeps its full width
everywhere else, and the lengths left thin are printed. Tracks never get thinner without this option. Don't name mains or
high-current nets: a thin piece runs hotter, and nothing here checks that. The command warns when a piece stays thin on a net
or net class named with `--full-width`, on a `--poured` net, or on one whose own tracks are 1 mm or wider.

## Checking
`check` measures the distances **between nets**, on the board as it was saved:

| Distance | Measured from |
|---|---|
| Creepage, along the surface: round slots and cut-outs, over the board's edge and through openings to the other side | 0.01 mm |
| Clearance, through the air: over slots, and round the edge or through openings to the other side | 1 mm |
| Clearance between two pours | 0.01 mm |

KiCad's DRC judges the rest: add `--drc`, or run it yourself on the same board.

**One verdict on both:** `check BOARD --drc` also runs KiCad's DRC on the very board that is measured, with `--fill` on the
filled copy. It ends with 0 only when both find nothing wrong. That takes minutes on a big board. Any of these fails it:
- an error in KiCad's list, whether it is new or not
- a missing connection, whatever severity the project gives it
- a type of fault that KiCad may have stopped counting, which it does at some 199 of a kind

KiCad's warnings are listed and fail the run only with `--strict`; so does a type of fault the project ignores, if a new project
doesn't ignore it. Faults you excluded in KiCad and warnings on looks, such as silkscreen, are only counted. Footprints aren't
compared with their libraries, nor the board with its schematic. The creepage is measured here, as in [`route`](#routing).

**Fill the pours first.** `check` takes a pour as it was last filled and saved, and can't tell when a fill is older than the
board. Fill the board in KiCad (key B) and save it, or use `--fill`: it fills a temporary copy and measures that. Your board
file stays as it is.

**With teardrops, prefer `--fill`.** KiCad fits teardrops to the pour as it was before a fill, so after a change one fill can leave
some out, or old ones in (seen with KiCad 10's `kicad-cli`). `--fill`, `route` and `pour` fill until nothing changes any more. If
you fill the board yourself, do it twice.

**How exact:** a gap shown may be up to 0.02 mm smaller than the real one, never larger. A distance up to 0.005 mm short passes
as rounding. The command prints this, with the pollution degree and the slot width it used.

**Every place:** all places that are too close are listed, not only the nearest one of two nets. Tracks side by side are one
place, however long they are, and so are two places that hardly part. A slot can count twice, once for each of its ends. Two
nets that come too close in the same spot along the surface and through the air are listed once for each.

**Two nets only:** `check BOARD LINE GND` says how near these two come along the surface and through the air, where, and what is
required. It looks 30 mm far, or twice the distance required if that is more, and also measures nets that no rule is about. A
part of the name is enough if only one net ends so. It ends with 1 if the two are too close, but a 0 says nothing of the rest of
the board.

**A record of the distances:** `--distances FILE.md` writes, for every two net classes that a rule requires a distance between, the
nearest place, also where it is far enough. The file has the date, the versions, a fingerprint of the board, the warnings, the
net classes with their nets and the rules word for word, and says what wasn't looked at. Places more than twice as far apart
as required are given as "more than". It takes several times as long as a plain `check`. The file is a record of what was measured, no
approval.

**Parts or tracks?** A place that is as close without tracks, vias and pours is marked "also without tracks and pours". Only
moving or changing a part helps there.

## Results
**Exit codes:**

| Code | `route` | `pour` | `check` |
|---|---|---|---|
| 0 | Every net is complete and nothing new is too close | Every pad of the net is joined and nothing new is wrong | Nothing is too close |
| 1 | Anything else, also a board that can't be judged | A pad isn't joined, or something new is wrong | Something is too close, or KiCad's DRC finds a fault (`--drc`) |
| 2 | A fault of the tool itself, or a file that can't be written | The same, or the board can't be judged | The same, or the board can't be judged |

- **With `--strict`** all three end with 1 on a warning too.
- **Ctrl-C** ends any command with 130. A wrong option mostly gives 2, with some options of `route` 1.
- `rules` and `demo` end with 0 when they are done, `report` when the report is written.
- `route` lists places that were too close before routing as `NOT NEW`; run `check` for a verdict on the whole board. With
  `route --no-drc` the last checks are left out, so 0 says less.

**`--json FILE`** writes the result for other programs, with a line per field, net and gap:

| Field | Meaning |
|---|---|
| `ok`, `failed` | The verdict, and why it isn't ok: see below |
| `stopped` | Only when the run ended without a verdict: why, such as a board that can't be judged, a wrong option or Ctrl-C. A run that is killed, or can't write the file, leaves none |
| `warnings` | Every warning of the run, as text |
| `input_id` | Fingerprint of the board with its `.kicad_pro` and `.kicad_dru`. If it differs, the report is about another version |
| `measuring` | Pollution degree, slot width, board thickness and how exact. In `route` and `pour`: under `distances` |
| `gaps`, `too_close` | `check`: the places, accepted ones among them, and how many are too close: see below |
| `distances` | `route` and `pour`: the safety distances of the filled board. Here `too_close` is the list of places itself, each as an entry of `gaps` |
| `left_to_pour` | `route`: the nets not routed because a pour or their own zones carry them. `not_joined_by_pour` under `distances`: per net, the places the filled copper doesn't reach (`at`, `x_mm`, `y_mm`) |
| `only_pair` | `check BOARD NET NET`: the two nets. `creepage` and `clearance` then hold what is required (`needed_mm`, the most if it differs with the kind of copper: `needed_differs`), how far was looked (`searched_mm`) and the `nearest` place, or `null` |
| `nearest` | `check --distances`: per two net classes and distance required, the nearest place, or `more_than_mm`. Own pads that a part's rule accepts are only under `gaps` |
| `drc` | `check --drc`: how many `errors` (missing connections among them), `warnings`, `cosmetic` and `excluded` ones; the types under `not_all_counted` and `ignored`; and per error or warning under `faults` its `type`, `severity`, `text`, `x_mm`, `y_mm` |
| `net_classes`, `pairs` | `rules`: the nets of each class; what is required between two nets, and by which rule |
| `zones`, `stitching_vias`, `spokes_turned` | `pour`: what was drawn, and per pad (`U1.3`) the new angle of its spokes in degrees. `zones_taken_off`: how many zones `--replace` or `--keep-outline` removed. `few_spokes`: the pads (`pad`, `x_mm`, `y_mm`) with fewer than four whole `spokes` on a `side`, and `why`, a cause for each missing one. `not_joined`: the places the filled copper doesn't reach (`at`, `x_mm`, `y_mm`) |
| `nets` | `route`: per net, complete or not, and `why`: `cause`, `spots` with `room_mm`, `needed_mm`, `missing_mm` and `rules`, `nets_in_way`, `advice`, `text` |

**`failed` holds these words:**

| Command | Words |
|---|---|
| `route` | `open_nets`, `exact_check`, `kicad_drc`, `not_joined`, `safety_distances` |
| `pour` | `kicad_drc`, `not_joined`, `safety_distances` |
| `check` | `too_close`, and with `--drc` also `kicad_drc` |
| all | `stopped`; with `--strict` also `warnings` |

**Each entry of `gaps`** has:
- the two nets, `net` and `other`; `needed_mm`, `gap_mm` and the `rule` that requires the distance
- `kind`: `creepage` or `clearance`; `where`: `top`, `bottom` or `round the edge`
- `accepted_part`: the part whose own rule accepts the place, else `null`
- `x_mm`, `y_mm`: where the two are nearest, in KiCad's page coordinates, as on the screen
- `path`: the way from `net` to `other`, bend by bend, each `[x, y, side]`; empty where they touch
- `without_tracks` (`check`): true where it is as close without tracks, vias and pours

`route` lists the places that were as close before routing, because of parts or tracks already drawn, as `too_close_before`.

`--json-brief` leaves out what is well. For `route` that is complete nets, whole planes and the `text` of the reasons, which
only repeats their fields; for `check` it is accepted gaps, the `path` of each gap and KiCad's warnings. The report then says
`"brief": true`, and `complete` and `routed`, or `accepted`, still count what was left out.

**`--picture FILE.svg`** draws the board with a number at every problem. The first 24 also get a close-up with the two nets
in colour, the measured way between them as a black line, the distance required as a circle, and the text of the screen; the
others get their number and text. Any browser opens the file.

**`--mark FILE.kicad_pcb`** (`check`, `route` and `pour`) writes a copy of the board to open in KiCad, with each problem marked and
numbered. Where a distance is required, a circle shows how large it is, and a line shows the measured way. The list of numbers with
the text of the screen stands right of the board.
- `check` marks what is too close or accepted, and with `--drc` KiCad's errors too. `route` and `pour` mark what is too close,
  KiCad's new errors and the pads that aren't joined; for a pad the router couldn't reach, the mark is at what is in the way.
- Not every failure has a place: the first line of the list says why the run failed, in the words of `failed` in the JSON report.
- The marks are on a user layer called `creepaware`, one that the board didn't use. Hide the layer to see the board without them.
- Fix the places in your own board, not in the copy: the next run writes the copy anew. Outside `out/` that needs `--overwrite`.
- The copy has your rules and net classes beside it. Parts whose 3D models lie in the project folder show none in another folder.

## In a KiCad jobset
A jobset makes all your outputs with one click. With `check` as one of its jobs, a board that fails gives no new Gerbers:

1. In KiCad's project window open or make a jobset, and add the job *Special: Execute Command*.
2. Give it this command, with your own path to `creepaware`:
   `python "/path/to/creepaware" check "${KIPRJMOD}/${PROJECTNAME}.kicad_pcb" --drc`
3. Choose that its output is recorded, and **don't** let it ignore a non-zero exit code.
4. Move it to the top of the list, and tick it for the destination that has the Gerbers.

- `python` must be the one that knows `pcbnew`: see [What you need](README.md#what-you-need).
- **If the check fails,** KiCad marks the job and the destination as failed and leaves its folder as it was. Files of an
  earlier run may still lie there.
- Fill the pours and save the board first: the jobs read the file. With `--fill` the check would measure other copper than
  the Gerbers have.
- `--json "${JOBSET_OUTPUT_WORK_PATH}/distances.json"` puts the report beside the Gerbers.
- For automatic checks: `kicad-cli jobset run --stop-on-error -f outputs.kicad_jobset my-board.kicad_pro` stops at the first
  failed job and doesn't end with 0.

Tried with KiCad 10's `kicad-cli` on Linux.

## Use from Python
The module `creepaware.api` is for other programs. Run them with KiCad's Python, with the folder that holds `creepaware/` on the
import path. Its docstring lists what you can rely on; every other module may change at any time. It never writes to your
board file. A board that can't be read or judged raises `BoardError`: never take that for a pass.

```python
from pathlib import Path
from creepaware import api

close = [g for g in api.distances(Path("my-board.kicad_pcb")) if not g.part]   # a filled board; [] is a pass
both = api.check_board(Path("my-board.kicad_pcb"))   # with KiCad's DRC, as check --drc: both.ok, both.gaps, both.kicad
```

## Limits
**A pass is no safety approval.** The limits that matter most: [what no command sees](#what-no-command-sees) and
[the distance check](#the-distance-check).

What can't be judged is no pass either. `route`, `pour` and `check` stop at a distance in the
rules that can't be read (`6,4mm`), a rule file KiCad ignores, or creepage rules that fit no two nets of the board. They also
stop at a board without any creepage rule; with `--no-creepage-rules`, `route` and `pour` go on, only warn, and may end with 0.

### What no command sees
- **a screw, washer or anything else in a hole or slot, though it bridges it.** Draw a rule area or ask for a larger distance
  round such holes.
- component bodies and dirt.

### Boards that are refused
- **Inner copper layers.** `--ignore-inner-layers` takes such a board as if those layers were empty: a via may then hit copper
  there, no distance to it is measured, and exit code 0 says nothing about them. The skipped layers are printed, and listed in
  the JSON as `layers_ignored`.
- More than one board in a file.
- A board of KiCad 5 or older, which holds the net classes itself. Open it in KiCad 10 and save it. The net classes of newer
  projects are read as KiCad 10 reads them.
- An arc track where half a circle or more lies on one side of its stored middle point. KiCad 10 plots another arc there than
  its DRC checks. KiCad's own arcs are never like that.
- A net whose name starts with `(no net`: that is how the tools call copper without a net.
- A line break or another control character in the name of a net, part, pad, zone, net class or rule.
- A plated board edge (board setup): the distance check stops, because that copper is in no drawing.

### The router
- It counts the way round slots, cut-outs, unplated holes and notches in the board's edge by the widths of the pollution
  degree, and always keeps the clearance through the air. A notch counts for at most 10 mm. All of them make it slower.
- It also counts the way to a net on the other side, over the board's edge or through a slot or hole of any width. It may keep
  more distance there than needed: it takes that way up to about 0.2 mm too short, gives no credit for another slot in between,
  and beside an outline with notches takes the straight line through the air, even where the board is in between.
- Dimensions and tables drawn on a copper layer count as the box round them; a text that runs out of its table cell isn't seen.
- Tracks keep off the widest part of countersunk, stepped and back-drilled holes, on both sides.
- Tracks keep off openings drawn in the solder mask (logos, artwork). An opening over pads of several nets, such as a solder
  jumper's, isn't seen; KiCad's DRC judges it at the end.
- A pad drawn by hand in several pieces counts as one piece, with the room between them filled.
- `physical_clearance` and `physical_hole_clearance` also hold within one net. The router heeds that only for a via in or beside a
  pad or another via, both ways: from its hole to their copper, and from their holes to its ring. KiCad's DRC checks the rest.

### The pour
- Two copper layers only, with no option to pass over inner ones: its vias would go through them.
- What a rule requires of zones alone (`A.Type == 'Zone'`) isn't known while it is drawn. The checks at the end judge it.
- Near slots, and where the way over the board's edge decides, its edge follows the grid and is less even. It keeps as much
  distance there as the router, now and then more than needed.
- It makes no vias in pads, such as those that cool a part through its middle pad.

### The distance check
- Clearance is what KiCad requires: the last rule that fits, else the net classes. A clearance set on a single pad, part or zone
  isn't looked at; KiCad's DRC judges those.
- A board with clearance rules but no creepage rule is refused. `route` takes it with `--no-creepage-rules`, or with `--no-drc`,
  and then measures no distances.
- KiCad 10's DRC compares two pours only where the boxes round them overlap, so it can miss pours that lie side by side too
  close. That happens when a rule was changed after filling. `check` measures all pours, but leaves out two pours without a net,
  which KiCad takes as one net.
- A creepage rule that requires more of a part's copper than of its nets stops the check. Under 1 mm it is only named, and KiCad's DRC
  judges it; `route` runs that before the pours are filled, so run it on the filled copy as well. Rules between the pads of one
  part (`memberOfFootprint` of the same part on both sides) are measured.
- `kicad-cli` doesn't fill a copper zone that belongs to a part. `check` refuses a board with such an empty zone; `route` and
  `check --fill` name it and measure without it.
- Countersunk, stepped and back-drilled holes are taken as straight. Through an unplated one, the way to the other side may be
  shorter than said; the check names them.
- A pad with an unplated hole counts as metal, even if it is no larger than the hole (KiCad's mounting holes).
- Copper past the board's edge or in a cut-out is taken as milled away.

### KiCad versions and computers
**KiCad 10** and its Python (3.11 or newer), nothing else. KiCad 11 doesn't work: it has no `pcbnew`. An older
KiCad gives a warning, not an error, and hasn't been tried.

**Boards of other KiCad versions:** copies are written in the format of the KiCad that runs. So KiCad 9 can't open the routed or
poured copy of its board; your own file stays as it was. KiCad 10 can't read a board saved by KiCad 11; the message says how to
make a copy that it can.

**Tested on Linux only** so far; elsewhere the commands say so. With a C compiler on Linux or macOS the slowest loops run in C
(`_internal/sigsearch.c`). Without one the routes are the same, only slower.

## What a version may change
The version is in `python creepaware --version` and in every `--json` report. While it starts with 0, a new middle number
(0.1 to 0.2) may change anything in this table, and [CHANGELOG.md](CHANGELOG.md) says what. A new last number (0.1.0 to 0.1.1)
only fixes faults or adds something.

| Part | Kept within a middle number |
|---|---|
| Commands and options | Their names and what they do. New ones may come |
| Exit codes | What each one means: see [Results](#results) |
| `--json` | Field names and meaning. New fields may come, so skip those you don't know. `format` goes up when a field changes its meaning or goes |
| `creepaware.toml` | Its tables and keys |
| `creepaware.api` in Python | The names in its `__all__` and the members its docstring lists: names, meaning, order of the parameters. New parameters come last, with a default |

**No promise,** in any version:
- The text on the screen and in a fault report: read `--json` instead.
- The exact tracks of a board: the same version makes the same ones on the same system, but a later one may route
  differently.
- The Python modules in `_internal/`: they are the tool's own parts, no library.
- That a pass stays a pass: a fix may find a place too close on a board that passed before. **Measure a board again after an
  update.**
