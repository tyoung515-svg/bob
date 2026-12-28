"""Skills on disk (FB F5): shipped ``core/skills/<id>/SKILL.md`` plus lane ``skills/<id>/SKILL.md``.

A SKILL.md is YAML front matter between ``---`` lines, then a Markdown body::

    ---
    id: coding.debug
    version: 1
    summary: Reproduce, narrow, fix the root cause, verify
    faces: [builder, fixer]          # or "all"
    required_tools: [fs_read, fs_search]
    ---
    1. Reproduce the failure first ...

Lane skills override shipped ones with the same id and are re-read whenever a
file under the lane folder changes (no restart). Face YAML skills keep working;
a disk skill with the same id wins, so the owner (or Bob) can improve one.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml

SHIPPED = Path(__file__).resolve().parent
ID = re.compile(r"[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*")
MAX_BODY = 32 * 1024
INDEX_SUMMARY = 100
_LOCK = threading.Lock()
_CACHE: dict = {}


@dataclass(frozen=True)
class DiskSkill:
    id: str
    version: int
    summary: str
    body: str
    faces: tuple[str, ...] | str
    required_tools: tuple[str, ...]
    operations: tuple[str, ...] = ()
    source: str = "shipped"
    path: str = ""
    extra: dict = field(default_factory=dict, compare=False)

    @property
    def sha256(self):
        return hashlib.sha256(self.body.encode("utf-8")).hexdigest()

    def visible_to(self, face_id: str) -> bool:
        return self.faces == "all" or face_id in self.faces


def lane_dir() -> Path | None:
    try:
        from core.lane_config import configured_mode, get_lane
        if configured_mode():
            return get_lane().owned_path("skills")
    except Exception:
        pass
    root = os.environ.get("BOB_LANE_ROOT")
    return Path(root) / "skills" if root else None


def parse(text: str, *, source: str, path: str = "") -> DiskSkill:
    if not text.startswith("---"):
        raise ValueError("SKILL.md must start with --- front matter")
    try:
        _, front, body = re.split(r"(?m)^---\s*$", text, maxsplit=2)
    except ValueError:
        raise ValueError("SKILL.md front matter is not closed with ---") from None
    meta = yaml.safe_load(front) or {}
    if not isinstance(meta, dict):
        raise ValueError("front matter must be a mapping")
    known = {"id", "version", "summary", "faces", "required_tools", "operations", "tags", "name", "description"}
    skill_id = meta.get("id") or meta.get("name")
    if not isinstance(skill_id, str) or not ID.fullmatch(skill_id):
        raise ValueError("invalid skill id")
    version = meta.get("version", 1)
    if type(version) is not int or version < 1:
        raise ValueError("version must be a positive integer")
    summary = meta.get("summary") or meta.get("description")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 512:
        raise ValueError("summary must be 1-512 characters")
    body = body.strip("\n")
    if not body.strip() or len(body.encode("utf-8")) > MAX_BODY:
        raise ValueError("body must be nonempty and at most 32 KiB")
    faces = meta.get("faces", "all")
    if faces != "all":
        if not isinstance(faces, list) or not all(isinstance(f, str) and f for f in faces):
            raise ValueError('faces must be "all" or a list of face ids')
        faces = tuple(faces)
    names = []
    for key in ("required_tools", "operations"):
        value = meta.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9_.-]*", v)
                                                  for v in value) or len(set(value)) != len(value):
            raise ValueError(f"invalid {key}")
        names.append(tuple(value))
    return DiskSkill(skill_id, version, summary.strip(), body, faces, names[0], names[1], source, path,
                     {k: v for k, v in meta.items() if k not in known})


def render(skill_id: str, summary: str, body: str, faces, required_tools, version: int = 1) -> str:
    meta = {"id": skill_id, "version": version, "summary": summary,
            "faces": faces if faces == "all" else list(faces), "required_tools": list(required_tools)}
    return "---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip() + "\n---\n" + body.strip("\n") + "\n"


def _scan(folder: Path | None):
    if folder is None or not folder.is_dir():
        return ()
    out = []
    for path in sorted(folder.glob("*/SKILL.md")):
        try:
            stat = path.stat()
        except OSError:
            continue
        out.append((str(path), stat.st_mtime_ns, stat.st_size))
    return tuple(out)


def catalog() -> dict[str, DiskSkill]:
    """id -> skill, lane over shipped. Broken files are skipped (see problems())."""
    lane = lane_dir()
    signature = (_scan(SHIPPED), str(lane), _scan(lane))
    with _LOCK:
        if _CACHE.get("signature") == signature:
            return _CACHE["skills"]
        skills, problems = {}, []
        for source, folder in (("shipped", SHIPPED), ("lane", lane)):
            for path, _, _ in (_scan(folder) if folder else ()):
                try:
                    skill = parse(Path(path).read_text(encoding="utf-8"), source=source, path=path)
                    if Path(path).parent.name != skill.id:
                        raise ValueError("folder name must equal the skill id")
                except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
                    problems.append({"path": path, "error": str(exc)})
                    continue
                skills[skill.id] = skill
        _CACHE.update(signature=signature, skills=skills, problems=problems)
        return skills


def problems() -> list[dict]:
    catalog()
    return list(_CACHE.get("problems", []))


def write(skill_id: str, text: str) -> Path:
    folder = lane_dir()
    if folder is None:
        raise PermissionError("this install has no lane folder for skills")
    if not ID.fullmatch(skill_id):
        raise ValueError("invalid skill id")
    target = folder / skill_id / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".SKILL.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return target


def remove(skill_id: str) -> bool:
    folder = lane_dir()
    if folder is None or not ID.fullmatch(skill_id):
        return False
    target = folder / skill_id / "SKILL.md"
    if not target.exists():
        return False
    target.unlink()
    try:
        target.parent.rmdir()
    except OSError:
        pass
    return True


def diff(skill_id: str, before: str, after: str) -> str:
    return "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                        fromfile=f"a/skills/{skill_id}/SKILL.md", tofile=f"b/skills/{skill_id}/SKILL.md"))
