"""FB F5: skills on disk, lane overlay, skill index, skill_manage."""
import asyncio
import json

import pytest

from core import skills
from core.faces.registry import FaceRegistry
from core.tools import skill_tools
from core.tools.registry import _skill_face_id, skill_view


from test_configured_catalog import configure, lane as configured_lane  # noqa: F401


@pytest.fixture
def lane(configured_lane, monkeypatch):
    folder = configured_lane / "skills-under-test"
    monkeypatch.setattr(skills, "lane_dir", lambda: folder / "skills")
    skills._CACHE.clear()
    yield folder
    skills._CACHE.clear()


@pytest.fixture
def registry(configured_lane, monkeypatch):
    configure(configured_lane, "c")
    reg = FaceRegistry()
    monkeypatch.setattr("core.faces.registry.get_default_registry", lambda: reg)
    return reg


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


def test_shipped_skills_parse_and_are_scoped(lane, registry):
    shipped = skills.catalog()
    assert {"bob.orientation", "coding.debug", "coding.diff-review", "bob.skill-authoring"} <= set(shipped)
    assert skills.problems() == []
    builder = {row["skill_id"] for row in registry.list_skills("builder")}
    planner = {row["skill_id"] for row in registry.list_skills("planner")}
    assert "coding.debug" in builder and "coding.debug" not in planner
    assert "bob.orientation" in builder and "bob.orientation" in planner
    assert "coding.diff-review" in {row["skill_id"] for row in registry.list_skills("reviewer")}


def test_required_tools_hide_a_skill_from_faces_without_them(lane, registry):
    # bob.skill-authoring needs skill_manage, which the Researcher does not have.
    assert "bob.skill-authoring" not in {r["skill_id"] for r in registry.list_skills("researcher")}
    assert "bob.skill-authoring" in {r["skill_id"] for r in registry.list_skills("assistant")}


def test_lane_skill_overrides_shipped_and_reloads_without_restart(lane, registry):
    folder = lane / "skills" / "coding.debug"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(skills.render("coding.debug", "Owner's debug route", "Step one: logs.",
                                                   ["builder"], []), encoding="utf-8")
    loaded = registry.load_skill("builder", "coding.debug")
    assert loaded["body"] == "Step one: logs." and loaded["source"] == "lane"
    (folder / "SKILL.md").write_text(skills.render("coding.debug", "Owner's debug route", "Step two: bisect.",
                                                   ["builder"], [], 2), encoding="utf-8")
    assert registry.load_skill("builder", "coding.debug")["body"] == "Step two: bisect."


def test_broken_lane_skill_is_skipped_and_reported(lane):
    folder = lane / "skills" / "bad"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("no front matter", encoding="utf-8")
    assert "bad" not in skills.catalog()
    assert skills.problems() and "front matter" in skills.problems()[0]["error"]


def test_inline_face_skills_are_still_listed(lane, registry):
    face = registry.get_face("assistant")
    inline = {s.id for s in face.skills if s.id in face.allowed_skills}
    listed = {r["skill_id"] for r in registry.list_skills("assistant") if "source" not in r}
    assert inline and inline == listed


@pytest.fixture
def auto_mode(monkeypatch):
    async def auto():
        return "auto"
    monkeypatch.setattr(skill_tools, "_mode", auto)


def manage(**kwargs):
    return json.loads(run(skill_tools.skill_manage.ainvoke(kwargs)))


def test_create_patch_delete_in_auto_mode(lane, registry, auto_mode):
    made = manage(action="create", skill_id="repo.release", summary="How this repo cuts a release",
                  body="1. Bump the version.\n2. Tag it.", faces=["assistant"])
    assert made["ok"] and "+1. Bump the version." in made["diff"]
    assert "repo.release" in {r["skill_id"] for r in registry.list_skills("assistant")}
    assert not manage(action="create", skill_id="repo.release", summary="x", body="y")["ok"]
    patched = manage(action="patch", skill_id="repo.release", old="2. Tag it.", new="2. Tag it and push.")
    assert patched["ok"] and registry.load_skill("assistant", "repo.release")["body"].endswith("Tag it and push.")
    assert registry.load_skill("assistant", "repo.release")["version"] == 2
    assert manage(action="delete", skill_id="repo.release")["ok"]
    assert "repo.release" not in skills.catalog()


def test_patching_a_shipped_skill_makes_a_lane_override(lane, registry, auto_mode):
    out = manage(action="patch", skill_id="coding.debug", old="Reproduce the failure", new="Reproduce the failure twice")
    assert out["ok"] and skills.catalog()["coding.debug"].source == "lane"
    assert not manage(action="delete", skill_id="bob.orientation")["ok"]


def test_bad_input_is_refused_without_writing(lane, auto_mode):
    assert "unknown tools" in manage(action="create", skill_id="x.y", summary="s", body="b",
                                     required_tools=["no_such_tool"])["error"]
    assert not manage(action="create", skill_id="Bad Id", summary="s", body="b")["ok"]
    assert not (lane / "skills").exists() or not any((lane / "skills").iterdir())


def test_ask_mode_waits_for_the_owner(lane, monkeypatch):
    async def ask():
        return "ask"
    asked = []

    async def question(text, choices):
        asked.append(text)
        return "No"
    monkeypatch.setattr(skill_tools, "_mode", ask)
    monkeypatch.setattr("core.tools.ask._ask_question", question)
    out = manage(action="create", skill_id="x.y", summary="s", body="body text")
    assert not out["ok"] and "did not approve" in out["error"]
    assert asked and "x.y" in asked[0] and "+body text" in asked[0]
    assert "x.y" not in skills.catalog()


def test_skill_view_tool_reads_disk_skills(lane, registry):
    token = _skill_face_id.set("builder")
    try:
        loaded = json.loads(skill_view.invoke({"skill_id": "coding.debug"}))
    finally:
        _skill_face_id.reset(token)
    assert loaded["ok"] and "Reproduce" in loaded["body"]
