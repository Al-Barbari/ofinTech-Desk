"""The unit a KPI formula produces, derived from its parts, checked against the unit the KPI declares.

Every value has a dimension: a power of money and a power of time. Money held at a date (a stock) is money; money
over a period (a flow) is money per period. The rules then follow from arithmetic:

    receivables / SUMN(revenue, 3) * 91.25     stock / flow is a time; a time times a number is still a time: days
    SUMN(gross_profit, 3) / SUMN(revenue, 3)   money / money is a ratio: percent or ratio
    SUMN(net_profit, 12) / AVGBAL(equity)      flow / stock is a rate per period, shown as a percent or ratio
    cash + SUMN(revenue, 3)                    a balance added to a flow: refused
    SUMN(ocf, 3) + SUMN(icf, 12)               flows over different periods: refused

A number multiplied or divided is a plain number, so the checker cannot tell whether 91.25 means days in a quarter;
it checks that a formula is a time, not which length of time. A number added to, subtracted from or compared with
something takes its unit, so a cap, a target or an offset fits: ``MIN(runway, 24)``, ``dso - 30``. The unit ``number``
is free-form and not checked. Currency is out of scope.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .formula import Fn, Name, Num, Op
from .ledger import MEASURES

SHARES = {"top5_share"}  # kept with the flows in the ledger, but already a share of revenue

# Units a KPI may declare -> the (money, time) powers that fit it.
FITS: dict[str, set[tuple[int, int]]] = {
    "money": {(1, 0), (1, -1)},
    "days": {(0, 1)},
    "months": {(0, 1)},
    "percent": {(0, 0), (0, -1)},
    "ratio": {(0, 0), (0, -1)},
}
UNIT_WORDS = {"money": "money", "days": "days", "months": "months", "percent": "a percent", "ratio": "a ratio"}


@dataclass(frozen=True)
class Dim:
    money: int
    time: int
    period: int | None = None  # months a flow covers, when the formula makes it plain

    @property
    def powers(self) -> tuple[int, int]:
        return self.money, self.time


NUMBER = Dim(0, 0)
# The dimension a declared unit stands for; money is left out, since it may be a balance or a flow.
DECLARED = {"days": Dim(0, 1), "months": Dim(0, 1), "percent": NUMBER, "ratio": NUMBER}


class UnitMismatch(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def describe(d: Dim) -> str:
    words = {(1, 0): "money held at a date", (1, -1): "money over a period", (0, 1): "a time",
             (0, 0): "a ratio", (0, -1): "a rate per period"}
    return words.get(d.powers, f"money^{d.money} × time^{d.time}")


def show(node: Any) -> str:
    """The formula text of a parsed node, with only the brackets it needs."""
    if isinstance(node, Num):
        return f"{node.v:g}"
    if isinstance(node, Name):
        return node.n
    if isinstance(node, Fn):
        return f"{node.f}({', '.join(show(a) for a in node.args)})"
    if node.op == "-" and node.a == Num(0.0):
        return f"-{_wrap(node.b, node.op, right=True)}"
    return f"{_wrap(node.a, node.op)} {node.op} {_wrap(node.b, node.op, right=True)}"


def _wrap(child: Any, op: str, right: bool = False) -> str:
    text = show(child)
    if isinstance(child, Op) and not (child.op == "-" and child.a == Num(0.0)):
        loose = child.op in "+-" and op in "*/"
        same_level_right = right and op in "-/" and (child.op in "+-") == (op in "+-")
        if loose or same_level_right:
            return f"({text})"
    return text


def dimension(node: Any, kpis: dict[str, Any], seen: tuple[str, ...] = (),
              declared: dict[str, str] | None = None) -> Dim:
    """The dimension of a parsed formula. ``kpis`` maps KPI ids to their parsed formulas; a KPI named in
    ``declared`` brings the unit it declares instead of the unit of its formula."""
    def dim(child: Any, now_seen: tuple[str, ...] = seen) -> Dim:
        return dimension(child, kpis, now_seen, declared)

    if isinstance(node, Num):
        return NUMBER
    if isinstance(node, Name):
        if node.n in MEASURES:
            kind = MEASURES[node.n][0]
            if kind == "snapshot" or node.n in SHARES:
                return NUMBER
            return Dim(1, 0) if kind == "stock" else Dim(1, -1, 1)
        if declared and declared.get(node.n) in DECLARED:
            return DECLARED[declared[node.n]]
        if node.n in kpis and node.n not in seen:
            return dim(kpis[node.n], (*seen, node.n))
        return NUMBER  # unknown names and loops are reported elsewhere
    if isinstance(node, Op):
        a, b = dim(node.a), dim(node.b)
        if node.op in "+-":
            return _same(node, [(node.a, a), (node.b, b)])
        sign = 1 if node.op == "*" else -1
        return Dim(a.money + sign * b.money, a.time + sign * b.time)
    inner = dim(node.args[0])
    if node.f == "SUMN":
        months = int(node.args[1].v)
        return Dim(inner.money, inner.time, inner.period * months if inner.period else None)
    if node.f in {"MIN", "MAX"}:
        return _same(node, [(arg, dim(arg)) for arg in node.args])
    return inner  # AVGN, PREV, AVGBAL, IFPOS and ABS keep the unit of what they read


def _same(node: Any, parts: list[tuple[Any, Dim]]) -> Dim:
    """Parts that are added, subtracted or compared must share a unit; a literal number takes the unit of the rest."""
    kept = [(n, d) for n, d in parts if not isinstance(n, Num)]
    if not kept:
        return NUMBER
    first_node, first = kept[0]
    for other_node, other in kept[1:]:
        if other.powers != first.powers:
            raise UnitMismatch(f"“{show(node)}” combines {describe(first)} ({show(first_node)}) with "
                               f"{describe(other)} ({show(other_node)}).")
        if first.period and other.period and first.period != other.period:
            raise UnitMismatch(f"“{show(node)}” combines a flow over {first.period} months ({show(first_node)}) "
                               f"with a flow over {other.period} months ({show(other_node)}).")
    periods = {d.period for _, d in kept}
    return Dim(first.money, first.time, periods.pop() if len(periods) == 1 else None)


def unit_issue(node: Any, unit: str, kpis: dict[str, Any], declared: dict[str, str] | None = None) -> str | None:
    """Why the formula does not give the declared unit, naming the part that does not fit; None when it does."""
    if unit not in FITS:
        return None
    try:
        d = dimension(node, kpis, declared=declared)
    except UnitMismatch as exc:
        return exc.message
    if d.powers in FITS[unit]:
        return None
    return f"“{show(node)}” gives {describe(d)}, not {UNIT_WORDS[unit]}."
