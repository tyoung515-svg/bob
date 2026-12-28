"""Turn telemetry (FB F8): where the context goes, and which tools earn their place.

Per model call, ``breakdown`` splits what is sent into system text, the
conversation, tool results and tool schemas (characters; ~4 per token). Per
turn, ``ToolStats`` counts calls, failures, time and result sizes per tool, and
whether each call went through the catalog dispatcher or a hot binding. Stats
go to the turn's event stream and to a monthly JSONL file in the lane
(names and numbers only, never arguments or content). ``summarize`` reads those
files and suggests hot-set changes: catalog tools used often should be hot,
hot tools never used could move to the catalog.

    python -m core.tools.telemetry [lane-root]
"""
from __future__ import annotations

import json
import os
import time
from collections import defaultdict
from pathlib import Path

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

CHARS_PER_TOKEN = 4


def _chars(message) -> int:
    content = message.content
    if isinstance(content, str):
        size = len(content)
    else:
        size = len(json.dumps(content, default=str))
    calls = getattr(message, "tool_calls", None)
    if calls:
        size += len(json.dumps(calls, default=str))
    return size


def schema_chars(tools) -> int:
    from langchain_core.utils.function_calling import convert_to_openai_tool
    total = 0
    for item in tools:
        try:
            total += len(json.dumps(convert_to_openai_tool(item)))
        except Exception:
            continue
    return total


def breakdown(messages, tool_schema_chars: int) -> dict:
    parts = {"system_chars": 0, "conversation_chars": 0, "tool_result_chars": 0, "tool_call_chars": 0}
    for message in messages:
        size = _chars(message)
        if isinstance(message, SystemMessage):
            parts["system_chars"] += size
        elif isinstance(message, ToolMessage):
            parts["tool_result_chars"] += size
        elif isinstance(message, AIMessage) and message.tool_calls:
            parts["tool_call_chars"] += size
        else:
            parts["conversation_chars"] += size
    parts["tool_schema_chars"] = tool_schema_chars
    total = sum(parts.values())
    parts["total_chars"] = total
    parts["estimated_tokens"] = total // CHARS_PER_TOKEN
    return parts


class ToolStats:
    def __init__(self, face_id: str, backend: str, hot: set[str]):
        self.face_id, self.backend, self.hot = face_id, backend, set(hot)
        self.tools: dict[str, dict] = defaultdict(lambda: {"calls": 0, "failed": 0, "ms": 0, "result_chars": 0,
                                                            "model_chars": 0, "via_catalog": 0})
        self.model_calls = 0
        self.peak_estimated_tokens = 0
        self.pruned = 0
        # Context hygiene (O1b): what was stubbed, and how often it was needed again.
        self.hygiene = {"stubbed_arguments": 0, "prune_fires": 0, "prune_failed": 0, "stub_rereads": 0,
                        "stub_recalls": 0, "ledger_handles": 0, "ledger_rereads": 0, "ledger_failed": 0}
        self.stubbed_handles: set[str] = set()
        self.stubbed_calls: set[str] = set()
        self.offered_handles: set[str] = set()

    def stubbed(self, report: dict) -> None:
        self.pruned += report.get("results", 0)
        self.hygiene["stubbed_arguments"] += report.get("arguments", 0)
        self.hygiene["prune_fires"] += 1 if report.get("reason") else 0
        self.stubbed_handles.update(report.get("handles") or ())
        self.stubbed_calls.update(report.get("calls") or ())

    def offered(self, handles) -> None:
        """Handles listed in the ledger note sent with this turn."""
        self.offered_handles.update(handles)
        self.hygiene["ledger_handles"] = len(self.offered_handles)

    def regret(self, name: str, args, key: str | None) -> None:
        """Count a call that fetches again what a stub or an earlier turn's ledger had cleared."""
        if name == "result_read" and isinstance(args, dict):
            handle = args.get("handle")
            if handle in self.stubbed_handles:
                self.hygiene["stub_rereads"] += 1
            elif handle in self.offered_handles:
                self.hygiene["ledger_rereads"] += 1
        elif key is not None and key in self.stubbed_calls:
            self.hygiene["stub_recalls"] += 1

    def model_call(self, parts: dict) -> None:
        self.model_calls += 1
        self.peak_estimated_tokens = max(self.peak_estimated_tokens, parts.get("estimated_tokens", 0))

    def tool(self, name: str, ok: bool, ms: int, result_chars: int, model_chars: int, via_catalog: bool) -> None:
        row = self.tools[name]
        row["calls"] += 1
        row["failed"] += 0 if ok else 1
        row["ms"] += ms
        row["result_chars"] += result_chars
        row["model_chars"] += model_chars
        row["via_catalog"] += 1 if via_catalog else 0

    def record(self) -> dict:
        return {"type": "tool_stats", "at": int(time.time()), "face": self.face_id, "backend": self.backend,
                "model_calls": self.model_calls, "peak_estimated_tokens": self.peak_estimated_tokens,
                "pruned_results": self.pruned, **self.hygiene, "hot": sorted(self.hot), "tools": dict(self.tools)}


def _dir() -> Path | None:
    root = os.environ.get("BOB_LANE_ROOT")
    if not root:
        return None
    return Path(root) / "telemetry"


def save(record: dict) -> None:
    """Append one turn's numbers to the lane's monthly file. Never raises."""
    if os.environ.get("BOB_TELEMETRY") == "0":
        return
    folder = _dir()
    if folder is None:
        return
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / time.strftime("tool-stats-%Y-%m.jsonl", time.gmtime(record.get("at", time.time())))
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")
    except OSError:
        pass


HYGIENE_KEYS = ("pruned_results", "stubbed_arguments", "prune_fires", "prune_failed", "stub_rereads",
                "stub_recalls", "ledger_handles", "ledger_rereads", "ledger_failed")
# Above this share of stubs fetched again, the stubbing is too eager for the face (OPEN1 §3.8 item 6).
REREAD_ALERT = 0.15


def reread_rates(hygiene: dict) -> dict:
    """The regret metric: how often stubbed or ledger-listed results were needed again."""
    stubbed = hygiene.get("pruned_results", 0) + hygiene.get("stubbed_arguments", 0)
    again = hygiene.get("stub_rereads", 0) + hygiene.get("stub_recalls", 0)
    offered = hygiene.get("ledger_handles", 0)
    return {"stub_reread_rate": round(again / stubbed, 4) if stubbed else None,
            "ledger_reread_rate": round(hygiene.get("ledger_rereads", 0) / offered, 4) if offered else None}


_MEDIANS: dict[tuple, int | None] = {}


def median_model_calls(face_id: str) -> int | None:
    """Median model calls per tool-loop turn for *face_id* this month and last (None without data)."""
    folder = _dir()
    if folder is None or not folder.exists():
        return None
    paths = sorted(folder.glob("tool-stats-*.jsonl"))[-2:]
    try:
        key = (face_id, tuple((str(p), p.stat().st_mtime_ns) for p in paths))
    except OSError:
        return None
    if key in _MEDIANS:
        return _MEDIANS[key]
    calls = []
    for path in paths:
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("face") == face_id and not row.get("helper") and not row.get("workflow"):
                    calls.append(int(row.get("model_calls") or 0))
        except OSError:
            continue
    calls.sort()
    result = calls[len(calls) // 2] if calls else None
    _MEDIANS.clear()
    _MEDIANS[key] = result
    return result


def summarize(folder: Path, min_turns: int = 20) -> dict:
    """Aggregate saved turns into per-tool use and hot-set suggestions."""
    per_face: dict[str, dict] = defaultdict(lambda: {"turns": 0, "model_calls": 0, "peak_tokens": [],
                                                     "hot": set(), "tools": defaultdict(lambda: defaultdict(int)),
                                                     "hygiene": defaultdict(int)})
    for path in sorted(Path(folder).glob("tool-stats-*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            face = per_face[row.get("face", "?")]
            face["turns"] += 1
            face["model_calls"] += row.get("model_calls", 0)
            face["peak_tokens"].append(row.get("peak_estimated_tokens", 0))
            face["hot"] |= set(row.get("hot", []))
            for key in HYGIENE_KEYS:
                face["hygiene"][key] += row.get(key, 0) or 0
            for name, stats in row.get("tools", {}).items():
                for key, value in stats.items():
                    face["tools"][name][key] += value
                face["tools"][name]["turns_used"] += 1
    out = {}
    for face_id, face in per_face.items():
        turns = face["turns"]
        tools = {name: dict(stats) for name, stats in face["tools"].items()}
        peaks = sorted(face["peak_tokens"])
        hygiene = dict(face["hygiene"])
        rates = reread_rates(hygiene)
        suggestions = []
        if turns >= min_turns:
            for name, stats in tools.items():
                share = stats["turns_used"] / turns
                if name not in face["hot"] and stats.get("via_catalog", 0) and share >= 0.15:
                    suggestions.append(f"make {name} hot: used through the catalog in {share:.0%} of turns")
                if stats["calls"] and stats["failed"] / stats["calls"] >= 0.3:
                    suggestions.append(f"check {name}: {stats['failed']} of {stats['calls']} calls failed")
            for name in sorted(face["hot"] - set(tools)):
                suggestions.append(f"{name} is hot but unused in {turns} turns; it could move to the catalog")
            if rates["stub_reread_rate"] is not None and rates["stub_reread_rate"] > REREAD_ALERT:
                suggestions.append(f"stubs come back too often ({rates['stub_reread_rate']:.0%} were read or run "
                                   "again): raise chat.history.keep_rounds or chat.history.stub_min_chars for this face")
        out[face_id] = {"turns": turns, "model_calls": face["model_calls"],
                        "median_peak_tokens": peaks[len(peaks) // 2] if peaks else 0,
                        "max_peak_tokens": peaks[-1] if peaks else 0,
                        "hygiene": {**hygiene, **rates},
                        "tools": dict(sorted(tools.items(), key=lambda kv: -kv[1]["calls"])),
                        "suggestions": suggestions if turns >= min_turns else
                        [f"only {turns} turns recorded; suggestions start at {min_turns}"]}
    return out


if __name__ == "__main__":  # pragma: no cover - operator helper
    import sys
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(os.environ.get("BOB_LANE_ROOT", "."))
    print(json.dumps(summarize(root / "telemetry"), indent=2))
