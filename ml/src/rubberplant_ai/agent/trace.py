"""Trajectory records, PNG artifact persistence, and JSONL logger (BP.4 §4.3)."""

from __future__ import annotations

import json
import math
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ..bridge import ExecutionBudget
from ..clients import ImagePart, Message, TextPart, Usage
from .extractor import ExtractKind, TurnKind

FinalStatus = Literal["accepted", "refined", "repaired", "failed"]

_UNSAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")
_TRACE_WRITE_LOCK = threading.Lock()


def sanitize_task_id(task_id: str) -> str:
    """Sanitize `task_id` into a safe single-segment filename stem."""
    cleaned = _UNSAFE_ID_RE.sub("_", task_id).strip("._")
    cleaned = cleaned.replace("..", "_")
    if not cleaned:
        return "task"
    return cleaned[:80]


def serialize_messages(
    messages: Sequence[Message],
    *,
    image_paths: Sequence[str | None] | None = None,
) -> list[dict[str, Any]]:
    """Convert `Message` sequence into JSON-safe trace entries without raw image blobs."""
    serialized: list[dict[str, Any]] = []
    img_idx = 0
    for msg in messages:
        parts_out: list[dict[str, Any]] = []
        for part in msg.parts:
            if isinstance(part, TextPart):
                parts_out.append({"type": "text", "text": part.text})
            elif isinstance(part, ImagePart):
                path_ref = (
                    image_paths[img_idx]
                    if image_paths is not None and img_idx < len(image_paths)
                    else None
                )
                img_idx += 1
                parts_out.append(
                    {
                        "type": "image",
                        "mime_type": part.mime_type,
                        "bytes": len(part.data),
                        "path": path_ref,
                    }
                )
        serialized.append({"role": msg.role, "parts": parts_out})
    return serialized


def _usage_to_dict(usage: Usage) -> dict[str, int]:
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cached_tokens": usage.cached_tokens,
    }


def _budget_to_dict(budget: ExecutionBudget | None) -> dict[str, int | str | None] | None:
    if budget is None:
        return None
    return {
        "max_modules": budget.max_modules,
        "max_primitives": budget.max_primitives,
    }


@dataclass(frozen=True, slots=True)
class TurnRecord:
    """Recorded telemetry and artifacts for a single LLM call in the 3-turn loop."""

    turn: int
    kind: TurnKind
    messages: list[dict[str, Any]]
    raw_output: str
    thinking: str | None
    extract_kind: ExtractKind
    extracted_rp: str | None
    extract_error: str | None
    verification_status: str | None
    warnings: list[str]
    diagnostics: list[str]
    stats: dict[str, Any] | None
    png_path: str | None
    foreground_pixels: int | None
    usage: Usage
    latency_ms: float
    check_ok: bool = False
    stats_ok: bool = False
    render_ok: bool = False
    draft_candidates: list[dict[str, Any]] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "turn": self.turn,
            "kind": self.kind,
            "messages": self.messages,
            "raw_output": self.raw_output,
            "thinking": self.thinking,
            "extract_kind": self.extract_kind,
            "extracted_rp": self.extracted_rp,
            "extract_error": self.extract_error,
            "verification_status": self.verification_status,
            "check_ok": self.check_ok,
            "stats_ok": self.stats_ok,
            "render_ok": self.render_ok,
            "warnings": list(self.warnings),
            "diagnostics": list(self.diagnostics),
            "stats": self.stats,
            "png_path": self.png_path,
            "foreground_pixels": self.foreground_pixels,
            "usage": _usage_to_dict(self.usage),
            "latency_ms": self.latency_ms,
        }
        if self.draft_candidates is not None:
            payload["draft_candidates"] = self.draft_candidates
        return payload


@dataclass(frozen=True, slots=True)
class AgentResult:
    """Complete result and trajectory for one `edit` or `generate` agent run."""

    task_id: str
    mode: Literal["edit", "generate"]
    model: str
    provider: str
    supports_vision: bool
    instruction: str
    starter_source: str | None
    starter_stats: dict[str, Any] | None
    turns: list[TurnRecord] = field(default_factory=list)
    final_rp: str | None = None
    final_stats: dict[str, Any] | None = None
    final_status: FinalStatus = "failed"
    final_ok: bool = False
    best_valid_rp: str | None = None
    best_valid_turn: int | None = None
    best_valid_stats: dict[str, Any] | None = None
    total_usage: Usage = field(default_factory=Usage)
    total_latency_ms: float = 0.0
    estimated_usd: float | None = None
    engine_seed: int | None = None
    model_seed: int | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    thinking_level: str | None = None
    budget: ExecutionBudget | None = None
    contact_sheet_size: int | None = None
    prompt_pack_hash: str | None = None
    draft_candidates: int = 1
    draft_retry_temperature: float | None = None

    def selected_rp(self, *, best_valid: bool = False) -> str | None:
        """Return `final_rp` by default, or fallback to `best_valid_rp` when opt-in."""
        if best_valid and not self.final_ok and self.best_valid_rp is not None:
            return self.best_valid_rp
        return self.final_rp

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "mode": self.mode,
            "model": self.model,
            "provider": self.provider,
            "supports_vision": self.supports_vision,
            "instruction": self.instruction,
            "starter_source": self.starter_source,
            "starter_stats": self.starter_stats,
            "turns": [t.to_dict() for t in self.turns],
            "final_rp": self.final_rp,
            "final_stats": self.final_stats,
            "final_status": self.final_status,
            "final_ok": self.final_ok,
            "best_valid_rp": self.best_valid_rp,
            "best_valid_turn": self.best_valid_turn,
            "best_valid_stats": self.best_valid_stats,
            "total_usage": _usage_to_dict(self.total_usage),
            "total_latency_ms": self.total_latency_ms,
            "estimated_usd": self.estimated_usd,
            "engine_seed": self.engine_seed,
            "model_seed": self.model_seed,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "thinking_level": self.thinking_level,
            "budget": _budget_to_dict(self.budget),
            "contact_sheet_size": self.contact_sheet_size,
            "prompt_pack_hash": self.prompt_pack_hash,
            "draft_candidates": self.draft_candidates,
            "draft_retry_temperature": self.draft_retry_temperature,
        }


def save_png_artifact(
    artifacts_dir: Path,
    task_id: str,
    filename: str,
    png_bytes: bytes,
    *,
    run_id: str | None = None,
) -> Path:
    """Persist a contact-sheet PNG artifact under `<artifacts_dir>/<safe_task_id>/[<run_id>/]`."""
    safe_id = sanitize_task_id(task_id)
    target_dir = artifacts_dir / safe_id
    if run_id is not None:
        target_dir = target_dir / sanitize_task_id(run_id)
    target_dir = target_dir.resolve()
    root_resolved = artifacts_dir.resolve()
    if not target_dir.is_relative_to(root_resolved):
        raise ValueError(f"artifact path escaped artifacts_dir: {target_dir}")
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / filename
    if out_path.exists():
        stem = out_path.stem
        suffix = out_path.suffix
        counter = 1
        while True:
            candidate = target_dir / f"{stem}_{counter}{suffix}"
            if not candidate.exists():
                out_path = candidate
                break
            counter += 1
    out_path.write_bytes(png_bytes)
    return out_path


def _sanitize_json(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _sanitize_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_json(v) for v in value]
    if isinstance(value, tuple):
        return [_sanitize_json(v) for v in value]
    return value


def append_trajectory_jsonl(path: Path, result: AgentResult) -> None:
    """Append one `AgentResult` record as a single LF-terminated JSON line."""
    line = json.dumps(
        _sanitize_json(result.to_dict()),
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    with _TRACE_WRITE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line + "\n")


__all__ = [
    "AgentResult",
    "FinalStatus",
    "TurnRecord",
    "append_trajectory_jsonl",
    "sanitize_task_id",
    "save_png_artifact",
    "serialize_messages",
]
