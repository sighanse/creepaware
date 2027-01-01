"""Read a KiCad board's net classes (.kicad_pro) and custom design rules (.kicad_dru) into one RuleBook.

Standard library only and project-neutral, so another project can copy it as it is.

What it answers, for two copper items A and B of different nets (KiCad's DRC model):
  - spacing(a, b): the copper gap they need, the larger of
      * the clearance as KiCad asks it: the last rule that fits decides, also where it asks less than an earlier one,
        and the net classes only where no rule fits; physical_clearance counts by itself, and
      * the largest creepage of every matching rule (on a bare board surface the shortest creepage path is the
        straight gap, so creepage is a gap too);
  - hole_gap(a, b): copper of b to the hole of a (hole_clearance, physical_hole_clearance), and hole_to_hole;
  - edge_gap(a): copper to the board edge (board setting and edge_clearance rules);
  - width(net) and via(net): the track width and via size a net routes with: its class values, raised to
    any matching track_width / via_diameter / hole_size minimum.

Rule conditions are KiCad expressions ("A.NetClass == 'Rail' && B.Type != 'Via'"). They are parsed by a small
recursive-descent parser here (never eval): ==, !=, <, <=, >, >=, &&, ||, !, parentheses, 'strings', numbers with
units, item properties (A.Net, A.NetName, A.NetClass, A.Type, A.Pad_Type, A.Hole_Size_X/Y) and the calls
A.memberOfFootprint('REF'), A.isPlated(), A.hasNetclass('X'), A.hasExactNetclass('X,Y'). Anything else (other
properties, other calls, bare functions) evaluates to "unknown", and a rule whose condition is unknown counts as
matching: unknown can only add spacing. A condition this parser can't read at all is unknown too, with a warning in
RuleBook.warnings naming the rule. Wildcards in patterns are KiCad's: * and ? only (wildcard_match), never [...];
the net patterns that give a net its class may be regular expressions too (net_pattern_match).

As KiCad 10 does it (compared with its DRC, tests/test_random_rules.py): == and != ignore upper and lower case and
take wildcards on the right side only; memberOfFootprint(), hasNetclass() and net patterns keep to the case.
"""
from __future__ import annotations

import contextlib
import itertools
import json
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import TypeAlias

from creepaware._internal.errors import BoardError

# ---------------------------------------------------------------------------------------------------- items


@dataclass(frozen=True, slots=True)
class Item:
    """The properties of one copper item that rule conditions may ask about.

    kind: KiCad's A.Type ("Pad", "Track", "Via", "Zone"); pad_type: A.Pad_Type ("Through-hole",
    "SMD", "NPTH, mechanical"), "" when unknown; hole: a pad's drill (x, y) in mm, (0, 0) without one (to KiCad no
    other item has it). None in plated or hole means unknown: a condition that asks for it is unknown too, and its rule
    applies. Only a through-hole pad and a via are plated to KiCad, so for other copper plated isn't asked. A "Graphic"
    without a net may be a shape or a text.
    """

    net: str
    kind: str = "Track"
    ref: str = ""
    plated: bool | None = True
    pad_type: str = ""
    hole: tuple[float, float] | None = (0.0, 0.0)


# ------------------------------------------------------------------------------------- condition expressions

Tri = bool | None   # three-valued logic: None = unknown
_TOKEN = re.compile(r"""\s*(?:(?P<op>&&|\|\||==|!=|<=|>=|<|>|!|\(|\)|,)|'(?P<str>[^']*)'|"(?P<dstr>[^"]*)"|"""
                    r"""(?P<num>-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)(?P<unit>mm|mil|in)?|(?P<name>[A-Za-z_][\w.]*))""")
_UNIT_MM = {"mm": 1.0, "mil": 0.0254, "in": 25.4, None: 1.0}


MAX_CONDITION = 4000   # characters; real KiCad conditions are a line or two
_CMP = ("==", "!=", "<", "<=", ">", ">=")
# Constraint values read as lengths (mm); the rest (skew in ps, angles, counts...) don't concern routing.
LENGTH_KEYS = frozenset({"clearance", "creepage", "hole_clearance", "physical_hole_clearance", "hole_to_hole",
                         "edge_clearance", "physical_clearance", "track_width", "via_diameter", "hole_size",
                         "annular_width"})
RELIEF_KEYS = {"thermal_relief_gap": "min", "thermal_spoke_width": "opt"}   # and the value KiCad draws with


def wildcard_match(name: str, pattern: str) -> bool:
    """Return whether name matches a KiCad wildcard pattern: * any run, ? one character, all else literal.

    fnmatch would read [...] as a character class, so a net "D[0]" would not match its own name.
    """
    return _wildcard(pattern).fullmatch(name) is not None


@cache
def _wildcard(pattern: str) -> re.Pattern[str]:
    """Return the compiled regex of a KiCad wildcard pattern (cached: a board has few patterns).

    Each run between two stars is matched at its first place and kept (an atomic group, as fnmatch does it): with
    plain ".*" a pattern of many stars backtracks exponentially, so a hostile rule file could hang the reader.
    """
    first, *rest = ("".join("." if ch == "?" else re.escape(ch) for ch in part) for part in pattern.split("*"))
    if rest:
        *middle, last = rest
        first += "".join(f"(?>.*?{part})" for part in middle if part) + ".*" + last
    return re.compile(first, re.DOTALL)


_QUANTIFIER = re.compile(r"[*+?]|\{\d")
_SLOW_GROUP = re.compile(r"[*+?|}][^()]*\)(?:[*+?]|\{\d)|\)\)+(?:[*+?]|\{\d)")   # a repeat round a repeat or a choice
LISTED_NETS = 3   # before this version of its net settings (KiCad 7) a project lists the nets in each class
# A text in a KiCad file. One without its closing quote goes on to the file's end: looking on for an end from each
# later quote would take hours on a hostile file.
QUOTED = r'"(?:[^"\\]|\\[\s\S])*+"?'
_QUOTED = re.compile(QUOTED)
_BREAK = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
MAX_REPEATS = 4   # in one net pattern: each may multiply the time by the length of the name
MAX_STEPS = 2e9   # that product at most, some 0.2 s: 4 repeats and a name of 211 letters


def need_one_line(what: str, names: Iterable[object]) -> None:
    """Raise ValueError for a name with a line break or another control character in it.

    Printed, it would make a line of its own, which could say anything: also that a board passes.
    """
    for name in names:
        if _BREAK.search(str(name)):
            raise ValueError(f"a {what} with a control character in its name: {str(name)[:80]!r}")


def net_pattern_match(net: str, pattern: str) -> bool:
    """Return whether a net class pattern covers net: as a wildcard, or as a regular expression for the whole name.

    Raise BoardError when finding out could take minutes.
    """
    if wildcard_match(net, pattern):
        return True
    regex = _net_regex(pattern)
    if regex is None:
        return False
    if float(len(net)) ** len(_QUANTIFIER.findall(pattern)) > MAX_STEPS:
        raise BoardError(f"net class pattern {pattern!r} is too complex for a net name of {len(net)} letters: "
                         f"{net[:40]!r}...")
    return regex.fullmatch(net) is not None


@cache
def _net_regex(pattern: str) -> re.Pattern[str] | None:
    """Return a net pattern as a regular expression; None when it isn't one, or is only a wildcard pattern.

    Raise ValueError for one that could take minutes to match (a hostile project file could hang the reader).
    """
    if not set(pattern) & set(".*+?()[]{}|^$\\"):
        return None
    if len(_QUANTIFIER.findall(pattern)) > MAX_REPEATS or _SLOW_GROUP.search(pattern):
        if not set(pattern) & set("+()[]{}|^$\\"):   # many stars and dots: meant as a wildcard pattern
            return None
        raise ValueError(f"net class pattern {pattern!r} is too complex to judge")
    try:
        return re.compile(pattern)
    except (re.error, OverflowError):   # "*+MID" is a wildcard pattern and no regular expression
        return None


def tokenize(text: str) -> list[tuple[str, str]]:
    """Return the (kind, value) tokens of a rule condition; raise ValueError on anything else."""
    out: list[tuple[str, str]] = []
    pos = 0
    text = text.rstrip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise ValueError(f"bad condition near {text[pos:pos + 20]!r}")
        pos = m.end()
        if m["op"]:
            out.append(("op", m["op"]))
        elif m["str"] is not None or m["dstr"] is not None:
            out.append(("str", m["str"] if m["str"] is not None else m["dstr"]))
        elif m["num"]:
            out.append(("num", str(float(m["num"]) * _UNIT_MM[m["unit"]])))
        else:
            out.append(("name", m["name"]))
    return out


# Parsed expression nodes are tuples tagged by their first item: and / or (a list of nodes), not (one node),
# cmp (operator, left, right), lit (a value), prop (side A or B, property name), call (side, name, arguments).
Node = tuple[object, ...]


class _Parser:
    """Recursive-descent parser for KiCad rule conditions (the subset in the module docstring)."""

    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.toks = tokens
        self.i = 0
        self.bare_or = False   # the && chain being read has a || of its own, not in parentheses
        self.mixed = False     # some && chain has

    def peek(self) -> tuple[str, str] | None:
        """Return the next token without consuming it."""
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self, value: str | None = None) -> tuple[str, str]:
        """Consume and return the next token, which must equal value when one is given."""
        tok = self.peek()
        if tok is None or (value is not None and tok != ("op", value)):
            raise ValueError(f"expected {value or 'a token'}, got {tok}")
        self.i += 1
        return tok

    def parse(self) -> Node:
        """Return the whole expression; raise ValueError on trailing tokens."""
        node = self.and_()
        if self.peek() is not None:
            raise ValueError(f"unexpected {self.peek()}")
        return node

    def and_(self) -> Node:
        """Parse a && chain. KiCad ranks || above &&, the other way round than C: a && b || c is a && (b || c)."""
        parts = [self.or_()]
        while self.peek() == ("op", "&&"):
            self.take()
            parts.append(self.or_())
        self.mixed = self.mixed or (len(parts) > 1 and self.bare_or)
        self.bare_or = False   # this chain is judged; it may stand in parentheses inside another
        return parts[0] if len(parts) == 1 else ("and", parts)

    def or_(self) -> Node:
        """Parse a || chain."""
        outer, parts = self.bare_or, [self.unary()]
        while self.peek() == ("op", "||"):
            self.take()
            parts.append(self.unary())
        self.bare_or = outer or len(parts) > 1
        return parts[0] if len(parts) == 1 else ("or", parts)

    def unary(self) -> Node:
        """Parse a negation or a comparison."""
        if self.peek() == ("op", "!"):
            self.take()
            inner = self.unary_operand()
            if (tok := self.peek()) is not None and tok[0] == "op" and tok[1] in _CMP:
                self.take()   # !A.Type == 'Via' is (!A.Type) == 'Via' to KiCad, which nobody means: unknown
                self.operand()
                return ("lit", None)
            return ("not", inner)
        left = self.operand()
        tok = self.peek()
        if tok is not None and tok[0] == "op" and tok[1] in _CMP:
            self.take()
            return ("cmp", tok[1], left, self.operand())
        return left

    def unary_operand(self) -> Node:
        """Parse what a ! negates: an operand, or another negation."""
        if self.peek() == ("op", "!"):
            self.take()
            return ("not", self.unary_operand())
        return self.operand()

    def operand(self) -> Node:
        """Parse a literal, a parenthesised expression, a property or a call."""
        kind, value = self.take()
        if (kind, value) == ("op", "("):
            around, self.bare_or = self.bare_or, False
            node = self.and_()
            self.bare_or = around
            self.take(")")
            return node
        if kind == "str":
            return ("lit", value)
        if kind == "num":
            return ("lit", float(value))
        if kind != "name":
            raise ValueError(f"unexpected {value!r}")
        side, _, name = value.partition(".")
        args = self.arguments() if self.peek() == ("op", "(") else None
        if side not in ("A", "B") or not name:
            return ("lit", None)   # a bare name or function (existsOnLayer('F.Cu'), ...): unknown value
        return ("prop", side, name) if args is None else ("call", side, name, args)

    def arguments(self) -> list[Node]:
        """Parse a call's parenthesised, comma-separated arguments."""
        self.take("(")
        args: list[Node] = []
        while self.peek() != ("op", ")"):
            args.append(self.and_())
            if self.peek() == ("op", ","):
                self.take()
            elif self.peek() != ("op", ")"):
                raise ValueError(f"expected , or ) in arguments, got {self.peek()}")
        self.take(")")
        return args


def parse_condition(text: str) -> Node:
    """Return the parsed condition; raise ValueError on syntax this parser does not know."""
    return _parsed(text)[0]


def mixes_and_or(text: str) -> bool:
    """Return whether a condition has && and || side by side without parentheses, which KiCad reads || first."""
    return _parsed(text)[1]


@cache
def _parsed(text: str) -> tuple[Node, bool]:
    """Return a condition as parse_condition() does, and whether it mixes && and ||."""
    if len(text) > MAX_CONDITION:
        raise ValueError(f"condition longer than {MAX_CONDITION} characters")
    parser = _Parser(tokenize(text))
    try:
        return parser.parse(), parser.mixed
    except RecursionError:   # absurd nesting: a hostile or broken rule file, not a real condition
        raise ValueError("condition nested too deeply") from None


class ClassList(tuple[str, ...]):
    """The net classes a net belongs to, in priority order, as a condition sees them.

    KiCad 10 gives every net the Default class as well as its own (pcbnew reports GND as "GND,Default"), and a
    condition A.NetClass == 'X' is true when X is any of them: a rule for "Default" nets also covers GND, Rail
    and the rest (checked against KiCad's DRC 2026-12-21). The string may be a wildcard pattern, or the whole
    comma list ("HV,Default"). Written the other way round, 'X' == A.NetClass, only the whole list counts.
    """

    __slots__ = ()

    def matches(self, text: str) -> Tri:
        """Return whether text names one of the classes or all of them as a comma list (wildcards allowed)."""
        return any(_str_equal(c, text) for c in (*self, ",".join(self))) or self._reordered(text)

    def is_exactly(self, text: str, any_case: bool = False) -> Tri:
        """Return whether text is the whole comma list; any_case: in upper or lower case."""
        whole = ",".join(self)
        return whole == text or (any_case and whole.casefold() == text.casefold()) or self._reordered(text)

    def _reordered(self, text: str) -> Tri:
        """Return None (unknown) when text lists the same classes in another order, else False.

        KiCad says no to another order, but its order isn't certain here when classes have no priority.
        """
        named = [t.strip().casefold() for t in text.split(",")]
        own = [c.casefold() for c in self]
        return None if named != own and sorted(named) == sorted(own) else False


class DrawnClasses(ClassList):
    """The classes of copper drawn without a net: a shape or a text, and KiCad reads the two differently.

    A shape is in Default, but its class equals no other item's (A.NetClass != B.NetClass is true). A text has no net
    or class at all: neither == nor != is true of them. So where a shape fits, _compare and _call say unknown.
    """

    __slots__ = ()


class DrawnType(str):
    """The A.Type of copper drawn without a net: one of DRAWN, unknown which."""

    __slots__ = ()


# KiCad's types for what is drawn on copper
DRAWN = ("Graphic", "Text", "Text Box", "Dimension", "Table", "Table Cell", "Barcode")


def _drawn(item: Item) -> bool:
    """Return whether item is copper drawn without a net."""
    return item.kind == "Graphic" and not item.net


def _classes(item: Item, rules: RuleBook) -> ClassList:
    """Return the net classes of an item as a condition sees them."""
    names = rules.net_classes(item.net)
    return DrawnClasses(names) if _drawn(item) else ClassList(names)


class NetName(str):
    """A net's name in a condition: two of them are compared letter by letter, a name with a text as KiCad does."""

    __slots__ = ()


class DrawnName(NetName):
    """The net name of copper drawn without a net (see DrawnClasses)."""

    __slots__ = ()


@dataclass(frozen=True, slots=True)
class NetCode:
    """The value of A.Net: a number in KiCad, so it is only ever equal to another item's, never to a name."""

    net: str
    drawn: bool = field(default=False, compare=False)   # of copper drawn without a net (see DrawnClasses)


class _Missing:
    """The value of a property the item doesn't have, as a track has no Hole_Size_X: neither == nor != to anything."""


_MISSING = _Missing()


def _prop(item: Item | None, name: str, rules: RuleBook) -> object:
    """Return the value of A.<name> / B.<name> for item, or None when unknown."""
    if item is None:
        return None
    match name.casefold():   # KiCad takes property names in any case
        case "net":
            return NetCode(item.net, _drawn(item))
        case "netname":
            return DrawnName() if _drawn(item) else NetName(item.net)
        case "netclass":
            return _classes(item, rules)
        case "type":
            return DrawnType(item.kind) if _drawn(item) else item.kind
        case "pad_type" | "hole_size_x" | "hole_size_y" if item.kind != "Pad":   # a via's drill is A.Hole
            return _MISSING
        case "pad_type":
            return item.pad_type or None
        case "hole_size_x":
            return item.hole and item.hole[0]
        case "hole_size_y":
            return item.hole and item.hole[1]
        case _:
            return None


def _call(item: Item | None, name: str, args: list[object], rules: RuleBook) -> Tri:
    """Return the value of A.<name>(args) for item, or None when unknown."""
    if item is None:
        return None
    match name, args:
        case "memberOfFootprint", [str(ref)] if ":" in ref and item.ref:   # 'Library:Part', which no item tells
            return None
        case "memberOfFootprint", [str(ref)]:
            return wildcard_match(item.ref, ref) if item.ref else False
        case "isPlated", []:
            holed = item.kind == "Via" or (item.kind == "Pad" and item.pad_type in {"", "Through-hole"})
            return item.plated if holed else False
        case "hasNetclass", [str(cls)]:
            fits = any(wildcard_match(own, cls) for own in rules.net_classes(item.net))
            return None if fits and _drawn(item) else fits
        case "hasExactNetclass", [str(names)]:
            exact = _classes(item, rules).is_exactly(names)
            return None if exact and _drawn(item) else exact
        case _:
            return None


def _compare(lv: object, rv: object, op: str) -> Tri:
    """Return lv op rv; None when either is unknown; a class set matches any of its classes.

    <, <=, >, >= compare numbers only (a length is in mm either side); anything else ordered is unknown.
    """
    if lv is None or rv is None:
        return None
    if op not in ("==", "!="):
        lv, rv = (0.0 if isinstance(v, _Missing) else v for v in (lv, rv))
        if not (isinstance(lv, float | int) and isinstance(rv, float | int)) or isinstance(lv, bool) \
                or isinstance(rv, bool):
            return None
        return {"<": lv < rv, "<=": lv <= rv, ">": lv > rv, ">=": lv >= rv}[op]
    eq = op == "=="
    if isinstance(lv, _Missing) or isinstance(rv, _Missing):
        return False
    same = _equal(lv, rv)
    if same is None or (same == eq and (_may_lack_net(lv) or _may_lack_net(rv))):
        return None
    return same == eq


def _may_lack_net(value: object) -> bool:
    """Return whether value is a net or class of copper drawn without a net, which a text doesn't have."""
    return isinstance(value, DrawnClasses | DrawnName) or (isinstance(value, NetCode) and value.drawn)


def _equal(lv: object, rv: object) -> Tri:
    """Return whether two known values are equal to KiCad; None when it can't be told."""
    match lv, rv:
        case (NetName(), NetName()) | (NetCode(), NetCode()):
            return lv == rv
        case (NetCode(), _) | (_, NetCode()):
            return None
        case ClassList(), ClassList():
            drawn = isinstance(lv, DrawnClasses) or isinstance(rv, DrawnClasses)
            return (None if drawn else True) if set(lv) == set(rv) else False
        case (DrawnType(), str(name)) | (str(name), DrawnType()):
            return None if any(_str_equal(kind, name) for kind in DRAWN) else False
        case ClassList(), str():   # A.NetClass == 'X': X (a pattern) is one of its classes
            return lv.matches(rv)
        case str(), ClassList():
            return rv.is_exactly(lv, any_case=True)
        case str(), str():
            return _str_equal(lv, rv)
        case _:
            return lv == rv


def _is_wild(text: str) -> bool:
    """Return whether text has a wildcard."""
    return "*" in text or "?" in text


def _str_equal(value: str, pattern: str) -> bool:
    """Return whether value == pattern in a condition: in any case, with wildcards in the right operand only."""
    value, pattern = value.casefold(), pattern.casefold()
    return value == pattern or (_is_wild(pattern) and wildcard_match(value, pattern))


Test: TypeAlias = Callable[[Item | None, Item | None, "RuleBook"], object]


def _junction(parts: list[Test], decisive: bool) -> Test:
    """Return && (decisive False) or || (decisive True) over parts, three-valued: None when it stays unknown."""
    def test(a: Item | None, b: Item | None, r: RuleBook) -> object:
        unknown = False
        for f in parts:   # the decisive value wins over unknown wherever it is
            v = f(a, b, r)
            if v is decisive:
                return decisive
            unknown = unknown or not isinstance(v, bool)
        return None if unknown else not decisive
    return test


def compile_condition(node: Node) -> Test:
    """Return a parsed condition as a function of items a (A) and b (B) and the rules: True, False, a value or None.

    Built once from the parsed tree as nested closures (never eval): the router asks the same few conditions
    millions of times, and a closure skips the tree walk and its pattern matching.
    """
    match node:
        case ("lit", value):
            return lambda _a, _b, _r: value
        case ("prop", side, str(name)):
            def prop(a: Item | None, b: Item | None, r: RuleBook) -> object:
                return _prop(a if side == "A" else b, name, r)
            return prop
        case ("call", side, str(name), list(args)):
            fargs = [compile_condition(x) for x in args]

            def call(a: Item | None, b: Item | None, r: RuleBook) -> object:
                return _call(a if side == "A" else b, name, [f(a, b, r) for f in fargs], r)
            return call
        case ("not", inner):
            f = compile_condition(inner)   # type: ignore[arg-type]

            def neg(a: Item | None, b: Item | None, r: RuleBook) -> object:
                v = f(a, b, r)
                return not v if isinstance(v, bool) else None
            return neg
        case ("cmp", op, left, right):
            fl, fr, o = compile_condition(left), compile_condition(right), str(op)   # type: ignore[arg-type]
            return lambda a, b, r: _compare(fl(a, b, r), fr(a, b, r), o)
        case ("and" | "or" as kind, list(parts)):
            return _junction([compile_condition(p) for p in parts], kind == "or")
        case _:
            raise ValueError(f"bad node {node!r}")


# ----------------------------------------------------------------------------------------------- s-expressions

SExp = str | list["SExp"]
_SEXP_TOKEN = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+))')


def parse_sexp(text: str) -> list[SExp]:
    """Return the top-level forms of an S-expression file (comment lines starting with # dropped)."""
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    stack: list[list[SExp]] = [[]]
    pos = 0
    while pos < len(text):
        m = _SEXP_TOKEN.match(text, pos)
        if not m:
            if text[pos:].strip():
                raise ValueError(f"bad S-expression near {text[pos:pos + 20]!r}")
            break
        pos = m.end()
        if m[1]:
            stack.append([])
        elif m[2]:
            if len(stack) == 1:
                raise ValueError("unbalanced ')'")
            done = stack.pop()
            stack[-1].append(done)
        elif m[3] is not None:
            stack[-1].append(m[3].replace('\\"', '"').replace("\\\\", "\\"))
        elif m[4]:
            stack[-1].append(m[4])
    if len(stack) != 1:
        raise ValueError("unbalanced '('")
    return stack[0]


MOST_LENGTH = 1000.0   # mm: a rule asking more is a slip, and KiCad's own numbers end at 2147 mm


def _mm(text: str) -> float:
    """Return a KiCad length ("0.25mm", "10 mil", "0.25") in mm."""
    m = re.fullmatch(r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*(mm|mil|in)?", text)
    if not m:
        raise ValueError(f"bad length {text!r}")
    v = float(m[1]) * _UNIT_MM[m[2]]
    if not abs(v) <= MOST_LENGTH:   # "1e999" too: it would only fail later, in the router's grid
        raise ValueError(f"length {text!r} is over {MOST_LENGTH:g} mm")
    return v


# ---------------------------------------------------------------------------------------------------- rules


@dataclass(frozen=True, slots=True)
class Rule:
    """One custom rule: name, layer clause (None = all), parsed condition (None = always) and min values."""

    name: str
    layer: str | None
    condition: Node | None
    mins: dict[str, float]
    air: dict[str, float] = field(default_factory=dict)   # clearance and physical_clearance, each by itself
    relief: dict[str, float] = field(default_factory=dict)   # RELIEF_KEYS: how pads are joined to pours
    test: Test | None = field(init=False, repr=False, compare=False)   # condition compiled, for matching()

    def __post_init__(self) -> None:
        """Compile the condition once."""
        object.__setattr__(self, "test", None if self.condition is None else compile_condition(self.condition))


COPPER_LAYERS = ("F.Cu", "B.Cu")
_ALL_COPPER = (*COPPER_LAYERS, *(f"In{n}.Cu" for n in range(1, 31)))


def _names_a_layer(clause: str) -> bool:
    """Return False for a layer clause with a name the board gives a layer ("Top"): the rule file doesn't tell which."""
    return clause in {"outer", "inner"} or "." in clause or any(wildcard_match(name, clause) for name in _ALL_COPPER)


def _layer_applies(clause: str | None, layer: str | None) -> bool:
    """Return whether a rule's layer clause covers a copper layer (None: any layer, or the item's layers)."""
    if clause is None or layer is None or not _names_a_layer(clause):
        return True
    if clause == "outer":
        return layer in COPPER_LAYERS
    if clause == "inner":
        return layer not in COPPER_LAYERS
    return wildcard_match(layer, clause)


@dataclass
class NetClass:
    """A net class's routing values (mm); left_out: the fields the project leaves to a net's other classes."""

    name: str
    clearance: float = 0.2
    track_width: float = 0.25
    via_diameter: float = 0.6
    via_drill: float = 0.3
    left_out: frozenset[str] = field(default=frozenset(), kw_only=True)


@dataclass
class RuleBook:
    """Net classes, netclass patterns, board constraints and custom rules of one board."""

    classes: dict[str, NetClass]
    patterns: list[tuple[str, str]] = field(default_factory=list)     # (pattern, class)
    assignments: dict[str, tuple[str, ...]] = field(default_factory=dict)   # net -> classes (explicit)
    priority: dict[str, int] = field(default_factory=dict)            # class -> priority, the lowest first
    rules: list[Rule] = field(default_factory=list)
    edge_clearance: float = 0.5
    hole_clearance: float = 0.25
    hole_to_hole: float = 0.25
    mask_gap: float = 0.0            # from a solder mask opening to copper of another net
    least: NetClass = field(default_factory=lambda: NetClass("board minimums", 0.0, 0.0, 0.0, 0.0))
    least_ring: float = 0.0
    warnings: list[str] = field(default_factory=list)                 # rule-file trouble, read as conservatively
    edge_plating: bool = False       # the board's edge is said to be plated: copper no drawing shows
    _all: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)   # net -> all its classes
    _words: list[str] | None = field(default=None, repr=False)            # string literals in the conditions
    _alias: dict[str, str] = field(default_factory=dict, repr=False)      # net -> alias()
    _seen: dict[tuple[object, ...], str] = field(default_factory=dict, repr=False)   # what the rules see -> net
    _matched: dict[tuple[Item | None, Item | None, str | None], tuple[Rule, ...]] = field(
        default_factory=dict, repr=False)   # matching()'s answers

    def footprint_patterns(self) -> set[str]:
        """Return the reference patterns any rule condition tests with memberOfFootprint()."""
        return {ref for rule in self.rules for ref in _footprints(rule.condition)}

    def names_part(self, ref: str, creepage: bool = False) -> bool:
        """Return whether a rule (creepage: a creepage rule) may single out the part called ref.

        A pattern with a colon names a part of a library ('Library:Part'), which may be any part here.
        """
        return any(":" in p or wildcard_match(ref, p)
                   for p in (self.creepage_footprints() if creepage else self.footprint_patterns()))

    def alias(self, net: str) -> str:
        """Return the first net asked about that no rule can tell from net: same classes, same names matched.

        Conditions see a net only through its classes, the names and patterns written in them and whether two
        items share a net, so an answer for one net holds for its alias (the caller keeps "same net" apart).
        No net ("") is never shared: rules read copper drawn without one in their own way (see DrawnClasses).
        """
        if net not in self._alias:
            if self._words is None:
                self._words = sorted({w for rule in self.rules for w in _literals(rule.condition)})
            sees = (self.net_classes(net), tuple(w for w in self._words if _str_equal(net, w)))
            wild = net if any(c in net for c in "*?") else ""   # compared as a pattern itself: never shared
            self._alias[net] = self._seen.setdefault((*sees, wild, bool(net)), net)
        return self._alias[net]

    def net_classes(self, net: str) -> tuple[str, ...]:
        """Return every class net belongs to, by priority: assigned ones, matching patterns', then Default (KiCad 10).

        Classes of equal or no priority keep the order of the project file, assigned ones first.
        """
        if net not in self._all:
            own = list(self.assignments.get(net, ()))
            own += [cls for pattern, cls in self.patterns if net and net_pattern_match(net, pattern)]
            named = dict.fromkeys(c for c in own if c != "Default")
            self._all[net] = (*sorted(named, key=lambda c: self.priority.get(c, 0)), "Default")
        return self._all[net]

    def net_class(self, net: str) -> str:
        """Return the name of the first of the net's classes."""
        return self.net_classes(net)[0]

    def _size(self, net: str, name: str) -> float:
        """Return a size (a NetClass field) of net: from the first of its classes that sets it, as KiCad merges them."""
        for cls in self.net_classes(net):
            if cls in self.classes and name not in self.classes[cls].left_out:
                return float(getattr(self.classes[cls], name))
        return float(getattr(self.classes["Default"], name))

    def matching(self, a: Item | None, b: Item | None, layer: str | None = None) -> tuple[Rule, ...]:
        """Return the rules whose layer clause and condition (True or unknown) apply to a, b.

        Kept: one gap asks for several constraints of the same pair. Like the other answers kept here (net_class,
        alias), this holds while rules and classes stay as loaded: change them only before the first question.
        """
        key = (a, b, layer)
        if key not in self._matched:
            self._matched[key] = tuple(
                rule for rule in self.rules if _layer_applies(rule.layer, layer)
                and (rule.test is None or rule.test(a, b, self) is not False))
        return self._matched[key]

    def _max(self, keys: tuple[str, ...], a: Item | None, b: Item | None, layer: str | None) -> float:
        """Return the largest min value of keys over the rules matching (a, b), both ways round for a pair; 0 if none.

        A rule may name either item as A, so a pair is tried as (a, b) and (b, a); a single item only as A.
        """
        best = 0.0
        for x, y in ((a, b), (b, a)) if b is not None else ((a, None),):
            for rule in self.matching(x, y, layer):
                best = max([best, *(rule.mins[k] for k in keys if k in rule.mins)])
        return best

    def spacing(self, a: Item, b: Item, layer: str | None = None) -> float:
        """Return the copper gap (mm) between items of different nets: classes and rules, creepage included."""
        if a.net and a.net == b.net:
            return 0.0
        return max(self.clearance(a, b, layer), self.creepage(a, b, layer))

    def clearance(self, a: Item, b: Item, layer: str | None = None) -> float:
        """Return the gap through the air (mm) between items of different nets: spacing() without creepage."""
        return self._most_asked(a, b, layer)[0]

    def _most_asked(self, a: Item, b: Item, layer: str | None = None) -> tuple[float, str]:
        """Return asked_clearance() on a layer, or without one the larger of the outer layers'."""
        return max((self.asked_clearance(a, b, on) for on in ((layer,) if layer else COPPER_LAYERS)),
                   key=lambda asked: asked[0])

    def asked_clearance(self, a: Item, b: Item, layer: str) -> tuple[float, str]:
        """Return the clearance (mm) KiCad's DRC asks between two items on a copper layer, and what asks it.

        KiCad lets the last rule that fits decide, also where it asks less than another or than the net classes.
        A rule that may fit or not counts where it asks more.
        """
        if a.net and a.net == b.net:
            return 0.0, ""
        best, sure = self._last("clearance", a, b, layer)
        if not sure:
            best = max(best, *(self._class_clearance(net) for net in (a.net, b.net)),
                       (self.least.clearance, "the board's minimum clearance"), key=lambda x: x[0])
        return max(best, self._last("physical_clearance", a, b, layer)[0], key=lambda x: x[0])

    def _class_clearance(self, net: str) -> tuple[float, str]:
        """Return the clearance of the first of net's classes that sets one, and that class."""
        name = next((c for c in self.net_classes(net)
                     if c in self.classes and "clearance" not in self.classes[c].left_out), "Default")
        return self.classes[name].clearance, f"net class '{name}'"

    def _last(self, kind: str, a: Item, b: Item, layer: str) -> tuple[tuple[float, str], bool]:
        """Return (mm, rule) of the last rule with a kind of clearance that fits; False with it: none surely does."""
        best = 0.0, ""
        for rule in reversed(self.rules):
            if kind not in rule.air or not _layer_applies(rule.layer, layer):
                continue
            fits = [True] if rule.test is None else [rule.test(a, b, self), rule.test(b, a, self)]
            if True not in fits and None not in fits:
                continue
            best = max(best, (rule.air[kind], rule.name), key=lambda x: x[0])
            if True in fits and (rule.layer is None or _names_a_layer(rule.layer)):
                return best, True
        return best, False

    def relief(self, kind: str, pad: Item, zone: Item, layer: str) -> float | None:
        """Return the size (mm) the last rule that surely fits gives one of RELIEF_KEYS, None when none does."""
        for rule in reversed(self.rules):
            if kind in rule.relief and _layer_applies(rule.layer, layer) and (
                    rule.test is None or True in (rule.test(pad, zone, self), rule.test(zone, pad, self))):
                return rule.relief[kind]
        return None

    def spacing_source(self, a: Item, b: Item) -> str:
        """Return what sets spacing(a, b): the custom rule, the net class or the board's own minimum, by name."""
        creepage = self.creepage(a, b)
        if creepage >= self.clearance(a, b) and creepage > 0:
            return next(f"creepage rule '{rule.name}'" for x, y in ((a, b), (b, a)) for rule in self.matching(x, y)
                        if rule.mins.get("creepage") == creepage)
        return self.clearance_source(a, b)

    def clearance_source(self, a: Item, b: Item, layer: str | None = None) -> str:
        """Return what sets clearance(a, b): "clearance rule 'X'", "net class 'X'" or the board's own minimum."""
        source = self._most_asked(a, b, layer)[1]
        return f"clearance rule '{source}'" if any(rule.name == source for rule in self.rules) else source

    def creepage(self, a: Item, b: Item, layer: str | None = None) -> float:
        """Return the way along the surface (mm) the creepage rules ask between two items; 0: no such rule."""
        return self._max(("creepage",), a, b, layer)

    def creepage_footprints(self) -> set[str]:
        """Return the reference patterns the conditions of creepage rules name."""
        return {ref for rule in self.rules if "creepage" in rule.mins for ref in _footprints(rule.condition)}

    def own_pad_creepage(self) -> dict[str, float]:
        """Return {reference: mm} for the parts a rule lets keep another creepage between their own pads.

        Such a rule's condition is A.memberOfFootprint('X') && B.memberOfFootprint('X'), for one part X on all layers.
        KiCad lets the last matching rule win, so one followed by a creepage rule for anything else doesn't count.
        """
        out: dict[str, float] = {}
        for rule in self.rules:
            if "creepage" not in rule.mins:
                continue
            match rule.condition:
                case ("and", [("call", side, "memberOfFootprint", [("lit", str(ref))]),
                              ("call", other, "memberOfFootprint", [("lit", str(same))])] ) if (
                        {side, other} == {"A", "B"} and ref == same and not set(ref) & set("*?") and not rule.layer):
                    out[ref] = rule.mins["creepage"]
                case _:
                    out.clear()
        return out

    def hole_gap(self, hole_owner: Item, other: Item, layer: str | None = None) -> float:
        """Return the gap (mm) from the hole of hole_owner to other's copper, of another net."""
        return max(self.hole_clearance,
                   self._max(("hole_clearance", "physical_hole_clearance"), hole_owner, other, layer))

    def physical_hole_gap(self, hole_owner: Item, other: Item, layer: str | None = None) -> float:
        """Return the gap (mm) from hole_owner's hole to other's copper, whatever the nets (0: no rule).

        KiCad's physical_hole_clearance; unlike hole_clearance it applies within one net too.
        """
        return self._max(("physical_hole_clearance",), hole_owner, other, layer)

    def hole_hole(self, a: Item, b: Item) -> float:
        """Return the gap (mm) between the holes of a and b (hole_to_hole)."""
        return max(self.hole_to_hole, self._max(("hole_to_hole",), a, b, None))

    def edge_gap(self, item: Item, layer: str | None = None) -> float:
        """Return the gap (mm) from item's copper to the board edge."""
        return max(self.edge_clearance, self._max(("edge_clearance",), item, None, layer))

    def min_width(self, net: str, layer: str | None = None) -> float:
        """Return the least width (mm) the board and the custom rules allow for a net's tracks (0 if none)."""
        return max(self.least.track_width, self._max(("track_width",), Item(net, "Track"), None, layer))

    def width(self, net: str, layer: str | None = None) -> float:
        """Return the track width (mm) a net routes with: its class width, raised to matching minimums."""
        return max(self._size(net, "track_width"), self.min_width(net, layer))

    def via(self, net: str) -> tuple[float, float]:
        """Return (diameter, drill) in mm of the vias of a net: class values, raised to matching minimums."""
        drill = self._size(net, "via_drill")
        via = Item(net, "Via")
        drill = max(drill, self.least.via_drill, self._max(("hole_size",), via, None, None))
        ring = max(self.least_ring, self._max(("annular_width",), via, None, None))
        diameter = max(self._size(net, "via_diameter"), self.least.via_diameter,
                       self._max(("via_diameter",), via, None, None))
        return max(diameter, drill + 2 * ring), drill


def _literals(node: object) -> Iterator[str]:
    """Yield every string literal in a parsed condition."""
    if isinstance(node, tuple) and node[:1] == ("lit",):
        if isinstance(node[1], str):
            yield node[1]
    elif isinstance(node, tuple | list):
        for part in node:
            yield from _literals(part)


def _footprints(node: object) -> Iterator[str]:
    """Yield every reference pattern a parsed condition tests with memberOfFootprint()."""
    if isinstance(node, tuple) and node[:1] == ("call",) and node[2] == "memberOfFootprint":
        yield from (a[1] for a in node[3] if isinstance(a, tuple) and a[0] == "lit" and isinstance(a[1], str))
    if isinstance(node, tuple | list):
        for part in node:
            yield from _footprints(part)


def _one(clause: list[SExp]) -> str:
    """Return the length of a (min ...) clause as one text: KiCad takes the unit after a space too (6.4 mm)."""
    words = [w for w in clause[1:] if isinstance(w, str)]
    if len(words) != len(clause) - 1 or not 1 <= len(words) <= 2:
        raise ValueError(f"bad length {' '.join(words)!r}")
    return " ".join(words)


def _relief(kind: str, values: list[SExp]) -> dict[str, float]:
    """Return {kind: mm} from a constraint of RELIEF_KEYS; one it can't read is left out: no distance hangs on it."""
    for value in values:
        if isinstance(value, list) and value[:1] == [RELIEF_KEYS[kind]]:
            with contextlib.suppress(ValueError):
                return {kind: _mm(_one(value))}
    return {}


def parse_rules(text: str, warnings: list[str] | None = None) -> list[Rule]:
    """Return the custom rules of a .kicad_dru file's text (constraint min values in mm).

    A condition this parser can't read makes the rule's condition unknown (the rule then always applies, the
    conservative reading) and adds a line to warnings. Raise ValueError for a least distance or size it can't read:
    left out, everything measured against it would pass.
    """
    warn = warnings if warnings is not None else []
    rules = []
    for form in parse_sexp(text):
        if not isinstance(form, list) or not form or form[0] != "rule" or len(form) < 2:
            continue
        name, layer, cond = str(form[1]), None, None
        mins: dict[str, float] = {}
        air: dict[str, float] = {}
        relief: dict[str, float] = {}
        for part in form[2:]:
            if not isinstance(part, list) or not part:
                continue
            match part:
                case ["layer", str(clause)]:
                    layer = clause
                case ["condition", str(text_)]:
                    try:
                        cond = parse_condition(text_)
                        if mixes_and_or(text_):
                            warn.append(f"rule {name!r}: && and || without parentheses: KiCad joins || first, so "
                                        "a && b || c is a && (b || c)")
                    except ValueError as e:
                        cond = ("lit", None)
                        warn.append(f"rule {name!r}: condition not understood ({e}); applied everywhere")
                case ["constraint", str(kind), *values] if kind in LENGTH_KEYS:
                    # between two nets it asks the same; within one net it is left to KiCad's DRC
                    key = "clearance" if kind == "physical_clearance" else kind
                    limits = {v[0]: v for v in values if isinstance(v, list) and v}
                    if not limits:
                        warn.append(f"rule {name!r}: {kind} is given no distance or size, so it requires nothing")
                    if "min" in limits:
                        try:
                            mins[key] = max(mins.get(key, 0.0), _mm(_one(limits["min"])))   # repeated: the larger
                            if key == "clearance":
                                air[kind] = _mm(_one(limits["min"]))
                        except ValueError as e:
                            raise ValueError(f"rule {name!r}: {kind} {e}") from None
                case ["constraint", str(kind), *values] if kind in RELIEF_KEYS:
                    relief |= _relief(kind, values)
                case _:
                    pass   # other clauses (severity, ...) don't concern routing
        rules.append(Rule(name, layer, cond, mins, air, relief))
    return rules


def load(pro: Path, dru: Path | None = None, board: Path | None = None) -> RuleBook:
    """Return the RuleBook of a board from its .kicad_pro (and .kicad_dru, and the board's own constraints).

    dru defaults to the .kicad_dru beside pro; board: the .kicad_pcb, read for its edge, hole and
    hole-to-hole constraints (KiCad keeps them in the board's setup, not the project). Raises ValueError, naming
    the file, for one that can't be read.
    """
    try:
        data = json.loads(pro.read_text(encoding="utf-8"))
        book = RuleBook(*_net_settings(data.get("net_settings") or {}))
        need_one_line("net class or pattern", [*book.classes, *itertools.chain(*book.patterns), *book.assignments,
                                               *itertools.chain(*book.assignments.values())])
        rules = ((data.get("board") or {}).get("design_settings") or {}).get("rules") or {}
        for key, attr in (("min_copper_edge_clearance", "edge_clearance"), ("min_hole_clearance", "hole_clearance"),
                          ("min_hole_to_hole", "hole_to_hole"), ("solder_mask_to_copper_clearance", "mask_gap")):
            if rules.get(key) is not None:
                setattr(book, attr, _length(rules[key], key))
        low = [_length(rules.get(key) or 0.0, key) for key in _LEAST]
        book.least, book.least_ring = NetClass("board minimums", *low[:4]), low[4]
    except (AttributeError, KeyError, TypeError, ValueError, IndexError, RecursionError, OverflowError,
            OSError) as e:
        raise ValueError(f"{pro.name}: settings not readable ({type(e).__name__}: {e})") from None
    given = {cls for _pattern, cls in book.patterns} | {cls for some in book.assignments.values() for cls in some}
    if unknown := sorted(given - book.classes.keys()):
        book.warnings.append(f"nets are given a net class the project doesn't define: {', '.join(unknown)}. A rule for "
                             "the class that was meant leaves them out")
    dru = dru or pro.with_suffix(".kicad_dru")
    if dru.exists():
        try:
            book.rules = parse_rules(_read(dru), book.warnings)
            need_one_line("rule", (r.name for r in book.rules))
        except ValueError as e:
            raise ValueError(f"{dru.name}: {e}") from None
    if board is not None and board.exists():
        text = _read(board)
        try:
            _board_setup(book, text)
        except ValueError as e:
            raise ValueError(f"{board.name}: {e}") from None
    return book


def _read(path: Path) -> str:
    """Return a KiCad file's text; raise ValueError naming the file when it is not UTF-8."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"{path.name} is not UTF-8 text ({e.reason} at byte {e.start})") from None


# the board's own minimums in a .kicad_pro: a floor for the NetClass fields, in their order, and for a via's ring
_LEAST = ("min_clearance", "min_track_width", "min_via_diameter", "min_through_hole_diameter", "min_via_annular_width")
_CLASS_FIELDS = ("clearance", "track_width", "via_diameter", "via_drill")


def _length(value: object, what: str) -> float:
    """Return a length (mm) of the project or board file as a float; raise ValueError unless it is a likely one."""
    v = float(value)   # type: ignore[arg-type]
    if not 0 <= v <= MOST_LENGTH:
        raise ValueError(f"{what} {value!r} is not a length from 0 to {MOST_LENGTH:g} mm")
    return v


Settings = tuple[dict[str, NetClass], list[tuple[str, str]], dict[str, tuple[str, ...]], dict[str, int]]


def _net_settings(ns: dict[str, object]) -> Settings:
    """Return (classes, patterns, assignments, priorities) from a .kicad_pro's net_settings.

    A class field left out or null takes the Default class's value (as in KiCad), never a fixed number.
    """
    raw = [c for c in ns.get("classes") or [] if isinstance(c, dict)]   # type: ignore[attr-defined]
    base = NetClass("Default")
    for c in raw:
        if c["name"] == "Default":
            base = NetClass("Default", *(_length(c[k], k) if c.get(k) is not None else getattr(base, k)
                                         for k in _CLASS_FIELDS))
    classes = {"Default": base}
    for c in raw:
        if c["name"] != "Default":
            classes[str(c["name"])] = NetClass(str(c["name"]), *(
                _length(c[k], k) if c.get(k) is not None else getattr(base, k) for k in _CLASS_FIELDS),
                left_out=frozenset(k for k in _CLASS_FIELDS if c.get(k) is None))
    priority = {str(c["name"]): int(c["priority"]) for c in raw if c.get("priority") is not None}
    patterns = [(str(p["pattern"]), str(p["netclass"])) for p in ns.get("netclass_patterns") or []]   # type: ignore[attr-defined]
    if int((ns.get("meta") or {}).get("version") or 0) < LISTED_NETS:   # type: ignore[attr-defined]
        patterns += [(str(net), str(c["name"])) for c in raw if c["name"] != "Default" for net in c.get("nets") or []]
    for pattern, _ in patterns:
        _net_regex(pattern)   # one too complex stops here, with the file's name
    assignments = {str(net): ((cls,) if isinstance(cls, str) else tuple(str(c) for c in cls))
                   for net, cls in (ns.get("netclass_assignments") or {}).items() if cls}   # type: ignore[attr-defined]
    return classes, patterns, assignments, priority


def _board_setup(book: RuleBook, text: str) -> None:
    """Raise book's board constraints to the values in a .kicad_pcb setup section (if present).

    Raises ValueError for a board of KiCad 5 or older: its net classes are in the board file, not in the project.
    """
    if "(net_class" in text and re.search(r"\(net_class\s", _QUOTED.sub('""', text)):
        raise ValueError("an old board that holds the net classes itself: open it in KiCad 10 and save it, so that "
                         "they come into the project")
    book.edge_plating = re.search(r"\(edge_plating\s+yes\)", text) is not None
    for key, attr in (("copper_edge_clearance", "edge_clearance"), ("min_hole_clearance", "hole_clearance"),
                      ("hole_to_hole_min", "hole_to_hole")):
        m = re.search(rf"\({key} (\d+(?:\.\d+)?)\)", text)
        if m:
            setattr(book, attr, max(getattr(book, attr), _length(m[1], key)))
