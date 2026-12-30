"""
BoBClaw Core — Face / Role registry

Loads YAML profiles selected by the effective deployment roster and exposes them
through a typed Pydantic model with fast dict-based lookups.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

import hashlib
import re
import threading

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.roster import get_roster
from core.lane_config import configured_mode, get_lane, LaneConfigurationError

_REFRESH_LOCK = threading.RLock()

# Disallowed abstract labels that never match a registered native or MCP tool ID.
# Profiles must use real tool IDs (or an honest empty list) in allowed_tools.
FANTASY_TOOL_LABELS: frozenset[str] = frozenset(
    {"code", "files", "shell", "search", "docs", "email", "browser"}
)


class _UniqueLoader(yaml.SafeLoader):
    """Reject duplicate mapping keys rather than silently replacing policy."""


def _unique_mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if key in result:
            raise ValueError(f"Duplicate YAML key: {key}")
        result[key] = loader.construct_object(value_node)
    return result


_UniqueLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping
)


# ─── Pydantic model ───────────────────────────────────────────────────────────

class Skill(BaseModel):
    """Embedded procedure; only its summary is exposed during discovery."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    version: Literal[1]
    summary: str = Field(min_length=1, max_length=512)
    required_tools: list[str]
    operations: list[str]
    body: str = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def safe_id(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*", value):
            raise ValueError("invalid skill id")
        return value

    @field_validator("version", mode="before")
    @classmethod
    def supported_version(cls, value):
        if type(value) is not int or value != 1:
            raise ValueError("unsupported skill version")
        return value

    @field_validator("body")
    @classmethod
    def bounded_body(cls, value: str) -> str:
        if not value.strip() or len(value.encode("utf-8")) > 32 * 1024:
            raise ValueError("skill body must be nonempty and at most 32 KiB")
        return value

    @field_validator("summary")
    @classmethod
    def nonblank_summary(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("empty skill summary")
        return value

    @field_validator("required_tools", "operations")
    @classmethod
    def valid_names(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values) or any(
            not re.fullmatch(r"[a-z][a-z0-9_.-]*", v) for v in values
        ):
            raise ValueError("invalid or duplicate skill dependency/operation")
        return values


class Face(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skills: list[Skill] = Field(default_factory=list)
    allowed_skills: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_skills(self):
        ids = [skill.id for skill in self.skills]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate skill ids")
        for skill_id in self.allowed_skills:
            Skill.safe_id(skill_id)
        if len(set(self.allowed_skills)) != len(self.allowed_skills):
            raise ValueError("duplicate allowed_skills")
        if not set(self.allowed_skills) <= set(ids):
            raise ValueError("allowed_skills references missing skill")
        return self

    id: str
    name: str
    avatar: str = "🤖"
    system_prompt: str
    preferred_backend: str = Field(default_factory=lambda: get_roster().defaults.face_preferred_backend)
    allowed_tools: list[str] = Field(default_factory=list)
    core_tools: list[str] = Field(default_factory=list)
    tool_loop_max_rounds: int | None = Field(default=None, ge=1, le=9223372036854775807)
    escalation_backend: str = Field(default_factory=lambda: get_roster().defaults.face_escalation_backend)
    ui_theme: str = "grey"
    # ── Display metadata (U2, Decision D10) ──
    # Friendly, human-readable presentation fields consumed by UI surfaces (the
    # G1 ``/capabilities`` payload, the Simple/Pro mode picker). ALL optional and
    # DISPLAY-ONLY: they never enter prompt assembly (the face's only prompt
    # contribution is ``system_prompt``). Absent ⇒ a consumer falls back to ``id``.
    #   display_name — a normie-facing name (no vendor/backend jargon).
    #   blurb        — a one-line description of what the face does.
    #   simple_slot  — plain-language Simple-mode slot (e.g. quick | think_hard |
    #                  team_of_experts) driving §6's mode picker with NO hardcoded
    #                  app-side map; None ⇒ the face is not surfaced in Simple mode.
    display_name: Optional[str] = None
    blurb: Optional[str] = None
    simple_slot: Optional[str] = None
    # ── Teammate marker (hermes-iface-2 wave 2) ──
    # True ⇒ the face is eligible as a named teammate in the Bots pane. Like the
    # fields above it is display-only and never enters prompt assembly. The bot
    # roster filters on this OR ``simple_slot`` presence (see ``is_teammate``).
    bot: bool = False
    # ── JOAT v0: role/tier dimension (apex|worker|critic) ──
    # Orthogonal to which face answers (_select_face is unchanged). Optional so
    # every existing profile still loads. The `teams.resolve` layer maps
    # (role, context) → backend; with NO active team it ignores role entirely and
    # returns this face's preferred_backend (byte-for-byte today's answer).
    # Literal gives membership validation for free (pydantic rejects other values).
    role: Optional[Literal["apex", "worker", "critic"]] = None
    # ── Claude Code posture (C2) ──
    # CLI-flag policy fed to the ``claude_code`` backend per face. Translated to
    # argv by ``ClaudeCodeClient._posture_flags`` (e.g. permission_mode,
    # allowed_tools, scratch_dir). Empty for non-CC faces.
    cc_posture: dict = Field(default_factory=dict)
    # ── Antigravity (agy) posture ──
    # Policy fed to the ``agy_code`` backend per face: ``model``, ``mode``
    # (``scratch_write`` ⇒ read the repo), ``add_dirs``, ``allow_tools``. Empty
    # for non-agy faces.
    agy_posture: dict = Field(default_factory=dict)
    # ── Codex (codex_code) posture ──
    # Policy fed to the ``codex_code`` backend per face: ``profile`` (glm|deepseek|
    # qwen) or ``model`` (a litellm model name), ``mode`` (``scratch_write`` ⇒ read
    # the repo), ``brief``, ``add_dirs``. Empty for non-codex faces. The fan-out
    # threads only ``model`` (via dispatch→worker model_override); the planner tier
    # reads the full posture. Empty for non-codex faces.
    codex_posture: dict = Field(default_factory=dict)
    # ── Pi (pi_code) posture ──
    # Policy fed to the ``pi_code`` agentic backend per face: ``model`` (a
    # ``provider/id`` string, e.g. ``zai/glm-5.3`` | ``deepseek/deepseek-v4-flash`` |
    # ``minimax/MiniMax-M3``), ``tools`` (bool ⇒ enable the read/edit/bash loop),
    # ``cwd``, ``extra_args``. The fan-out threads only ``model`` (via
    # dispatch→worker model_override). Empty for non-pi faces.
    pi_posture: dict = Field(default_factory=dict)
    # ── Spawn-context descriptor (intake 2026-07-18) ──
    # Optional per-face override for CLI-subprocess spawns (claude_code /
    # agy_code / codex_code / kimi_cli): ``template`` (basename under
    # config/spawn_contexts/), ``position``, ``role``, ``project_access``
    # (True ⇒ the spawn keeps repo briefing/read grants — the explicit opt-in;
    # e.g. planner-cc-edit genuinely needs the repo). Absent ⇒ the dispatch
    # path's defaults apply (clean scratch). See core/spawn_context.py.
    spawn_context: dict = Field(default_factory=dict)
    # ── Critic gate (handoff 008, LKS v3.1 rule 16) ──
    critic_backend: Optional[str] = None
    critic_prompt_template: Optional[str] = None

    @field_validator("system_prompt")
    @classmethod
    def system_prompt_non_empty(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("system_prompt must not be empty")
        return stripped

    @field_validator("id")
    @classmethod
    def id_non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("id must not be empty")
        return v.strip()

    @field_validator("allowed_tools")
    @classmethod
    def allowed_tools_no_fantasy_labels(cls, v: list[str]) -> list[str]:
        """Reject abstract capability labels that do not gate real tools."""
        offenders = [t for t in v if t in FANTASY_TOOL_LABELS]
        if offenders:
            raise ValueError(
                f"allowed_tools contains fantasy labels with no registered tool: "
                f"{', '.join(offenders)}"
            )
        return v

    @field_validator("critic_backend")
    @classmethod
    def critic_backend_known(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            from core.config import MAX_WORKER_USD_BY_BACKEND
            if v not in MAX_WORKER_USD_BY_BACKEND:
                raise ValueError(f"critic_backend {v!r} is not a known backend")
        return v

    @field_validator("critic_prompt_template")
    @classmethod
    def critic_prompt_has_placeholders(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            if "{subtask_text}" not in v or "{worker_output}" not in v:
                raise ValueError("critic_prompt_template must contain {subtask_text} and {worker_output}")
        return v

    @property
    def is_teammate(self) -> bool:
        """True for faces eligible for the bot roster: ``bot: true`` OR any
        ``simple_slot`` (Simple-mode faces are already teammate-shaped)."""
        return self.bot or self.simple_slot is not None


class FaceSummary(BaseModel):
    id: str
    name: str
    avatar: str
    preferred_backend: str
    ui_theme: str
    # Display metadata (U2/D10) — carried onto the compact summary so it reaches
    # ``/api/faces`` and, in turn, the gateway ``/capabilities`` payload. Optional;
    # null when the face does not populate them.
    display_name: Optional[str] = None
    blurb: Optional[str] = None
    simple_slot: Optional[str] = None
    bot: bool = False  # teammate marker (phase 2) — must reach /api/faces for the roster


# ─── Registry ─────────────────────────────────────────────────────────────────

class FaceRegistry:
    """Loads and indexes Face profiles from a YAML profiles directory."""

    def __init__(self, profiles_dir: Optional[Path] = None) -> None:
        self._dir = Path(profiles_dir) if profiles_dir is not None else get_roster().profiles_path
        self._faces: dict[str, Face] = {}
        self._lane_managed = profiles_dir is None and configured_mode()
        self._lane_signature = None
        if profiles_dir is None and configured_mode():
            self._refresh_lane()
            return
        self._load_all()

    def _refresh_lane(self) -> None:
        # One reload at a time: a second thread must never see the list half loaded.
        with _REFRESH_LOCK:
            self._refresh_lane_locked()

    def _refresh_lane_locked(self) -> None:
        if not self._lane_managed:
            return
        lane = get_lane()
        from core.agent_models import snapshot
        revision, assignments = snapshot()
        signature = (lane.root, id(lane), lane.default_backend, revision, tuple(lane.backends.items()))
        if signature == self._lane_signature:
            return
        self._faces.clear()
        # Publish only a fully validated layer. A bad overlay never falls back to
        # the shipped face, including on subsequent reads after an exception.
        try:
            self._load_all()
            overlay = lane.owned_path("profiles")
            if overlay is None:
                raise LaneConfigurationError("lane profiles directory escapes lane root")
            if overlay.exists():
                self._load_all(overlay, overlay=True, lane=lane)
        except Exception:
            self._faces.clear()
            self._lane_signature = None
            raise
        for face in self._faces.values():
            face.preferred_backend = assignments.get(face.id, {}).get('backend') or lane.default_backend or ''
            if face.preferred_backend == "codex_code" and "codex_code" in lane.backends:
                face.codex_posture = {"profile": lane.values.get("CODEX_PROFILE", "gpt")}
                model = assignments.get(face.id, {}).get('model') or lane.backends["codex_code"].model
                if model:
                    face.codex_posture["model"] = model
        self._lane_signature = signature

    # ── loading ───────────────────────────────────────────────────────────────

    def _load_all(self, directory: Path | None = None, *, overlay=False, lane=None) -> None:
        """Parse every *.yaml / *.yml file in the profiles directory."""
        directory = directory if directory is not None else self._dir
        if not directory.is_dir():
            raise FileNotFoundError(
                f"Faces profiles directory not found: {directory}"
            )
        seen = set()
        for path in sorted([*directory.glob("*.yaml"), *directory.glob("*.yml")]):
            if lane is not None and lane.owned_path(str(path)) is None:
                raise LaneConfigurationError(f"lane face profile escapes lane root: {path.name}")
            self._load_file(path, overlay=overlay, seen=seen)

    def _load_file(self, path: Path, *, overlay=False, seen=None) -> None:
        with path.open("r", encoding="utf-8") as fh:
            raw = yaml.load(fh, Loader=_UniqueLoader)
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid face profile (expected mapping): {path}")
        face_id = raw.get("id", path.stem)
        if overlay and face_id in self._faces:
            raw.setdefault("core_tools", self._faces[face_id].core_tools)
        try:
            from core.execution.limits import face_rounds
            # Only missing values receive a new default. Explicit install values
            # are never identified by comparing their number to an old default.
            if face_id in {'assistant', 'planner', 'builder'} and 'tool_loop_max_rounds' not in raw:
                raw['tool_loop_max_rounds'] = face_rounds(face_id)
            face = Face.model_validate(raw)
            if configured_mode():
                self._validate_registered_tools(face)
        except ValueError as exc:
            raise LaneConfigurationError(f"Face {face_id!r} configuration error ({path}): {exc}") from exc
        if face.id in (seen or set()) or (face.id in self._faces and not overlay):
            raise ValueError(f"Duplicate face id: {face.id}")
        if seen is not None:
            seen.add(face.id)
        self._faces[face.id] = face

    @staticmethod
    def _validate_registered_tools(face: Face) -> None:
        from core.tools.registry import registered_tool_names
        # Synchronous profile loading cannot claim unqueried MCP schemas exist.
        registered = registered_tool_names()
        unknown = set(face.allowed_tools) - registered
        if unknown:
            raise ValueError(f"unregistered allowed_tools: {', '.join(sorted(unknown))}")
        for skill in face.skills:
            missing = set(skill.required_tools) - (set(face.allowed_tools) & registered)
            if missing:
                raise ValueError(f"skill {skill.id!r} required_tools unavailable or forbidden: "
                                 + ", ".join(sorted(missing)))

    # ── public API ────────────────────────────────────────────────────────────

    def get_face(self, face_id: str) -> Face:
        """Return the Face for *face_id*, or raise KeyError."""
        self._refresh_lane()
        try:
            return self._faces[face_id]
        except KeyError:
            raise KeyError(f"Unknown face id: '{face_id}'") from None

    def list_faces(self) -> list[FaceSummary]:
        """Return lightweight summaries of all loaded faces."""
        self._refresh_lane()
        return [
            FaceSummary(
                id=f.id,
                name=f.name,
                avatar=f.avatar,
                preferred_backend=f.preferred_backend,
                ui_theme=f.ui_theme,
                display_name=f.display_name,
                blurb=f.blurb,
                simple_slot=f.simple_slot,
                bot=f.bot,
            )
            for f in self._faces.values()
        ]

    def disk_skills(self, face_id: str) -> dict:
        """FB F5: disk skills this face may load (visible to it, tools available)."""
        from core.skills import catalog
        tools = set(self.get_allowed_tools(face_id))
        return {s.id: s for s in catalog().values()
                if s.visible_to(face_id) and set(s.required_tools) <= tools}

    def find_skill(self, face_id: str, skill_id: str):
        """The skill a face would load by this id (disk wins over face YAML), or None."""
        disk = self.disk_skills(face_id).get(skill_id)
        if disk is not None:
            return disk
        face = self.get_face(face_id)
        return next((s for s in face.skills if s.id == skill_id and s.id in face.allowed_skills), None)

    def list_skills(self, face_id: str) -> list[dict]:
        face = self.get_face(face_id)
        disk = self.disk_skills(face_id)
        rows = [dict(skill_id=s.id, version=s.version, summary=s.summary)
                for s in face.skills if s.id in face.allowed_skills and s.id not in disk]
        rows += [dict(skill_id=s.id, version=s.version, summary=s.summary, source=s.source)
                 for s in sorted(disk.values(), key=lambda s: s.id)]
        return rows

    def load_skill(self, face_id: str, skill_id: str, version: int | None = None) -> dict:
        disk = self.disk_skills(face_id).get(skill_id)
        if disk is not None:
            if version is not None and (type(version) is not int or version != disk.version):
                raise ValueError("unknown skill or unsupported version")
            return dict(ok=True, skill_id=disk.id, version=disk.version, sha256=disk.sha256,
                        body=disk.body, operations=list(disk.operations), source=disk.source)
        face = self.get_face(face_id)
        if skill_id not in face.allowed_skills:
            raise PermissionError("skill not allowed")
        skill = next((s for s in face.skills if s.id == skill_id), None)
        if skill is None or (version is not None and
                             (type(version) is not int or version != skill.version)):
            raise ValueError("unknown skill or unsupported version")
        from core.tools.registry import NATIVE_TOOLS, PIPE_OPERATIONS
        # Unknown dependencies are refused, including unavailable pipe adapters.
        if any(t not in face.allowed_tools or t not in NATIVE_TOOLS
               for t in skill.required_tools):
            raise PermissionError("required tool unavailable or forbidden")
        if "pipe_call" in skill.required_tools and (
                not skill.operations or any(op not in PIPE_OPERATIONS for op in skill.operations)):
            raise PermissionError("required pipe operation unavailable")
        return dict(ok=True, skill_id=skill.id, version=skill.version,
                    sha256=hashlib.sha256(skill.body.encode("utf-8")).hexdigest(),
                    body=skill.body, operations=list(skill.operations))

    def get_system_prompt(self, face_id: str) -> str:
        """Return the full system prompt for *face_id*."""
        return self.get_face(face_id).system_prompt

    def get_allowed_tools(self, face_id: str) -> list[str]:
        """Return the allowed tool names for *face_id*."""
        tools = list(self.get_face(face_id).allowed_tools)
        from core.tools.workflows import WORKFLOW_TOOLS, WORKFLOW_READ_NAMES
        workflow_names = {t.name for t in WORKFLOW_TOOLS}
        permitted = ([t.name for t in WORKFLOW_TOOLS] if face_id in {'assistant', 'planner'}
                     else WORKFLOW_READ_NAMES if face_id == 'orchestrator' else [])
        tools = [name for name in tools if name not in workflow_names or name in permitted]
        if 'memory_recall' in tools and 'memory_notebook' not in tools:
            # One read permission: whoever may search the owner's memory may also list its notebook.
            # Owner-edited agent files on an install name only memory_recall.
            tools.insert(tools.index('memory_recall') + 1, 'memory_notebook')
        tools.extend(name for name in permitted if name not in tools)
        if "bob_guide" not in tools:
            tools.append("bob_guide")
        from core.lane_config import configured_mode
        if configured_mode():
            from core.tools.pc_tools import PC_TOOL_NAMES, WINDOW_FACES, WINDOW_TOOL_NAMES
            own = WINDOW_TOOL_NAMES if face_id in WINDOW_FACES else []
            tools.extend(name for name in [*PC_TOOL_NAMES, *own] if name not in tools)
            from core.linked_server import linked_tools
            tools.extend(t.name for t in linked_tools() if t.name not in tools)
        from core.agent_models import TOOL_NAMES
        from core.execution.timer_context import current as timer_authority
        from core.execution.workflow_context import current
        from core.tools.wakes import WAKE_TOOL_NAMES
        from core.tools.look import LOOK_TOOL_NAMES
        from core.tools.shared_work import WORK_NAMES
        tools = [name for name in tools if name not in TOOL_NAMES]
        tools = [name for name in tools if name not in WAKE_TOOL_NAMES]
        tools = [name for name in tools if name not in LOOK_TOOL_NAMES | WORK_NAMES]
        if current.get() is None and timer_authority.get() is not None:
            tools.extend(sorted(WAKE_TOOL_NAMES))
            tools.extend(sorted(LOOK_TOOL_NAMES | WORK_NAMES))
        if configured_mode() and face_id == 'assistant' and current.get() is None:
            tools.extend(sorted(TOOL_NAMES))
        # FB F1/F7: any face with a tool loop can page a shortened result and do exact maths.
        if any(name != 'bob_guide' for name in tools):
            from core.tools.compute import UNIVERSAL_TOOL_NAMES
            tools.extend(name for name in UNIVERSAL_TOOL_NAMES if name not in tools)
        return tools

    def all_faces(self) -> list[Face]:
        """Return every loaded Face (full models, not summaries).

        Used by the routing-view endpoint, which needs ``role`` + ``allowed_tools``
        per face to call ``teams.resolve``. Ordered by id for stable output.
        """
        self._refresh_lane()
        return [self._faces[fid] for fid in sorted(self._faces)]

    def teammate_faces(self) -> list[Face]:
        """Return the bot roster: faces where ``is_teammate`` holds
        (``bot: true`` OR any ``simple_slot``). Ordered by id for stable output.
        """
        return [f for f in self.all_faces() if f.is_teammate]

    def __len__(self) -> int:
        self._refresh_lane()
        return len(self._faces)

    def __contains__(self, face_id: str) -> bool:
        self._refresh_lane()
        return face_id in self._faces


# ─── Module-level singleton accessor ──────────────────────────────────
_DEFAULT_REGISTRY: Optional["FaceRegistry"] = None


_DEFAULT_REGISTRY_FILE: Optional[Path] = None


def get_registry() -> "FaceRegistry":
    """One default factory for HTTP, routing and bridge. Explicit injection is allowed.

    The selected manifest is cached per process; a changed selector builds a new
    registry (useful in embedded applications/tests). File edits require restart.
    """
    global _DEFAULT_REGISTRY, _DEFAULT_REGISTRY_FILE
    roster = get_roster()
    key = ("lane", get_lane().root, id(get_lane())) if configured_mode() else roster.file
    if _DEFAULT_REGISTRY is None or _DEFAULT_REGISTRY_FILE != key:
        _DEFAULT_REGISTRY = FaceRegistry()
        _DEFAULT_REGISTRY_FILE = key
    return _DEFAULT_REGISTRY


def get_default_registry() -> "FaceRegistry":
    """Compatibility accessor for routing callers; uses the shared factory."""
    return get_registry()
