"""FB F7: exact compute tools."""
import json

import pytest

from core.tools import compute
from core.tools.compute import calc, calc_worker, count, datetime_calc, units


def run(expression, **kw):
    return calc_worker(expression, kw.get("precision", 15), kw.get("variables", {}))


@pytest.mark.parametrize("expression, expected", [
    ("2^64", "18446744073709551616"),
    ("0.1 + 0.2", "3/10"),
    ("1/3 + 1/6", "1/2"),
    ("factorial(20)", "2432902008176640000"),
    ("gcd(462, 1071)", "21"),
    ("sqrt(8)", "2*sqrt(2)"),
    ("diff(sin(x)*x, x)", "x*cos(x) + sin(x)"),
    ("integrate(x**2, (x, 0, 3))", "9"),
    ("factor(x**2 - 5*x + 6)", "(x - 3)*(x - 2)"),
    ("isprime(2**61 - 1)", True),
    ("det(Matrix([[1, 2], [3, 4]]))", "-2"),
    ("17 % 5", "2"),
    ("7 // 2", "3"),
])
def test_calc_exact_answers(expression, expected):
    out = run(expression)
    assert out["ok"], out
    assert out["result"] == expected


def test_calc_decimals_equations_and_variables():
    out = run("pi * 2")
    assert out["result"] == "2*pi" and out["decimal"].startswith("6.28318530717959")
    out = run("x**2 = 9")
    assert out["result"] == [{"x": "-3"}, {"x": "3"}]
    out = run("solve(x**2 - 2, x)")
    assert out["result"] == ["-sqrt(2)", "sqrt(2)"]
    out = run("a*b + 1", variables={"a": "3", "b": 4})
    assert out["result"] == "13"
    assert run("sqrt(2)", precision=40)["decimal"].startswith("1.414213562373095048801688724209698078")


@pytest.mark.parametrize("expression, fragment", [
    ("__import__('os').system('echo hi')", "not allowed"),
    ("().__class__", "not allowed"),
    ("open('x')", "not allowed"),
    ("lambda: 1", "not allowed"),
    ("[x for x in range(3)]", "not allowed"),
    ("x.real", "not allowed"),
    ("eval('1')", "not allowed"),
    ("sin", "is a function"),
    ("10**10**10", "exponent"),
    ("factorial(100000)", "factorial"),
    ("1 = 2 = 3", "at most one"),
    ("1 +", "could not parse"),
    ("sqrt(x, y=1)", "keyword"),
])
def test_calc_refuses_anything_but_maths(expression, fragment):
    out = run(expression)
    assert not out["ok"] and fragment in out["error"], out


@pytest.mark.asyncio
async def test_calc_tool_runs_in_worker_and_times_out(monkeypatch):
    out = json.loads(await calc.ainvoke({"expression": "2**100"}))
    assert out == {"ok": True, "result": str(2 ** 100)}
    monkeypatch.setattr(compute, "CALC_SECONDS", 0.001)
    out = json.loads(await calc.ainvoke({"expression": "integrate(exp(-x**2)*sin(x)**7, x)"}))
    assert not out["ok"] and "stopped" in out["error"]
    monkeypatch.setattr(compute, "CALC_SECONDS", 30.0)
    assert json.loads(await calc.ainvoke({"expression": "1+1"}))["result"] == "2"


@pytest.mark.asyncio
async def test_calc_worker_never_runs_the_parents_main_script(monkeypatch, tmp_path):
    """The service's __main__ is start.py; a spawned worker must not import it again."""
    import sys
    import types
    marker = tmp_path / "main-ran"
    script = tmp_path / "fake_start.py"
    script.write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
    fake = types.ModuleType("__main__")
    fake.__file__ = str(script)
    fake.__spec__ = None
    compute._kill_pool()
    monkeypatch.setitem(sys.modules, "__main__", fake)
    try:
        out = json.loads(await calc.ainvoke({"expression": "6*7"}))
    finally:
        compute._kill_pool()
    assert out == {"ok": True, "result": "42"}
    assert sys.modules["__main__"] is fake
    assert not marker.exists()


@pytest.mark.parametrize("args, value, unit", [
    ({"quantity": "65 mph", "to": "km/h"}, 104.60736, "km / h"),
    ({"quantity": "98.6 degF", "to": "degC"}, 37.0, "°C"),
    ({"quantity": "3 ft + 4 in", "to": "cm"}, 101.6, "cm"),
    ({"quantity": "2.5 kWh", "to": "MJ"}, 9.0, "MJ"),
    ({"quantity": "1 GiB", "to": "MB"}, 1073.741824, "MB"),
])
def test_units(args, value, unit):
    out = json.loads(units.invoke(args))
    assert out["ok"], out
    assert out["value"] == pytest.approx(value) and out["unit"] == unit


def test_units_refuses_wrong_dimensions_and_unknown_units():
    assert "cannot convert" in json.loads(units.invoke({"quantity": "3 kg", "to": "m"}))["error"]
    assert not json.loads(units.invoke({"quantity": "3 blorps", "to": "m"}))["ok"]


def test_datetime_ops():
    out = json.loads(datetime_calc.invoke({"op": "describe", "time": "2026-12-25"}))
    assert out["weekday"] == "Friday" and out["day_of_year"] == 359
    out = json.loads(datetime_calc.invoke({"op": "convert", "time": "2026-07-04 09:00", "zone": "America/Chicago",
                                           "to_zone": "Asia/Tokyo"}))
    assert out["iso"] == "2026-07-04T23:00:00+09:00"
    out = json.loads(datetime_calc.invoke({"op": "add", "time": "2026-01-31", "amounts": {"months": 1, "days": 1}}))
    assert out["date"] == "2026-03-01"
    out = json.loads(datetime_calc.invoke({"op": "between", "time": "2026-12-01", "end": "2026-12-25",
                                           "business_days": True}))
    assert out["days"] == 24 and out["business_days"] == 18
    out = json.loads(datetime_calc.invoke({"op": "convert", "time": "now", "to_zone": "Mars/Olympus"}))
    assert not out["ok"] and "unknown time zone" in out["error"]


def test_count():
    out = json.loads(count.invoke({"text": "strawberry", "find": "r"}))
    assert out["occurrences"] == 3 and out["positions"] == [2, 7, 8]
    out = json.loads(count.invoke({"text": "Hello world.\nIt's a test! Ok?", "find": "o", "ignore_case": True}))
    assert out["words"] == 6 and out["lines"] == 2 and out["sentences"] == 3 and out["occurrences"] == 3
    assert json.loads(count.invoke({"text": "aaaa", "find": "aa"}))["occurrences"] == 3
