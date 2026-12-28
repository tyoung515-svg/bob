"""Frozen look contract and disposable Postgres revision tests."""

import asyncio
import json
import os
from pathlib import Path

import pytest
from core import look
from core.execution.store import Store
from test_wake_postgres import schema

FIXTURES = json.loads((look.SHARED / "fixtures.json").read_text())


@pytest.mark.parametrize("case", FIXTURES["save"], ids=lambda c: c["name"])
def test_save(case):
    assert look.save(case["current"], case["at_base"], case["patch"]) == case["result"]


@pytest.mark.parametrize("case", FIXTURES["undo"], ids=lambda c: c["name"])
def test_undo(case):
    assert look.undo(case["current"], case["before"], case["after"]) == case["result"]


@pytest.mark.parametrize("case", FIXTURES["resolve"], ids=lambda c: c["name"])
def test_problems(case):
    assert look.problems(case["patch"], case.get("device")) == case["problems"]


def test_shared_json():
    root = Path(__file__).resolve().parents[2]
    broker = os.environ.get("BOB_APP_BROKER")
    app = Path(os.environ.get("BOB_CANONICAL_APP_ROOT") or (Path(broker).parents[1] if broker else root))
    if not (app / "portal/look-shared").exists():
        pytest.skip("Set BOB_CANONICAL_APP_ROOT to compare the app files.")
    for file in ("catalog.json", "recommended.json", "fixtures.json", "ref.py"):
        assert (app / "portal/look-shared" / file).read_bytes() == (look.SHARED / file).read_bytes()


def test_summary():
    assert (
        look.summary(
            {}, {"accent": "#abcdef", "actions": [{"id": "a"}], "home": {"tiles": [{"id": "b"}, {"id": "c"}]}}
        )
        == "Accent colour, 2 tiles, 1 button"
    )


@pytest.mark.asyncio
async def test_concurrent_and_reversible():
    async with schema() as pool:
        for _ in range(2):
            await Store(pool, "lane").initialize()

        async def write(patch, base=0):
            async with look.transaction(pool, "lane", "owner") as store:
                return await store.write("update", patch=patch, base_revision=base)

        a, b = await asyncio.gather(write({"type": {"size": 115}}), write({"type": {"weight": "bold"}}))
        assert {a["revision"], b["revision"]} == {1, 2}
        both = {"type": {"size": 115, "weight": "bold"}}
        assert (await write({"type": {"size": 115}}))["patch"] == both
        results = await asyncio.gather(
            write({"theme": "light"}, 3), write({"theme": "dark"}, 3), return_exceptions=True
        )
        assert sum(isinstance(r, look.Conflict) and r.revision == 4 for r in results) == 1
        await write({"type": {"size": 120}}, 4)
        async with look.transaction(pool, "lane", "owner") as store:
            kept = await store.write("undo", revision=a["revision"])
            assert kept["patch"]["type"] == {"size": 120, "weight": "bold"}
            empty = await store.write("reset")
            assert empty["patch"] == {}
            assert (await store.write("undo", revision=empty["revision"]))["patch"] == kept["patch"]
            restored = await store.write("restore", revision=2)
            assert restored["patch"] == both
            assert (await store.write("undo", revision=restored["revision"]))["patch"] == kept["patch"]
        async with look.transaction(pool, "other", "owner") as store:
            assert (await store.read())["revision"] == 0
        async with look.transaction(pool, "lane", "other") as store:
            assert (await store.read())["revision"] == 0

        bad = {"theme": "unknown", "type": {"size": 180}, "future": [1, 2]}
        saved = await write(bad, 10)
        assert saved["problems"] == ["theme"] and saved["patch"]["future"] == [1, 2]
        deep = "x"
        for _ in range(33):
            deep = [deep]
        for invalid in ([], {"key": deep}, {"a": ["\0"]}, {"\0": None}, {"css": "é" * 33000}):
            with pytest.raises(look.LookError):
                await write(invalid, 11)


@pytest.mark.asyncio
async def test_separate_history_and_undo_after_pruning():
    async with schema() as pool:
        await Store(pool, "lane").initialize()
        async with look.transaction(pool, "lane", "owner") as store:
            await store.write("update", agent="builder", base_revision=0, patch={"theme": "dark"})
            await store.write("save", agent="builder", name="Night")
            await store.write("update", agent="builder", base_revision=2, patch={"theme": "light"})
            await store.write("update", base_revision=3, patch={"theme": "system"})
            for i in range(250):
                await store.write("update", agent="builder", base_revision=i + 4, patch={"counter": i})
            items = (await store.history())["items"]
            assert len(items) == 202
            assert [i["revision"] for i in items[-2:]] == [4, 2]
            assert items[-1]["saved_name"] == "Night"
            assert (await store.write("undo", revision=4))["patch"] == {"theme": "light", "counter": 249}
            assert (await store.write("restore", name="Night"))["patch"] == {"theme": "dark"}
            with pytest.raises(look.Conflict):
                await store.write("update", base_revision=3, patch={"detail": "pro"})


@pytest.mark.asyncio
async def test_credit_only_new_entries_in_replaced_lists():
    async with schema() as pool:
        await Store(pool, "lane").initialize()
        async with look.transaction(pool, "lane", "owner") as store:
            original = {"pages": [{"id": "mine", "tiles": []}]}
            await store.write("update", base_revision=0, patch=original)
            patch = {"pages": [{"id": "new", "by": "Fake", "tiles": [{"id": "a"}]},
                               {"id": "mine", "tiles": [{"id": "a"}]}],
                     "devices": {"pc": {"look": {"actions": [{"id": "go"}]}}}}
            first = await store.write("update", agent="builder", patch=patch, base_revision=1)
            assert first["patch"]["pages"] == [
                {"id": "new", "by": "Builder", "tiles": [{"id": "a", "by": "Builder"}]},
                {"id": "mine", "tiles": [{"id": "a", "by": "Builder"}]}]
            assert first["patch"]["devices"]["pc"]["look"]["actions"][0]["by"] == "Builder"
            patch["pages"][0]["tiles"].append({"id": "b"})
            second = await store.write("update", agent="planner", patch=patch, base_revision=2)
            page = second["patch"]["pages"][0]
            assert page["by"] == "Builder"
            assert [tile["by"] for tile in page["tiles"]] == ["Builder", "Planner"]
            assert (await store.write("undo", revision=3))["patch"] == first["patch"]


def test_credit_uses_registered_name(monkeypatch):
    from types import SimpleNamespace
    from core.faces import registry

    face = SimpleNamespace(display_name="Trip planner", name="Planner")
    monkeypatch.setattr(registry, "get_registry", lambda: SimpleNamespace(get_face={"planner": face}.__getitem__))
    change = {"actions": [{"id": "plan", "by": "Fake"}]}
    assert look._credit_additions({}, change, "planner")["actions"][0]["by"] == "Trip planner"
    assert look._credit_additions({}, change, "retired")["actions"][0]["by"] == "Retired"
    assert look._credit_additions({}, change, None)["actions"] == [{"id": "plan"}]


def test_credit_preserves_moves_and_repairs_per_device():
    before = {
        "actions": [{"id": "mine"}, {"id": "b", "by": "Builder"}, {}],
        "home": {"tiles": [{"id": "note", "kind": "note"}]},
        "pages": [{"id": "page", "tiles": [{"id": "b", "kind": "note", "by": "Builder"}]}],
        "devices": {"pc": {"look": {"actions": [{"id": "mine", "by": "Builder"}, {}]}}},
    }
    actions = [{"id": "mine"}, {"id": "b"}, {"id": "new"}]
    change = {
        "actions": actions,
        "home": {"tiles": [{"id": "b", "kind": "note"}]},
        "pages": [{"id": "page", "tiles": [{"id": "note", "kind": "note"}]}],
        "devices": {"pc": {"look": {"actions": [{"id": "mine"}]}}},
    }
    result = look._credit_additions(before, change, "planner")
    assert result["actions"] == [{"id": "mine"}, {"id": "b", "by": "Builder"}, {"id": "new", "by": "Planner"}]
    assert result["devices"]["pc"]["look"]["actions"][0]["by"] == "Builder"
    assert result["pages"] == change["pages"]
    assert result["home"]["tiles"][0]["by"] == "Builder"
