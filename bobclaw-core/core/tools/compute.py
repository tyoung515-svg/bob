"""Exact compute tools (FB F7): calc, units, datetime_calc, count.

Models are bad at arithmetic, unit conversion, calendar maths and counting
letters; these give exact answers cheaply. Nothing here evaluates model text as
Python: calc parses with ``ast`` and builds sympy objects from a whitelist of
nodes, names and functions; pint parses units with its own tokenizer.
Symbolic work runs in one worker process that is killed on timeout.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import math
import multiprocessing
import re
import sys
import types
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Literal

from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

from core import owner_clock

EXPRESSION_CHARS = 2000
MAX_NODES = 400
MAX_EXPONENT = 10_000
MAX_FACTORIAL = 3000
MAX_RESULT = 20_000
CALC_SECONDS = 10.0
COUNT_TEXT = 2_000_000

COMPUTE_TOOL_NAMES = ("calc", "units", "datetime_calc", "count")
# Bound for every face that has real tools (see registry.get_allowed_tools).
UNIVERSAL_TOOL_NAMES = ("result_read",) + COMPUTE_TOOL_NAMES


def _out(**fields) -> str:
    return json.dumps(fields, ensure_ascii=False, default=str)


# --------------------------------------------------------------------------- calc

class CalcError(ValueError):
    pass


_FUNCTIONS = {
    # name: sympy attribute
    "sqrt": "sqrt", "cbrt": "cbrt", "root": "root", "exp": "exp", "log": "log", "ln": "log",
    "sin": "sin", "cos": "cos", "tan": "tan", "asin": "asin", "acos": "acos", "atan": "atan",
    "atan2": "atan2", "sinh": "sinh", "cosh": "cosh", "tanh": "tanh", "abs": "Abs",
    "floor": "floor", "ceil": "ceiling", "ceiling": "ceiling", "sign": "sign",
    "factorial": "factorial", "binomial": "binomial", "comb": "binomial", "gcd": "gcd", "lcm": "lcm",
    "min": "Min", "max": "Max", "re": "re", "im": "im", "conjugate": "conjugate",
    "isprime": "isprime", "factorint": "factorint", "prime": "prime", "mod": "Mod",
    "simplify": "simplify", "expand": "expand", "factor": "factor", "together": "together",
    "apart": "apart", "cancel": "cancel", "diff": "diff", "integrate": "integrate",
    "limit": "limit", "series": "series", "solve": "solve", "summation": "summation",
    "product": "product", "N": "N", "rad": "rad", "deg": "deg",
    "Matrix": "Matrix", "det": None, "inv": None, "transpose": None, "eigenvals": None,
}
_CONSTANTS = {"pi": "pi", "e": "E", "E": "E", "I": "I", "oo": "oo", "inf": "oo", "tau": None}


def _build(text: str):
    import sympy

    if len(text) > EXPRESSION_CHARS:
        raise CalcError(f"expression is longer than {EXPRESSION_CHARS} characters")
    text = text.replace("^", "**").replace("×", "*").replace("÷", "/").replace("−", "-")
    # One "=" (not ==, <=, >=, !=) makes an equation: lhs - rhs.
    parts, depth, last = [], 0, 0
    for at, ch in enumerate(text):
        depth += ch in "([{"
        depth -= ch in ")]}"
        if ch == "=" and depth == 0 and text[at - 1:at] not in ("=", "<", ">", "!") \
                and text[at + 1:at + 2] != "=":
            parts.append(text[last:at])
            last = at + 1
    parts.append(text[last:])
    if len(parts) > 2:
        raise CalcError("use at most one '=' (an equation)")
    try:
        trees = [ast.parse(p.strip(), mode="eval") for p in parts]
    except SyntaxError as exc:
        raise CalcError(f"could not parse the expression: {exc.msg}") from None
    nodes = sum(sum(1 for _ in ast.walk(t)) for t in trees)
    if nodes > MAX_NODES:
        raise CalcError("expression is too large")
    symbols: dict[str, object] = {}

    def num(value):
        if isinstance(value, bool):
            return sympy.true if value else sympy.false
        if isinstance(value, int):
            return sympy.Integer(value)
        if isinstance(value, float):
            return sympy.Rational(repr(value)) if "e" not in repr(value) else sympy.Float(repr(value), 30)
        if isinstance(value, complex):
            return sympy.Float(value.real) + sympy.I * sympy.Float(value.imag)
        raise CalcError("only numbers, names and operators are allowed")

    def guard_power(base, exponent):
        if exponent.is_number and exponent.is_real and abs(exponent) > MAX_EXPONENT and base.is_number \
                and abs(base) not in (0, 1):
            raise CalcError(f"exponent is larger than {MAX_EXPONENT}")

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant):
            return num(node.value)
        if isinstance(node, ast.Name):
            name = node.id
            if name in _CONSTANTS:
                return 2 * sympy.pi if name == "tau" else getattr(sympy, _CONSTANTS[name])
            if name in _FUNCTIONS:
                raise CalcError(f"{name} is a function; call it as {name}(...)")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,15}", name):
                raise CalcError(f"name not allowed: {name}")
            return symbols.setdefault(name, sympy.Symbol(name))
        if isinstance(node, ast.UnaryOp):
            value = walk(node.operand)
            if isinstance(node.op, ast.USub):
                return -value
            if isinstance(node.op, ast.UAdd):
                return value
            if isinstance(node.op, ast.Not):
                return sympy.Not(value)
            raise CalcError("operator not allowed")
        if isinstance(node, ast.BinOp):
            left, right = walk(node.left), walk(node.right)
            op = node.op
            if isinstance(op, ast.Add):
                return left + right
            if isinstance(op, ast.Sub):
                return left - right
            if isinstance(op, ast.Mult):
                return left * right
            if isinstance(op, ast.Div):
                return left / right
            if isinstance(op, ast.FloorDiv):
                return sympy.floor(left / right)
            if isinstance(op, ast.Mod):
                return sympy.Mod(left, right)
            if isinstance(op, ast.Pow):
                guard_power(left, right)
                return left ** right
            raise CalcError("operator not allowed")
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            left, right = walk(node.left), walk(node.comparators[0])
            ops = {ast.Lt: sympy.Lt, ast.LtE: sympy.Le, ast.Gt: sympy.Gt, ast.GtE: sympy.Ge,
                   ast.Eq: sympy.Eq, ast.NotEq: sympy.Ne}
            for kind, make in ops.items():
                if isinstance(node.ops[0], kind):
                    return make(left, right)
            raise CalcError("comparison not allowed")
        if isinstance(node, (ast.List, ast.Tuple)):
            return [walk(e) for e in node.elts]
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCTIONS:
                raise CalcError("function not allowed: " + (getattr(node.func, "id", None) or "?"))
            name = node.func.id
            args = [walk(a) for a in node.args]
            if node.keywords:
                raise CalcError("keyword arguments are not supported")
            if name == "factorial" and args and args[0].is_number and abs(args[0]) > MAX_FACTORIAL:
                raise CalcError(f"factorial argument is larger than {MAX_FACTORIAL}")
            if name in {"det", "inv", "transpose", "eigenvals"}:
                if len(args) != 1 or not isinstance(args[0], sympy.MatrixBase):
                    raise CalcError(f"{name} takes one Matrix")
                return {"det": lambda m: m.det(), "inv": lambda m: m.inv(), "transpose": lambda m: m.T,
                        "eigenvals": lambda m: m.eigenvals()}[name](args[0])
            if name == "Matrix":
                return sympy.Matrix(*args)
            return getattr(sympy, _FUNCTIONS[name])(*args)
        raise CalcError(f"{type(node).__name__} is not allowed in calc")

    built = [walk(t) for t in trees]
    expr = built[0] if len(built) == 1 else sympy.Eq(built[0], built[1])
    return expr, symbols


def _render(value):
    import sympy
    if isinstance(value, dict):
        return {str(k): _render(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_render(v) for v in value]
    if isinstance(value, sympy.Basic) or isinstance(value, sympy.MatrixBase):
        return str(value)
    return value


def calc_worker(expression: str, precision: int, variables: dict) -> dict:
    """Runs in the worker process. Returns plain data only."""
    import sympy
    try:
        expr, symbols = _build(expression)
        if variables:
            subs = {}
            for name, value in variables.items():
                sub_expr, _ = _build(str(value))
                subs[symbols.get(name, sympy.Symbol(name))] = sub_expr
            expr = expr.subs(subs) if hasattr(expr, "subs") else expr
        # A bare equation means "solve it" for its unknowns.
        if isinstance(expr, sympy.Equality) and expr.free_symbols:
            unknowns = sorted(expr.free_symbols, key=str)
            expr = sympy.solve(expr, *unknowns, dict=True)
        result: dict = {"ok": True, "result": _render(expr)}
        if isinstance(expr, sympy.Basic) and expr.is_number and not expr.is_Integer:
            approx = sympy.N(expr, precision)
            if str(approx) != result["result"]:
                result["decimal"] = str(approx)
        elif isinstance(expr, list) and expr and all(isinstance(s, dict) for s in expr):
            decimals = [{str(k): str(sympy.N(v, precision)) for k, v in s.items()
                         if isinstance(v, sympy.Basic) and v.is_number and not v.is_Integer} for s in expr]
            if any(decimals):
                result["decimal"] = decimals
        text = json.dumps(result, default=str)
        if len(text) > MAX_RESULT:
            return {"ok": False, "error": f"result is longer than {MAX_RESULT} characters"}
        return result
    except CalcError as exc:
        return {"ok": False, "error": str(exc)}
    except (TypeError, ValueError, ZeroDivisionError, NotImplementedError, AttributeError,
            sympy.SympifyError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}


_pool: ProcessPoolExecutor | None = None


def _get_pool() -> ProcessPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
    return _pool


@contextlib.contextmanager
def _plain_main():
    """Hide the parent's __main__ while a worker process starts.

    spawn re-runs the parent's main script in the child; for the service that is
    start.py, which imports all of core (server, graph, memory) before the child can
    do any maths, costing memory and eating into CALC_SECONDS. The child needs only
    this module, which it imports by name to unpickle calc_worker.
    """
    main = sys.modules.get("__main__")
    sys.modules["__main__"] = types.ModuleType("__main__")
    try:
        yield
    finally:
        if main is not None:
            sys.modules["__main__"] = main


def _kill_pool() -> None:
    global _pool
    pool, _pool = _pool, None
    if pool is None:
        return
    for process in list(getattr(pool, "_processes", {}).values()):
        try:
            process.kill()
        except Exception:
            pass
    pool.shutdown(wait=False, cancel_futures=True)


_calc_lock = asyncio.Lock()


class CalcArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expression: str = Field(description="e.g. 2^64, sqrt(2)*pi, x**2 = 9, solve(x**2-4, x), diff(sin(x), x), "
                                        "integrate(x**2, (x, 0, 1)), factorint(360), det(Matrix([[1,2],[3,4]]))")
    variables: dict[str, str | float] = Field(default_factory=dict, description="values to substitute")
    precision: int = Field(default=15, description="decimal digits")


@tool(args_schema=CalcArgs)
async def calc(expression: str, variables: dict | None = None, precision: int = 15) -> str:
    """Exact maths (arithmetic, fractions, algebra, equations, calculus, primes, matrices). Use instead of mental maths."""
    if not expression.strip() or len(expression) > EXPRESSION_CHARS:
        return _out(ok=False, error=f"expression must be 1-{EXPRESSION_CHARS} characters")
    precision = max(1, min(100, int(precision)))
    async with _calc_lock:
        loop = asyncio.get_running_loop()
        try:
            with _plain_main():
                future = loop.run_in_executor(_get_pool(), calc_worker, expression, precision, variables or {})
            return _out(**await asyncio.wait_for(future, CALC_SECONDS))
        except asyncio.TimeoutError:
            _kill_pool()
            return _out(ok=False, error=f"calc stopped after {CALC_SECONDS:g} seconds; simplify the expression")
        except Exception as exc:  # a broken worker must not break the turn
            _kill_pool()
            return _out(ok=False, error=f"calc failed: {type(exc).__name__}")


# --------------------------------------------------------------------------- units

_units = None


def _registry():
    global _units
    if _units is None:
        import pint
        _units = pint.UnitRegistry(autoconvert_offset_to_baseunit=True)
    return _units


class UnitsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: str = Field(description="e.g. '65 mph', '3 ft + 4 in', '98.6 degF'")
    to: str = Field(default="", description="target unit, e.g. 'km/h'; empty simplifies")


@tool(args_schema=UnitsArgs)
def units(quantity: str, to: str = "") -> str:
    """Convert or simplify quantities with units (not currencies)."""
    if not quantity.strip() or len(quantity) > 500 or len(to) > 200:
        return _out(ok=False, error="quantity must be 1-500 characters and to at most 200")
    import pint
    reg = _registry()
    try:
        match = re.fullmatch(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([^+\-*/()]*?)\s*", quantity)
        if match and match.group(2):
            # One value with an offset unit (degC, degF) must not be multiplied.
            value = reg.Quantity(float(match.group(1)), match.group(2))
        else:
            value = reg.parse_expression(quantity)
        if not isinstance(value, reg.Quantity):
            value = reg.Quantity(value)
        converted = value.to(to) if to else value.to_compact()
        magnitude = converted.magnitude
        if isinstance(magnitude, float):
            magnitude = float(f"{magnitude:.12g}")
        return _out(ok=True, value=magnitude, unit=f"{converted.units:~}" or str(converted.units),
                    unit_name=str(converted.units), text=f"{magnitude} {converted.units:~}".strip())
    except pint.DimensionalityError as exc:
        return _out(ok=False, error=f"cannot convert: {exc}")
    except (pint.UndefinedUnitError, pint.errors.DefinitionSyntaxError, pint.OffsetUnitCalculusError,
            ValueError, TypeError, AttributeError, SyntaxError) as exc:
        return _out(ok=False, error=f"{type(exc).__name__}: {exc}"[:400])


# ------------------------------------------------------------------------ datetime

def _zone(name: str | None):
    name = name or owner_clock.current.get()
    if not name or name.upper() in {"UTC", "Z"}:
        return timezone.utc
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"unknown time zone {name!r}; use an IANA name like America/Chicago") from None


def _parse(text: str | None, tz) -> datetime:
    if not text or text.lower() == "now":
        return datetime.now(tz)
    from dateutil import parser
    try:
        value = parser.parse(text)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"could not read the time {text!r}: {exc}") from None
    return value if value.tzinfo else value.replace(tzinfo=tz)


def _describe(value: datetime) -> dict:
    return {"iso": value.isoformat(), "weekday": value.strftime("%A"), "date": value.date().isoformat(),
            "time": value.strftime("%H:%M:%S"), "zone": value.tzname(), "iso_week": value.isocalendar()[1],
            "day_of_year": value.timetuple().tm_yday}


class DatetimeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["now", "describe", "convert", "add", "between"]
    time: str = Field(default="now", description="date/time")
    end: str = Field(default="", description="for between")
    zone: str = Field(default="", description="IANA zone of times given without one; default the owner's")
    to_zone: str = ""
    amounts: dict[str, float] = Field(default_factory=dict, description="for add: years..seconds, negative subtracts")
    business_days: bool = False


@tool(args_schema=DatetimeArgs)
def datetime_calc(op: str, time: str = "now", end: str = "", zone: str = "",
                  to_zone: str = "", amounts: dict | None = None, business_days: bool = False) -> str:
    """Dates and times: weekday, zone conversion, add/subtract, time between (op between with end)."""
    if max(len(time), len(end), len(zone), len(to_zone)) > 100:
        return _out(ok=False, error="times and zones must be at most 100 characters")
    from dateutil.relativedelta import relativedelta
    try:
        tz = _zone(zone)
        start = _parse(time, tz)
        if op in {"now", "describe"}:
            if to_zone:
                start = start.astimezone(_zone(to_zone))
            return _out(ok=True, **_describe(start))
        if op == "convert":
            if not to_zone:
                raise ValueError("convert needs to_zone")
            return _out(ok=True, **_describe(start.astimezone(_zone(to_zone))))
        if op == "add":
            amounts = amounts or {}
            unknown = set(amounts) - {"years", "months", "weeks", "days", "hours", "minutes", "seconds"}
            if unknown:
                raise ValueError(f"unknown amounts: {sorted(unknown)}")
            whole = {k: int(amounts[k]) for k in ("years", "months") if k in amounts}
            if any(amounts[k] != whole[k] for k in whole):
                raise ValueError("years and months must be whole numbers")
            rest = {k: float(v) for k, v in amounts.items() if k not in whole}
            result = start + relativedelta(**whole) + timedelta(**rest)
            if to_zone:
                result = result.astimezone(_zone(to_zone))
            return _out(ok=True, **_describe(result))
        # between
        finish = _parse(end, tz)
        delta = finish - start
        calendar = relativedelta(finish, start)
        out = {"ok": True, "seconds": delta.total_seconds(), "days": delta.total_seconds() / 86400,
               "hours": delta.total_seconds() / 3600,
               "calendar": {"years": calendar.years, "months": calendar.months, "days": calendar.days,
                            "hours": calendar.hours, "minutes": calendar.minutes}}
        if business_days:
            a, b = sorted([start.date(), finish.date()])
            span = (b - a).days
            if span > 200_000:
                raise ValueError("range is too long for business days")
            full, extra = divmod(span, 7)
            count = full * 5 + sum(1 for i in range(extra) if (a + timedelta(days=full * 7 + i)).weekday() < 5)
            out["business_days"] = count if finish >= start else -count
            out["business_days_note"] = "Mon-Fri from the start date up to (not including) the end date; holidays not removed"
        return _out(**out)
    except (ValueError, OverflowError, TypeError) as exc:
        return _out(ok=False, error=str(exc)[:400])


# --------------------------------------------------------------------------- count

class CountArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    find: str = Field(default="", description="substring or letter to count")
    ignore_case: bool = False


@tool(args_schema=CountArgs)
def count(text: str, find: str = "", ignore_case: bool = False) -> str:
    """Exact counts in text: characters, letters, words, lines, sentences, and occurrences of find."""
    if len(text) > COUNT_TEXT or len(find) > 1000:
        return _out(ok=False, error=f"text must be at most {COUNT_TEXT} characters and find at most 1000")
    words = re.findall(r"\b[\w'’-]+\b", text)
    out = {"ok": True, "characters": len(text), "characters_no_spaces": len(re.sub(r"\s", "", text)),
           "letters": sum(c.isalpha() for c in text), "digits": sum(c.isdigit() for c in text),
           "words": len(words), "lines": len(text.splitlines()) if text else 0,
           "sentences": len([s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]) if text.strip() else 0,
           "unique_words": len({w.lower() for w in words})}
    if find:
        haystack, needle = (text.lower(), find.lower()) if ignore_case else (text, find)
        positions, start = [], 0
        while True:
            at = haystack.find(needle, start)
            if at < 0:
                break
            positions.append(at)
            start = at + 1  # overlapping matches count, like counting letters
        out["find"] = find
        out["occurrences"] = len(positions)
        out["positions"] = positions[:200]
        out["non_overlapping"] = haystack.count(needle)
    return _out(**out)


COMPUTE_TOOLS = [calc, units, datetime_calc, count]
