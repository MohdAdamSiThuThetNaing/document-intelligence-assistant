"""A small, safe Excel formula engine for recalculating workbooks.

Excel stores only the results of the last calculation, for the inputs saved in the file. To
answer "what if" questions (other scenarios, changed inputs) the formulas themselves are
recalculated here. Expressions are parsed into a tree (no `eval`), so a workbook cannot run code.

Supported: numbers, strings, TRUE/FALSE, cell references (A1, $A$1, Sheet!A1, 'My sheet'!A1),
ranges (A1:B5), + - * / ^ & % and comparisons, and the functions in FUNCTIONS. Anything else
raises Unsupported, and the cell is reported as not recalculable rather than guessed.
Blank cells count as 0 in arithmetic, as in Excel, and every blank input a formula reads is
recorded so the result can be flagged.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from openpyxl.utils import column_index_from_string, get_column_letter


class FormulaError(Exception):
    """The formula cannot be evaluated (syntax, unsupported function, circular reference)."""


class Unsupported(FormulaError):
    pass


_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<string>"(?:[^"]|"")*")
  | (?P<ref>(?:(?:'(?:[^']|'')+'|[A-Za-z_][\w.]*)!)?\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?)
  | (?P<func>[A-Za-z][A-Za-z0-9.]*(?=\())
  | (?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\.\d+)
  | (?P<bool>TRUE|FALSE)
  | (?P<op><=|>=|<>|[-+*/^&=<>%(),])
""", re.X)


def tokenize(formula: str) -> list[tuple[str, str]]:
    text = formula[1:] if formula.startswith("=") else formula
    tokens, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise FormulaError(f"Cannot read formula near: {text[pos:pos + 15]!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind != "ws":
            tokens.append((kind, m.group(kind)))
    return tokens


# --------------------------------------------------------------------------- parser (precedence climbing)

_BINARY = {"=": 1, "<>": 1, "<": 1, ">": 1, "<=": 1, ">=": 1, "&": 2, "+": 3, "-": 3, "*": 4, "/": 4, "^": 5}


class _Parser:
    def __init__(self, tokens):
        self.tokens, self.i = tokens, 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def take(self, value=None):
        tok = self.peek()
        if tok[0] is None or (value is not None and tok[1] != value):
            raise FormulaError(f"Expected {value or 'a value'}")
        self.i += 1
        return tok

    def parse(self):
        node = self.expr(0)
        if self.i != len(self.tokens):
            raise FormulaError(f"Unexpected {self.peek()[1]!r}")
        return node

    def expr(self, min_prec):
        left = self.unary()
        while True:
            kind, op = self.peek()
            if kind != "op" or op not in _BINARY or _BINARY[op] < min_prec:
                return left
            self.take()
            prec = _BINARY[op]
            right = self.expr(prec + (0 if op == "^" else 1))
            left = ("bin", op, left, right)

    def unary(self):
        kind, value = self.peek()
        if kind == "op" and value in "+-":
            self.take()
            node = self.unary()
            return ("neg", node) if value == "-" else node
        node = self.primary()
        while self.peek() == ("op", "%"):
            self.take()
            node = ("bin", "/", node, ("num", 100.0))
        return node

    def primary(self):
        kind, value = self.take()
        if kind == "number":
            return ("num", float(value))
        if kind == "string":
            return ("str", value[1:-1].replace('""', '"'))
        if kind == "bool":
            return ("bool", value == "TRUE")
        if kind == "ref":
            return ("ref", value)
        if kind == "func":
            self.take("(")
            args = []
            if self.peek() != ("op", ")"):
                args.append(self.expr(0))
                while self.peek() == ("op", ","):
                    self.take()
                    args.append(self.expr(0))
            self.take(")")
            return ("call", value.upper(), args)
        if (kind, value) == ("op", "("):
            node = self.expr(0)
            self.take(")")
            return node
        raise FormulaError(f"Unexpected {value!r}")


def parse(formula: str):
    return _Parser(tokenize(formula)).parse()


# --------------------------------------------------------------------------- references


def split_ref(ref: str, current_sheet: str) -> tuple[str, str]:
    if "!" in ref:
        sheet, cells = ref.rsplit("!", 1)
        sheet = sheet[1:-1].replace("''", "'") if sheet.startswith("'") else sheet
    else:
        sheet, cells = current_sheet, ref
    return sheet, cells.replace("$", "").upper()


def expand(cells: str) -> list[str]:
    if ":" not in cells:
        return [cells]
    a, b = cells.split(":")
    ca, ra = re.match(r"([A-Z]+)(\d+)", a).groups()
    cb, rb = re.match(r"([A-Z]+)(\d+)", b).groups()
    c1, c2 = sorted((column_index_from_string(ca), column_index_from_string(cb)))
    r1, r2 = sorted((int(ra), int(rb)))
    return [f"{get_column_letter(c)}{r}" for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]


def references(formula: str, current_sheet: str) -> list[tuple[str, str]]:
    """Every (sheet, cell) a formula reads."""
    out = []
    for kind, value in tokenize(formula):
        if kind == "ref":
            sheet, cells = split_ref(value, current_sheet)
            out.extend((sheet, c) for c in expand(cells))
    return out


# --------------------------------------------------------------------------- evaluation


def _num(value) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        raise FormulaError(f"#VALUE!: {value!r} is not a number") from None


def _flat(values):
    for v in values:
        if isinstance(v, list):
            yield from _flat(v)
        else:
            yield v


def _numbers(args):
    return [float(v) for v in _flat(args) if isinstance(v, (int, float)) and not isinstance(v, bool)]


def _choose(args):
    index = int(_num(args[0]))
    if not 1 <= index < len(args):
        raise FormulaError("#VALUE!: CHOOSE index out of range")
    return args[index]


def _round(args, fn=round):
    digits = int(_num(args[1])) if len(args) > 1 else 0
    factor = 10 ** digits
    return fn(_num(args[0]) * factor) / factor


FUNCTIONS = {
    "SUM": lambda a: sum(_numbers(a)),
    "AVERAGE": lambda a: (sum(n := _numbers(a)) / len(n)) if _numbers(a) else _raise("#DIV/0!"),
    "MIN": lambda a: min(_numbers(a), default=0.0),
    "MAX": lambda a: max(_numbers(a), default=0.0),
    "COUNT": lambda a: float(len(_numbers(a))),
    "COUNTA": lambda a: float(sum(1 for v in _flat(a) if v not in (None, ""))),
    "ABS": lambda a: abs(_num(a[0])),
    "ROUND": lambda a: _round(a),
    "ROUNDUP": lambda a: _round(a, lambda x: math.copysign(math.ceil(abs(x)), x)),
    "ROUNDDOWN": lambda a: _round(a, lambda x: math.copysign(math.floor(abs(x)), x)),
    "CHOOSE": _choose,
    "AND": lambda a: all(bool(_num(v)) for v in _flat(a)),
    "OR": lambda a: any(bool(_num(v)) for v in _flat(a)),
    "NOT": lambda a: not bool(_num(a[0])),
    "SUMPRODUCT": lambda a: sum(math.prod(_num(x) for x in col) for col in zip(*[list(_flat([r])) for r in a])),
}
LAZY = {"IF", "IFERROR"}  # arguments evaluated only when needed


def _raise(message):
    raise FormulaError(message)


@dataclass
class Workbook:
    """Cells per sheet: {sheet: {"B5": {"v": cached value, "f": "=..." or None}}}."""

    sheets: dict[str, dict[str, dict]]
    overrides: dict[tuple[str, str], object] = field(default_factory=dict)
    _cache: dict = field(default_factory=dict)
    _stack: set = field(default_factory=set)
    blanks_read: set = field(default_factory=set)

    @classmethod
    def from_structured(cls, structured: dict) -> Workbook:
        return cls({s["name"]: s["cells"] for s in structured["sheets"]})

    def with_inputs(self, overrides: dict[tuple[str, str], object]) -> Workbook:
        return Workbook(self.sheets, dict(overrides))

    def cell(self, sheet: str, coord: str) -> dict | None:
        if sheet not in self.sheets:
            raise FormulaError(f"#REF!: no sheet named {sheet!r}")
        return self.sheets[sheet].get(coord)

    def value(self, sheet: str, coord: str):
        key = (sheet, coord)
        if key in self.overrides:
            return self.overrides[key]
        if key in self._cache:
            return self._cache[key]
        cell = self.cell(sheet, coord)
        if cell is None or (cell.get("f") is None and cell.get("v") is None):
            self.blanks_read.add(key)
            return None
        if not cell.get("f"):
            return cell["v"]
        if key in self._stack:
            raise FormulaError(f"Circular reference at {sheet}!{coord}")
        self._stack.add(key)
        try:
            result = self._eval(parse(cell["f"]), sheet)
        finally:
            self._stack.discard(key)
        if isinstance(result, list):
            raise FormulaError("A range cannot be a cell's result")
        self._cache[key] = result
        return result

    def _eval(self, node, sheet):
        kind = node[0]
        if kind in ("num", "str", "bool"):
            return node[1]
        if kind == "ref":
            ref_sheet, cells = split_ref(node[1], sheet)
            coords = expand(cells)
            if len(coords) == 1:
                return self.value(ref_sheet, coords[0])
            return [self.value(ref_sheet, c) for c in coords]
        if kind == "neg":
            return -_num(self._eval(node[1], sheet))
        if kind == "bin":
            op, a, b = node[1], self._eval(node[2], sheet), self._eval(node[3], sheet)
            if op == "&":
                return f"{'' if a is None else a}{'' if b is None else b}"
            if op in ("=", "<>", "<", ">", "<=", ">="):
                x, y = (a, b) if isinstance(a, str) or isinstance(b, str) else (_num(a), _num(b))
                if op in ("<", ">", "<=", ">=") and type(x) is not type(y):
                    raise FormulaError("#VALUE!: cannot compare text with a number")
                return (x == y if op == "=" else x != y if op == "<>" else x < y if op == "<"
                        else x > y if op == ">" else x <= y if op == "<=" else x >= y)
            x, y = _num(a), _num(b)
            if op == "+":
                return x + y
            if op == "-":
                return x - y
            if op == "*":
                return x * y
            if op == "/":
                if y == 0:
                    raise FormulaError("#DIV/0!")
                return x / y
            try:
                return x ** y
            except (OverflowError, ZeroDivisionError, ValueError):
                raise FormulaError("#NUM!") from None
        if kind == "call":
            name, args = node[1], node[2]
            if name == "IF":
                condition = self._eval(args[0], sheet)
                branch = args[1] if bool(_num(condition) if not isinstance(condition, str) else condition) else (
                    args[2] if len(args) > 2 else ("bool", False))
                return self._eval(branch, sheet)
            if name == "IFERROR":
                try:
                    return self._eval(args[0], sheet)
                except FormulaError:
                    return self._eval(args[1], sheet)
            if name not in FUNCTIONS:
                raise Unsupported(f"Function {name} is not supported by the calculation engine")
            return FUNCTIONS[name]([self._eval(a, sheet) for a in args])
        raise FormulaError(f"Unknown expression {kind}")
