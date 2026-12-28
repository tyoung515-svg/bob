"""FB F3: numbered line reads and tolerant edits for Builder file tools."""
import pytest

from core.builder.textedit import numbered, resolve_edit
from core.execution.models import ExecutionError


def test_numbered_view_pages_by_line():
    text = "".join(f"row {n}\n" for n in range(1, 11))
    view = numbered(text, 4, 3)
    assert view["content"] == "4|row 4\n5|row 5\n6|row 6"
    assert view["total_lines"] == 10 and view["next_line"] == 7
    assert numbered(text, 9, 5)["next_line"] is None


def test_numbered_view_strips_cr_and_clips_long_lines():
    view = numbered("a\r\n" + "b" * 2100 + "\r\n", 1, 2)
    first, second = view["content"].split("\n")
    assert first == "1|a" and second.endswith("[+100 chars]")


@pytest.mark.parametrize("line, lines", [(0, 5), (1, 0), (1, 2001)])
def test_numbered_view_rejects_bad_ranges(line, lines):
    with pytest.raises(ExecutionError):
        numbered("x\n", line, lines)


def test_exact_match_is_used_as_is():
    assert resolve_edit("a = 1\nb = 2\n", "b = 2", "b = 3") == ("b = 2", "b = 3", "exact")


def test_ambiguous_exact_match_says_how_many():
    with pytest.raises(ExecutionError) as err:
        resolve_edit("x\nx\n", "x", "y")
    assert "2 times" in err.value.detail


def test_crlf_file_with_lf_old_text():
    text = "one\r\ntwo\r\nthree\r\n"
    old, new, how = resolve_edit(text, "one\ntwo", "one\n2")
    assert how == "line_endings" and old == "one\r\ntwo" and new == "one\r\n2"
    assert text.replace(old, new) == "one\r\n2\r\nthree\r\n"


def test_trailing_whitespace_is_ignored():
    text = "def f():   \n    return 1\n"
    old, new, how = resolve_edit(text, "def f():\n    return 1", "def f():\n    return 2")
    assert how == "trailing_whitespace"
    assert text.replace(old, new, 1) == "def f():\n    return 2\n"


def test_indentation_is_ignored_and_new_text_reindented():
    text = "class A:\n    def f(self):\n        return 1\n"
    old, new, how = resolve_edit(text, "def f(self):\n    return 1", "def f(self):\n    return 2")
    assert how == "indentation"
    assert text.replace(old, new, 1) == "class A:\n    def f(self):\n        return 2\n"


def test_tolerant_match_must_be_unique():
    text = "if x:\n    go()\nif y:\n  go()\n"
    with pytest.raises(ExecutionError) as err:
        resolve_edit(text, "go()", "stop()")
    assert "2 times" in err.value.detail
    with pytest.raises(ExecutionError) as err:
        resolve_edit("  a\n  b\n    a\n    b\n", "a\nb", "c")
    assert "matches 2 places" in err.value.detail


def test_not_found_says_so():
    with pytest.raises(ExecutionError) as err:
        resolve_edit("alpha\n", "beta", "gamma")
    assert "not found" in err.value.detail
