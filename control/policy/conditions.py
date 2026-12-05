"""Safe parser for approval-rule conditions. Never eval().

Grammar:  expr   := "always" | clause ("and" clause)*
          clause := NUMFIELD OP INT | STRFIELD ("==" | "!=") NAME | STRFIELD "in" "[" NAME ("," NAME)* "]"
NUMFIELD: total, max_item_price, quantity, item_count      (tetri / counts)
STRFIELD: category (true only if EVERY item matches), merchant
"""
from __future__ import annotations

import operator
import re
from dataclasses import dataclass
from typing import Any, Callable

NUM_FIELDS = {"total", "max_item_price", "quantity", "item_count"}
STR_FIELDS = {"category", "merchant"}
OPS: dict[str, Callable[[Any, Any], bool]] = {
    "<=": operator.le, "<": operator.lt, ">=": operator.ge, ">": operator.gt, "==": operator.eq, "!=": operator.ne,
}
_TOKEN = re.compile(r"\s*(<=|>=|==|!=|<|>|\[|\]|,|[A-Za-z_][A-Za-z0-9_]*|\d+)")


class ConditionError(ValueError):
    pass


@dataclass(frozen=True)
class Clause:
    field: str
    op: str
    value: Any

    def eval(self, ctx: dict[str, Any]) -> bool:
        if self.field == "category":
            cats = ctx.get("categories") or []
            if not cats:
                return False
            if self.op == "in":
                return all(c in self.value for c in cats)
            if self.op == "==":
                return all(c == self.value for c in cats)
            return all(c != self.value for c in cats)
        v = ctx.get(self.field)
        if v is None:
            return False
        if self.op == "in":
            return v in self.value
        return OPS[self.op](v, self.value)


@dataclass(frozen=True)
class Condition:
    source: str
    clauses: tuple[Clause, ...]

    def eval(self, ctx: dict[str, Any]) -> bool:
        return all(c.eval(ctx) for c in self.clauses)  # empty -> always

    @property
    def thresholds(self) -> list[int]:
        return [c.value for c in self.clauses if c.field == "total" and isinstance(c.value, int)]


def _tokens(src: str) -> list[str]:
    pos, out = 0, []
    src = src.strip()
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m or m.end() == pos:
            raise ConditionError(f"unexpected input at: {src[pos:pos + 15]!r}")
        out.append(m.group(1))
        pos = m.end()
    return out


def parse(src: str) -> Condition:
    if not isinstance(src, str) or len(src) > 300:
        raise ConditionError("condition must be a string under 300 chars")
    toks = _tokens(src)
    if toks in ([], ["always"], ["true"]):
        return Condition(src, ())
    clauses: list[Clause] = []
    i = 0

    def take() -> str:
        nonlocal i
        if i >= len(toks):
            raise ConditionError("unexpected end of condition")
        i += 1
        return toks[i - 1]

    while True:
        field = take()
        op = take()
        if field in NUM_FIELDS:
            if op not in OPS:
                raise ConditionError(f"bad operator {op!r} for {field}")
            val = take()
            if not val.isdigit():
                raise ConditionError(f"{field} needs an integer (tetri), got {val!r}")
            clauses.append(Clause(field, op, int(val)))
        elif field in STR_FIELDS:
            if op in ("==", "!="):
                val = take()
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", val):
                    raise ConditionError(f"bad value {val!r}")
                clauses.append(Clause(field, op, val))
            elif op == "in":
                if take() != "[":
                    raise ConditionError("expected [ after in")
                vals = []
                while True:
                    v = take()
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v):
                        raise ConditionError(f"bad list value {v!r}")
                    vals.append(v)
                    sep = take()
                    if sep == "]":
                        break
                    if sep != ",":
                        raise ConditionError("expected , or ]")
                clauses.append(Clause(field, "in", tuple(vals)))
            else:
                raise ConditionError(f"bad operator {op!r} for {field}")
        else:
            raise ConditionError(f"unknown field {field!r}")
        if i == len(toks):
            break
        if take() != "and":
            raise ConditionError("clauses must be joined with 'and'")
    return Condition(src, tuple(clauses))
