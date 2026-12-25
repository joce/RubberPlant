"""Frozen §5.3 JSONL schema loader, per-message `train` loss masking, and truncation gates.

Designed to run with zero `torch`/`unsloth`/`trl` imports at module load time so offline
unit tests execute cleanly inside the lightweight `ml/` UV environment.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import re
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rubberplant_ai.agent.prompts import load_prompt_pack
from rubberplant_ai.bench.schema import (
    AssertionSpec,
    SilhouetteBandRatioAssertion,
    SilhouetteWidthRatioAssertion,
    TaskCategory,
)
from rubberplant_ai.synth.tokens import (
    THINK_CLOSE_TAG,
    THINK_OPEN_TAG,
    parse_sft_thinking_message,
)

IGNORE_INDEX = -100
DEFAULT_SFT_MAX_SEQ_LENGTH = 12288
DEFAULT_GRPO_MAX_PROMPT_LENGTH = 8192

SftTaskKind = Literal["param_edit", "struct_edit", "generation", "repair", "critique"]
MessageRole = Literal["system", "user", "assistant"]

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CLOSING_TURN_TOKENS: tuple[str, ...] = (
    "<|im_end|>",
    "<|eot_id|>",
    "<end_of_turn>",
    "</s>",
    "<|endoftext|>",
)


class LossMaskAlignmentError(ValueError):
    """Raised when per-message `train` spans cannot be aligned unambiguously."""


class TruncationError(ValueError):
    """Raised when one or more training examples exceed the configured token limit."""

    def __init__(self, message: str, *, offenders: Sequence[tuple[str, int]]) -> None:
        super().__init__(message)
        self.offenders: tuple[tuple[str, int], ...] = tuple(offenders)


def _reject_nonfinite_json_constant(constant: str) -> Any:
    raise ValueError(f"JSON non-finite numeric constant is forbidden: {constant!r}")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = val
    return out


def _strict_json_loads(line: str) -> Any:
    return json.loads(
        line,
        parse_constant=_reject_nonfinite_json_constant,
        object_pairs_hook=_reject_duplicate_json_keys,
    )


class TextPartSpec(BaseModel):
    """Text segment within a §5.3 message."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["text"] = "text"
    text: str

    @field_validator("text")
    @classmethod
    def _check_text(cls, value: str) -> str:
        if not value:
            raise ValueError("text part must be non-empty")
        return value


class ImagePartSpec(BaseModel):
    """Relative or absolute image path reference within a §5.3 message."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["image"] = "image"
    path: str

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("image part path must be non-empty")
        return s


MessagePartSpec = Annotated[TextPartSpec | ImagePartSpec, Field(discriminator="type")]


class SftMessage(BaseModel):
    """One turn in an SFT multi-turn conversation with explicit `train` loss-masking flag."""

    model_config = ConfigDict(extra="forbid")

    role: MessageRole
    train: bool
    parts: list[MessagePartSpec]

    @field_validator("train", mode="before")
    @classmethod
    def _check_train_bool(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError(f"message 'train' must be a JSON boolean, got {type(value).__name__}")
        return value

    @model_validator(mode="after")
    def _check_turn_invariants(self) -> SftMessage:
        if not self.parts:
            raise ValueError("message parts must be non-empty")
        if self.role in ("system", "user") and self.train:
            raise ValueError(f"{self.role!r} message must have train=false, got train=true")
        if self.role != "user" and any(isinstance(p, ImagePartSpec) for p in self.parts):
            raise ValueError(f"image parts are only allowed in 'user' messages, not {self.role!r}")
        return self


class ChatMessage(BaseModel):
    """One prompt turn in a GRPO JSONL record (`prompt_messages`)."""

    model_config = ConfigDict(extra="forbid")

    role: MessageRole
    parts: list[MessagePartSpec]
    train: bool | None = None

    @field_validator("train", mode="before")
    @classmethod
    def _check_train_opt(cls, value: Any) -> bool | None:
        if value is None:
            return None
        if not isinstance(value, bool):
            raise ValueError(f"optional 'train' must be a bool, got {type(value).__name__}")
        return value

    @model_validator(mode="after")
    def _check_parts(self) -> ChatMessage:
        if not self.parts:
            raise ValueError("prompt message parts must be non-empty")
        if self.role in ("system", "user") and self.train is True:
            raise ValueError(f"{self.role!r} prompt message cannot set train=true")
        if self.role != "user" and any(isinstance(p, ImagePartSpec) for p in self.parts):
            raise ValueError(
                f"image parts are only allowed in 'user' prompt messages, not {self.role!r}"
            )
        return self


class Provenance(BaseModel):
    """Leakage-audit provenance attached to every SFT and GRPO record (§5.1 / §5.3)."""

    model_config = ConfigDict(extra="allow")

    origin: str
    source_family_ids: list[str]
    mutation_ops: list[str] = Field(default_factory=list)
    seed: int = 0

    @field_validator("origin")
    @classmethod
    def _check_origin(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("provenance.origin must be non-empty")
        return s

    @field_validator("source_family_ids")
    @classmethod
    def _check_families(cls, values: list[str]) -> list[str]:
        if not values:
            raise ValueError("provenance.source_family_ids must be non-empty")
        cleaned: list[str] = []
        for item in values:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("provenance.source_family_ids entries must be non-empty strings")
            cleaned.append(item.strip())
        return cleaned

    @field_validator("mutation_ops")
    @classmethod
    def _check_ops(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in values:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("provenance.mutation_ops entries must be non-empty strings")
            cleaned.append(item.strip())
        return cleaned

    @field_validator("seed", mode="before")
    @classmethod
    def _check_seed(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"provenance.seed must be an integer, got {type(value).__name__}")
        return value


class EstimatedTokens(BaseModel):
    """Optional token-budget accounting emitted by `rp-ai synth-build` (§5.3)."""

    model_config = ConfigDict(extra="allow")

    total: int
    vision: int = 0
    assistant_trained: int = 0

    @field_validator("total", "vision", "assistant_trained", mode="before")
    @classmethod
    def _check_non_neg_int(cls, value: Any, info: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"estimated_tokens.{info.field_name} must be an int >= 0")
        return value


class SftRecord(BaseModel):
    """Frozen §5.3 SFT JSONL record (`train.jsonl` / `sft_dev.jsonl`)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    schema_version: Literal[1]
    task_kind: SftTaskKind
    prompt_pack_version: Literal["v2"]
    prompt_pack_sha256: str
    messages: list[SftMessage]
    provenance: Provenance
    estimated_tokens: EstimatedTokens | None = None

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("SftRecord.id must be non-empty")
        return s

    @field_validator("prompt_pack_sha256")
    @classmethod
    def _check_sha256(cls, value: str) -> str:
        s = value.strip()
        if not _SHA256_RE.fullmatch(s):
            raise ValueError(f"prompt_pack_sha256 must be 64 lowercase hex chars, got {value!r}")
        return s

    @model_validator(mode="after")
    def _check_messages(self) -> SftRecord:
        if len(self.messages) < 3:
            raise ValueError(
                f"SftRecord {self.id!r} must contain at least system, user, and assistant turns"
            )
        if self.messages[0].role != "system":
            raise ValueError(
                f"SftRecord {self.id!r} must start with a 'system' turn, "
                f"got {self.messages[0].role!r}"
            )
        if not any(m.role == "assistant" and m.train for m in self.messages):
            raise ValueError(
                f"SftRecord {self.id!r} must have at least one assistant message with train=true"
            )
        return self


class GrpoRecord(BaseModel):
    """Frozen §5.3 GRPO JSONL record (`grpo_train.jsonl`)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    schema_version: Literal[1]
    category: TaskCategory
    prompt_pack_version: Literal["v2"]
    prompt_pack_sha256: str
    base_dir: str
    prompt_messages: list[ChatMessage]
    starter_source: str | None = None
    starter_stats: dict[str, Any] | None = None
    seed: int = 0
    assertions: list[AssertionSpec]
    provenance: Provenance
    estimated_tokens: EstimatedTokens | None = None

    @field_validator("id", "base_dir")
    @classmethod
    def _check_non_empty(cls, value: str, info: Any) -> str:
        s = value.strip()
        if not s:
            raise ValueError(f"GrpoRecord.{info.field_name} must be non-empty")
        return s

    @field_validator("prompt_pack_sha256")
    @classmethod
    def _check_sha256(cls, value: str) -> str:
        s = value.strip()
        if not _SHA256_RE.fullmatch(s):
            raise ValueError(f"prompt_pack_sha256 must be 64 lowercase hex chars, got {value!r}")
        return s

    @field_validator("seed", mode="before")
    @classmethod
    def _check_seed(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"GrpoRecord.seed must be an integer, got {type(value).__name__}")
        return value

    @model_validator(mode="after")
    def _check_grpo_contract(self) -> GrpoRecord:
        if len(self.prompt_messages) < 2:
            raise ValueError(
                f"GrpoRecord {self.id!r} prompt_messages must contain at least system + user turns"
            )
        if self.prompt_messages[0].role != "system":
            raise ValueError(
                f"GrpoRecord {self.id!r} prompt_messages must begin with 'system', "
                f"got {self.prompt_messages[0].role!r}"
            )
        if self.prompt_messages[-1].role != "user":
            raise ValueError(
                f"GrpoRecord {self.id!r} prompt_messages must end with 'user', "
                f"got {self.prompt_messages[-1].role!r}"
            )
        if self.category in ("param_edit", "struct_edit"):
            if not self.starter_source or not self.starter_source.strip():
                raise ValueError(
                    f"edit GrpoRecord {self.id!r} requires non-empty starter_source"
                )
        elif self.starter_source is not None:
            raise ValueError(
                f"generation GrpoRecord {self.id!r} must set starter_source=null"
            )
        if not self.assertions:
            raise ValueError(f"GrpoRecord {self.id!r} must define at least one assertion")
        for idx, assertion in enumerate(self.assertions):
            if isinstance(
                assertion, (SilhouetteWidthRatioAssertion, SilhouetteBandRatioAssertion)
            ) or assertion.kind.startswith("silhouette_"):
                raise ValueError(
                    f"GrpoRecord {self.id!r} assertions[{idx}] uses viewer-only "
                    f"{assertion.kind!r}, which is forbidden in headless CLI-only GRPO (§5.1/§6.3)"
                )
        if not any(a.role == "target" for a in self.assertions):
            raise ValueError(
                f"GrpoRecord {self.id!r} must include at least one role='target' assertion"
            )
        return self


def _resolve_expected_pack_sha256(
    *,
    expected_prompt_pack_sha256: str | None,
    verify_prompt_pack: bool,
    repo_root: Path | None,
) -> str | None:
    if expected_prompt_pack_sha256 is not None:
        return expected_prompt_pack_sha256.strip()
    if verify_prompt_pack:
        return load_prompt_pack(repo_root=repo_root, version="v2").sha256
    return None


def load_sft_jsonl(
    path: str | Path,
    *,
    expected_prompt_pack_sha256: str | None = None,
    verify_prompt_pack: bool = False,
    repo_root: Path | None = None,
    max_records: int | None = None,
) -> list[SftRecord]:
    """Load and strictly validate a §5.3 SFT JSONL file (`train.jsonl` / `sft_dev.jsonl`)."""
    jsonl_path = Path(path)
    expected_sha = _resolve_expected_pack_sha256(
        expected_prompt_pack_sha256=expected_prompt_pack_sha256,
        verify_prompt_pack=verify_prompt_pack,
        repo_root=repo_root,
    )
    records: list[SftRecord] = []
    seen_ids: set[str] = set()

    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                payload = _strict_json_loads(stripped)
            except ValueError as exc:
                raise ValueError(f"{jsonl_path}:{line_no}: invalid JSON: {exc}") from exc
            try:
                record = SftRecord.model_validate(payload)
            except Exception as exc:
                raise ValueError(
                    f"{jsonl_path}:{line_no}: invalid SftRecord: {exc}"
                ) from exc
            if record.id in seen_ids:
                raise ValueError(f"{jsonl_path}:{line_no}: duplicate record id {record.id!r}")
            if expected_sha is not None and record.prompt_pack_sha256 != expected_sha:
                raise ValueError(
                    f"{jsonl_path}:{line_no}: record {record.id!r} prompt_pack_sha256 "
                    f"{record.prompt_pack_sha256!r} != expected v2 SHA-256 {expected_sha!r}"
                )
            seen_ids.add(record.id)
            records.append(record)
            if max_records is not None and len(records) >= max_records:
                break

    if not records:
        raise ValueError(f"{jsonl_path}: JSONL file contains 0 records")
    return records


def load_grpo_jsonl(
    path: str | Path,
    *,
    expected_prompt_pack_sha256: str | None = None,
    verify_prompt_pack: bool = False,
    repo_root: Path | None = None,
    max_records: int | None = None,
) -> list[GrpoRecord]:
    """Load and strictly validate a §5.3 GRPO JSONL file (`grpo_train.jsonl`)."""
    jsonl_path = Path(path)
    expected_sha = _resolve_expected_pack_sha256(
        expected_prompt_pack_sha256=expected_prompt_pack_sha256,
        verify_prompt_pack=verify_prompt_pack,
        repo_root=repo_root,
    )
    records: list[GrpoRecord] = []
    seen_ids: set[str] = set()

    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                payload = _strict_json_loads(stripped)
            except ValueError as exc:
                raise ValueError(f"{jsonl_path}:{line_no}: invalid JSON: {exc}") from exc
            try:
                record = GrpoRecord.model_validate(payload)
            except Exception as exc:
                raise ValueError(
                    f"{jsonl_path}:{line_no}: invalid GrpoRecord: {exc}"
                ) from exc
            if record.id in seen_ids:
                raise ValueError(f"{jsonl_path}:{line_no}: duplicate record id {record.id!r}")
            if expected_sha is not None and record.prompt_pack_sha256 != expected_sha:
                raise ValueError(
                    f"{jsonl_path}:{line_no}: record {record.id!r} prompt_pack_sha256 "
                    f"{record.prompt_pack_sha256!r} != expected v2 SHA-256 {expected_sha!r}"
                )
            seen_ids.add(record.id)
            records.append(record)
            if max_records is not None and len(records) >= max_records:
                break

    if not records:
        raise ValueError(f"{jsonl_path}: JSONL file contains 0 records")
    return records


def resolve_image_path(part_path: str, dataset_dir: Path | None) -> Path:
    """Resolve a message image path relative to `dataset_dir`, rejecting path escape."""
    raw = Path(part_path)
    if raw.is_absolute():
        resolved = raw.resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"missing image file: {resolved}")
        return resolved

    if dataset_dir is None:
        raise ValueError(
            f"dataset_dir is required to resolve relative image path {part_path!r}"
        )
    base = dataset_dir.resolve()
    resolved = (base / raw).resolve()
    if not resolved.is_relative_to(base):
        raise ValueError(f"relative image path {part_path!r} escapes dataset_dir {base}")
    if not resolved.is_file():
        raise FileNotFoundError(f"missing image file: {resolved}")
    return resolved


def _load_rgb_image(path: Path) -> Image.Image:
    with Image.open(path) as img:
        return img.convert("RGB")


def _extract_text_tokenizer(processor: Any) -> Any:
    tok = getattr(processor, "tokenizer", None)
    return tok if tok is not None else processor


def _apply_chat_template_safe(
    processor: Any,
    hf_messages: list[dict[str, Any]],
    *,
    add_generation_prompt: bool,
    enable_thinking: bool = False,
) -> str:
    """Call `apply_chat_template` with `enable_thinking=False` when supported."""
    target = processor if hasattr(processor, "apply_chat_template") else _extract_text_tokenizer(
        processor
    )
    fn = target.apply_chat_template
    kwargs: dict[str, Any] = {
        "tokenize": False,
        "add_generation_prompt": add_generation_prompt,
    }
    try:
        sig = inspect.signature(fn)
        accepts_kwargs = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        if accepts_kwargs or "enable_thinking" in sig.parameters:
            kwargs["enable_thinking"] = enable_thinking
    except (TypeError, ValueError):
        kwargs["enable_thinking"] = enable_thinking

    try:
        rendered = fn(hf_messages, **kwargs)
    except TypeError:
        kwargs.pop("enable_thinking", None)
        rendered = fn(hf_messages, **kwargs)

    if not isinstance(rendered, str):
        raise TypeError(f"apply_chat_template(..., tokenize=False) returned {type(rendered)!r}")
    return rendered


_EMPTY_THINK_PREFILL_CACHE: weakref.WeakKeyDictionary[Any, dict[bool, str]] = (
    weakref.WeakKeyDictionary()
)
_THINK_OPEN_PREFILL_CACHE: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()


def _detect_think_open_prefill(processor: Any) -> str:
    """Detect prompt-injected `<think>\\n` opening prefix when `enable_thinking=True`.

    Verified on Qwen3.5's Jinja `chat_template`:
    - `add_generation_prompt=True, enable_thinking=True` emits `<|im_start|>assistant\\n<think>\\n`.
    - `add_generation_prompt=False, enable_thinking=True` on a closed `<think>...\\n</think>`
      assistant turn also emits `<|im_start|>assistant\\n<think>\\n` before the scratchpad body,
      whereas omitting `</think>` triggers Jinja's empty-think injection.
    Probing with a CLOSED thinking assistant message detects the exact prompt-injected opening
    prefix (e.g. `"<think>\\n"`) so SFT masks it to `-100` while training `{think}\\n</think>...`.
    """
    try:
        if processor in _THINK_OPEN_PREFILL_CACHE:
            return _THINK_OPEN_PREFILL_CACHE[processor]
    except TypeError:
        pass

    probe_u = [{"role": "user", "content": [{"type": "text", "text": "probe"}]}]
    probe_ua = [
        {"role": "user", "content": [{"type": "text", "text": "probe"}]},
        {
            "role": "assistant",
            "content": [
                {
                    "type": "text",
                    "text": f"{THINK_OPEN_TAG}\nTHINK_PROBE\n{THINK_CLOSE_TAG}\n\nANSWER_PROBE",
                }
            ],
        },
    ]
    result = ""
    try:
        gen_str = _apply_chat_template_safe(
            processor, probe_u, add_generation_prompt=True, enable_thinking=True
        )
        full_str = _apply_chat_template_safe(
            processor, probe_ua, add_generation_prompt=False, enable_thinking=True
        )
    except Exception:
        gen_str = ""
        full_str = ""

    think_pos = full_str.find("THINK_PROBE")
    if think_pos >= 0:
        open_pos = full_str.rfind(THINK_OPEN_TAG, 0, think_pos)
        if open_pos >= 0:
            full_prefix = full_str[:think_pos]
            if (
                gen_str.startswith(full_str[:open_pos])
                and len(gen_str) > open_pos
                and full_prefix.startswith(gen_str)
            ):
                candidate = gen_str[open_pos:]
                if candidate.startswith(THINK_OPEN_TAG):
                    result = candidate

    with contextlib.suppress(TypeError):
        _THINK_OPEN_PREFILL_CACHE[processor] = result
    return result


def _detect_empty_think_prefill(processor: Any, *, enable_thinking: bool) -> str:
    """Detect if `enable_thinking=False` emits `<think>\\n\\n</think>\\n\\n` only on gen prompt.

    Some Qwen3/Qwen3.5 Jinja templates inject `<think>\\n\\n</think>\\n\\n` after
    `<|im_start|>assistant\\n` when `add_generation_prompt=True, enable_thinking=False`,
    but omit it on `add_generation_prompt=False` unless present in the assistant content.
    Returning that exact prefill lets SFT match inference token-for-token while still masking
    the prefill tokens to `-100`.
    """
    if enable_thinking:
        return ""
    cached_by_flag: dict[bool, str] | None = None
    try:
        cached_by_flag = _EMPTY_THINK_PREFILL_CACHE.get(processor)
        if cached_by_flag is not None and enable_thinking in cached_by_flag:
            return cached_by_flag[enable_thinking]
    except TypeError:
        cached_by_flag = None
    probe_u = [{"role": "user", "content": [{"type": "text", "text": "probe"}]}]
    probe_ua = [
        {"role": "user", "content": [{"type": "text", "text": "probe"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "ANSWER_PROBE"}]},
    ]
    result = ""
    try:
        gen_str = _apply_chat_template_safe(
            processor, probe_u, add_generation_prompt=True, enable_thinking=False
        )
        full_str = _apply_chat_template_safe(
            processor, probe_ua, add_generation_prompt=False, enable_thinking=False
        )
    except Exception:
        gen_str = ""
        full_str = ""

    idx = full_str.find("ANSWER_PROBE")
    if idx >= 0:
        full_prefix = full_str[:idx]
        if gen_str.startswith(full_prefix) and len(gen_str) > len(full_prefix):
            extra = gen_str[len(full_prefix) :]
            if "<think>" in extra and "</think>" in extra:
                result = extra
    try:
        if cached_by_flag is None:
            cached_by_flag = {}
            _EMPTY_THINK_PREFILL_CACHE[processor] = cached_by_flag
        cached_by_flag[enable_thinking] = result
    except TypeError:
        pass
    return result


def messages_to_hf_format(
    messages: Sequence[SftMessage | ChatMessage],
    *,
    dataset_dir: Path | None = None,
    load_images: bool = True,
    assistant_prefill: str = "",
) -> tuple[list[dict[str, Any]], list[Image.Image]]:
    """Convert §5.3 messages into Qwen3.5/HuggingFace multimodal chat dicts and RGB images."""
    hf_messages: list[dict[str, Any]] = []
    images: list[Image.Image] = []

    for msg in messages:
        content: list[dict[str, Any]] = []
        first_text = True
        for part in msg.parts:
            if isinstance(part, TextPartSpec):
                text = part.text
                if (
                    msg.role == "assistant"
                    and assistant_prefill
                    and first_text
                    and not text.startswith(assistant_prefill)
                ):
                    text = assistant_prefill + text
                first_text = False
                content.append({"type": "text", "text": text})
            else:
                img_path = resolve_image_path(part.path, dataset_dir)
                if load_images:
                    img = _load_rgb_image(img_path)
                    images.append(img)
                    content.append({"type": "image", "image": img})
                else:
                    content.append({"type": "image", "path": str(img_path)})
        hf_messages.append({"role": msg.role, "content": content})
    return hf_messages, images


def render_chat_template(
    processor: Any,
    messages: Sequence[SftMessage | ChatMessage],
    *,
    dataset_dir: Path | None = None,
    add_generation_prompt: bool = False,
    enable_thinking: bool = False,
    load_images: bool = True,
) -> tuple[str, list[Image.Image], list[dict[str, Any]], str]:
    """Render §5.3 messages with Qwen3.5 `enable_thinking` chat template."""
    # Never prepend empty-think prefill when `enable_thinking=True` (would corrupt train=False
    # historical turns and conflict with closed `<think>...</think>` trained turns).
    assistant_prefill = (
        ""
        if (add_generation_prompt or enable_thinking)
        else _detect_empty_think_prefill(processor, enable_thinking=False)
    )
    hf_messages, images = messages_to_hf_format(
        messages,
        dataset_dir=dataset_dir,
        load_images=load_images,
        assistant_prefill=assistant_prefill,
    )
    text = _apply_chat_template_safe(
        processor,
        hf_messages,
        add_generation_prompt=add_generation_prompt,
        enable_thinking=enable_thinking,
    )
    return text, images, hf_messages, assistant_prefill


def _to_int_list(value: Any) -> list[int]:
    if isinstance(value, list):
        if value and isinstance(value[0], list):
            return [int(x) for x in value[0]]
        return [int(x) for x in value]
    if hasattr(value, "tolist"):
        as_list = value.tolist()
        if isinstance(as_list, list) and as_list and isinstance(as_list[0], list):
            return [int(x) for x in as_list[0]]
        if isinstance(as_list, list):
            return [int(x) for x in as_list]
    raise TypeError(f"cannot convert {type(value)!r} to list[int]")


def _tokenize_text_only(processor: Any, text: str) -> list[int]:
    tok = _extract_text_tokenizer(processor)
    encoded = tok(text, add_special_tokens=False)
    if isinstance(encoded, Mapping):
        return _to_int_list(encoded["input_ids"])
    return _to_int_list(encoded.input_ids)


def _tokenize_full(
    processor: Any,
    text: str,
    images: list[Image.Image],
    *,
    return_tensors: Literal["pt", "list"] | None = None,
) -> tuple[dict[str, Any], list[int]]:
    rt_kw: dict[str, Any] = {"return_tensors": "pt"} if return_tensors == "pt" else {}
    if images:
        try:
            batch = processor(
                text=[text],
                images=images,
                text_kwargs={"add_special_tokens": False},
                padding=False,
                truncation=False,
                **rt_kw,
            )
        except TypeError:
            try:
                batch = processor(
                    text=[text],
                    images=images,
                    add_special_tokens=False,
                    padding=False,
                    truncation=False,
                    **rt_kw,
                )
            except TypeError:
                batch = processor(
                    text=[text], images=images, padding=False, truncation=False, **rt_kw
                )
    else:
        try:
            batch = processor(
                text=[text],
                text_kwargs={"add_special_tokens": False},
                padding=False,
                truncation=False,
                **rt_kw,
            )
        except TypeError:
            try:
                batch = processor(
                    text=[text],
                    add_special_tokens=False,
                    padding=False,
                    truncation=False,
                    **rt_kw,
                )
            except TypeError:
                try:
                    batch = processor(text=[text], padding=False, truncation=False, **rt_kw)
                except TypeError:
                    tok = _extract_text_tokenizer(processor)
                    batch = tok(
                        [text],
                        add_special_tokens=False,
                        padding=False,
                        truncation=False,
                        **rt_kw,
                    )

    out = dict(batch)
    full_ids = _to_int_list(out["input_ids"])
    return out, full_ids


def _get_special_vision_token_ids(processor: Any) -> set[int]:
    ids: set[int] = set()
    tok = _extract_text_tokenizer(processor)
    for obj in (processor, tok):
        for attr in (
            "image_token_id",
            "video_token_id",
            "vision_start_token_id",
            "vision_end_token_id",
        ):
            val = getattr(obj, attr, None)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                ids.add(val)
    if hasattr(tok, "convert_tokens_to_ids"):
        unk_id = getattr(tok, "unk_token_id", None)
        for token_str in ("<|image_pad|>", "<|vision_start|>", "<|vision_end|>", "<|video_pad|>"):
            try:
                tid = tok.convert_tokens_to_ids(token_str)
            except Exception:
                continue
            if isinstance(tid, int) and tid >= 0 and tid != unk_id:
                ids.add(tid)
    return ids


def _get_image_pad_token_id(processor: Any) -> int | None:
    tok = _extract_text_tokenizer(processor)
    for obj in (processor, tok):
        val = getattr(obj, "image_token_id", None)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            return val
    if hasattr(tok, "convert_tokens_to_ids"):
        unk_id = getattr(tok, "unk_token_id", None)
        try:
            tid = tok.convert_tokens_to_ids("<|image_pad|>")
            if isinstance(tid, int) and tid >= 0 and tid != unk_id:
                return tid
        except Exception:
            pass
    return None


def _build_text_to_full_index_map(
    text_only_ids: list[int],
    full_ids: list[int],
    image_pad_id: int | None,
) -> list[int] | None:
    """Build exact boundary mapping `map[t_idx] = full_idx` for `0 <= t_idx <= len(text_only_ids)`.

    Each single `image_pad_id` in `text_only_ids` corresponds to a contiguous run of `>= 1`
    copies of `image_pad_id` in `full_ids`, while all non-image tokens match 1-for-1.
    Returns `None` if `full_ids` does not follow run-length image expansion.
    """
    if text_only_ids == full_ids:
        return list(range(len(full_ids) + 1))

    if image_pad_id is None:
        return None

    boundary_map: list[int] = []
    fi = 0
    n_full = len(full_ids)
    n_text = len(text_only_ids)

    for ti in range(n_text):
        boundary_map.append(fi)
        tok = text_only_ids[ti]
        if fi >= n_full or full_ids[fi] != tok:
            return None
        if tok == image_pad_id:
            # Consume the entire expanded run unless the next text_only token is also image_pad_id.
            next_is_pad = (ti + 1 < n_text) and (text_only_ids[ti + 1] == image_pad_id)
            if next_is_pad:
                fi += 1
            else:
                while fi < n_full and full_ids[fi] == image_pad_id:
                    fi += 1
        else:
            fi += 1

    if fi != n_full:
        return None
    boundary_map.append(n_full)
    return boundary_map


def _detect_closing_delimiter(suffix_char: str, processor: Any) -> str:
    tok = _extract_text_tokenizer(processor)
    candidates: list[str] = []
    eos_tok = getattr(tok, "eos_token", None)
    if isinstance(eos_tok, str) and eos_tok:
        candidates.append(eos_tok)
    for t in _CLOSING_TURN_TOKENS:
        if t not in candidates:
            candidates.append(t)
    for cand in candidates:
        if suffix_char.startswith(cand):
            return cand
    return ""


def _unique_sentinel(full_text: str, msg_idx: int) -> str:
    salt = 0
    while True:
        cand = f"__RP_TURN_MASK_SENTINEL_{msg_idx}_{salt}__"
        if cand not in full_text:
            return cand
        salt += 1


def _find_char_span_by_sentinel(
    processor: Any,
    hf_messages: list[dict[str, Any]],
    full_text: str,
    msg_idx: int,
    expected_body: str,
    *,
    assistant_prefill: str,
    enable_thinking: bool,
    is_trained_thinking: bool = False,
    think_open_prefill: str = "",
) -> tuple[int, int, str]:
    """Locate exact `(content_char_start, content_char_end, closing_delim)` in `full_text`."""
    if enable_thinking and is_trained_thinking:
        # Paired closed sentinel forces Qwen3.5 Jinja into its `</think>` branch instead of
        # unconditionally injecting `<think>\n\n</think>\n\n`.
        sent_think = _unique_sentinel(full_text, msg_idx * 2)
        sent_answer = _unique_sentinel(full_text + sent_think, msg_idx * 2 + 1)
        probe_messages = list(hf_messages)
        probe_messages[msg_idx] = {
            "role": "assistant",
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"{THINK_OPEN_TAG}\n{sent_think}\n{THINK_CLOSE_TAG}\n\n{sent_answer}"
                    ),
                }
            ],
        }
        probe_rendered = _apply_chat_template_safe(
            processor,
            probe_messages,
            add_generation_prompt=False,
            enable_thinking=True,
        )
        p_think = probe_rendered.find(sent_think)
        p_ans = probe_rendered.find(sent_answer)
        if (
            p_think < 0
            or probe_rendered.find(sent_think, p_think + 1) >= 0
            or p_ans < 0
            or probe_rendered.find(sent_answer, p_ans + 1) >= 0
            or p_ans <= p_think
        ):
            raise LossMaskAlignmentError(
                f"paired thinking sentinels for assistant message[{msg_idx}] did not occur "
                "uniquely in rendered template"
            )

        prefix_before_think = probe_rendered[:p_think]
        suffix_char = probe_rendered[p_ans + len(sent_answer) :]

        if think_open_prefill:
            if not prefix_before_think.endswith(think_open_prefill):
                raise LossMaskAlignmentError(
                    f"assistant message[{msg_idx}] rendered template prefix did not end with "
                    f"detected think_open_prefill {think_open_prefill!r}"
                )
            prefix_char = prefix_before_think
            if not expected_body.startswith(think_open_prefill):
                raise LossMaskAlignmentError(
                    f"assistant message[{msg_idx}] does not start with expected "
                    f"{think_open_prefill!r}"
                )
            expected_effective = expected_body[len(think_open_prefill) :]
        else:
            open_tag_prefix = f"{THINK_OPEN_TAG}\n"
            if not prefix_before_think.endswith(open_tag_prefix):
                raise LossMaskAlignmentError(
                    f"assistant message[{msg_idx}] rendered template prefix missing "
                    f"{open_tag_prefix!r}"
                )
            prefix_char = prefix_before_think[: -len(open_tag_prefix)]
            expected_effective = expected_body

        if not full_text.startswith(prefix_char):
            raise LossMaskAlignmentError(
                f"assistant message[{msg_idx}] thinking prefix mismatch between full and sentinel"
            )
        if suffix_char and not full_text.endswith(suffix_char):
            raise LossMaskAlignmentError(
                f"assistant message[{msg_idx}] thinking suffix mismatch between full and sentinel"
            )

        content_start = len(prefix_char)
        content_end = len(full_text) - len(suffix_char)
        extracted_body = full_text[content_start:content_end]
        if extracted_body != expected_effective:
            raise LossMaskAlignmentError(
                f"assistant message[{msg_idx}] thinking body mismatch: expected "
                f"{len(expected_effective)} chars, aligned {len(extracted_body)} chars"
            )
        closing_delim = _detect_closing_delimiter(suffix_char, processor)
        return content_start, content_end, closing_delim

    sentinel = _unique_sentinel(full_text, msg_idx)
    probe_messages = list(hf_messages)
    probe_text_val = f"{assistant_prefill}{sentinel}" if assistant_prefill else sentinel
    probe_messages[msg_idx] = {
        "role": "assistant",
        "content": [{"type": "text", "text": probe_text_val}],
    }
    probe_rendered = _apply_chat_template_safe(
        processor,
        probe_messages,
        add_generation_prompt=False,
        enable_thinking=enable_thinking,
    )

    first_pos = probe_rendered.find(sentinel)
    if first_pos < 0 or probe_rendered.find(sentinel, first_pos + 1) >= 0:
        raise LossMaskAlignmentError(
            f"sentinel for assistant message[{msg_idx}] did not occur uniquely in rendered template"
        )

    prefix_char = probe_rendered[:first_pos]
    suffix_char = probe_rendered[first_pos + len(sentinel) :]

    if not full_text.startswith(prefix_char):
        raise LossMaskAlignmentError(
            f"assistant message[{msg_idx}] prefix mismatch between full and sentinel renders"
        )
    if suffix_char and not full_text.endswith(suffix_char):
        raise LossMaskAlignmentError(
            f"assistant message[{msg_idx}] suffix mismatch between full and sentinel renders"
        )

    content_start = len(prefix_char)
    content_end = len(full_text) - len(suffix_char)
    extracted_body = full_text[content_start:content_end]

    expected_effective = expected_body
    if assistant_prefill and expected_effective.startswith(assistant_prefill):
        expected_effective = expected_effective[len(assistant_prefill) :]
        if not expected_effective:
            raise LossMaskAlignmentError(
                f"assistant message[{msg_idx}] contains only the empty-think prefill"
            )

    if extracted_body != expected_effective:
        # Real Qwen3.5 Jinja applies `|trim` (and some Qwen3 templates call `lstrip('\n')`).
        stripped_leading = expected_effective.lstrip("\n")
        stripped_both = expected_effective.strip()
        if (
            stripped_leading
            and extracted_body == stripped_leading
            and (assistant_prefill or prefix_char.endswith("\n"))
        ) or (stripped_both and extracted_body == stripped_both):
            pass
        else:
            raise LossMaskAlignmentError(
                f"assistant message[{msg_idx}] body mismatch: expected {len(expected_effective)} "
                f"chars, aligned {len(extracted_body)} chars"
            )

    closing_delim = _detect_closing_delimiter(suffix_char, processor)
    return content_start, content_end, closing_delim


def _align_char_span_to_text_tokens(
    processor: Any,
    full_text: str,
    text_only_ids: list[int],
    content_start: int,
    turn_close_end: int,
    msg_idx: int,
) -> tuple[int, int]:
    """Map character offsets `[content_start, turn_close_end)` to exact token indices."""
    prefix_ids = _tokenize_text_only(processor, full_text[:content_start])
    upto_close_ids = _tokenize_text_only(processor, full_text[:turn_close_end])

    # Fast exact prefix match (holds whenever special/newline boundaries do not BPE-merge).
    if (
        text_only_ids[: len(prefix_ids)] == prefix_ids
        and text_only_ids[: len(upto_close_ids)] == upto_close_ids
    ):
        start_tok = len(prefix_ids)
        end_tok = len(upto_close_ids)
        if start_tok >= end_tok:
            raise LossMaskAlignmentError(
                f"assistant message[{msg_idx}] aligned to empty token span [{start_tok}, {end_tok})"
            )
        return start_tok, end_tok

    # Fallback: use fast-tokenizer offset_mapping if available to handle rare BPE boundary merges.
    tok = _extract_text_tokenizer(processor)
    try:
        encoded = tok(full_text, add_special_tokens=False, return_offsets_mapping=True)
        offsets = encoded.get("offset_mapping") if isinstance(encoded, Mapping) else getattr(
            encoded, "offset_mapping", None
        )
    except Exception:
        offsets = None

    if offsets is not None:
        if offsets and isinstance(offsets[0], list):
            offsets = offsets[0]
        if len(offsets) == len(text_only_ids):
            start_tok = -1
            end_tok = -1
            for idx, (c0, c1) in enumerate(offsets):
                if start_tok < 0 and c1 > content_start:
                    start_tok = idx
                if c1 > c0 and c0 < turn_close_end:
                    end_tok = idx + 1
            if 0 <= start_tok < end_tok <= len(text_only_ids):
                return start_tok, end_tok

    raise LossMaskAlignmentError(
        f"assistant message[{msg_idx}] token boundaries could not be aligned cleanly "
        f"(prefix_len={len(prefix_ids)}, close_len={len(upto_close_ids)}, "
        f"total_len={len(text_only_ids)})"
    )


@dataclass(frozen=True, slots=True)
class LossMaskReport:
    """Detailed verification diagnostics for one tokenized & loss-masked SFT example."""

    record_id: str
    total_tokens: int
    unmasked_tokens: int
    masked_tokens: int
    trained_turn_indices: tuple[int, ...]
    trained_token_spans: tuple[tuple[int, int], ...]
    masked_assistant_turn_indices: tuple[int, ...]
    masked_assistant_token_spans: tuple[tuple[int, int], ...]
    vision_token_count: int


@dataclass(frozen=True, slots=True)
class MaskedSftExample:
    """Tokenized single SFT example with model inputs, exact `labels`, and audit report."""

    inputs: dict[str, Any]
    input_ids: list[int]
    labels: list[int]
    report: LossMaskReport


def _message_text(msg: SftMessage) -> str:
    return "".join(p.text for p in msg.parts if isinstance(p, TextPartSpec))


def build_sft_labels(
    record: SftRecord,
    processor: Any,
    *,
    dataset_dir: Path | None = None,
    enable_thinking: bool = False,
    return_tensors: Literal["pt", "list"] | None = None,
) -> MaskedSftExample:
    """Tokenize one §5.3 `SftRecord` and compute exact per-message `train` token labels.

    Invariants enforced loudly (raising `LossMaskAlignmentError` on any violation):
    - 100% of tokens from messages with `train == False` (system, user, expanded image vision
      tokens, assistant role headers, empty `<think>` prefill if injected, and faulted/under-shot
      Turn 1 assistant turns) are masked to `-100`.
    - 100% of content + closing turn/EOS tokens from assistant messages with `train == True`
      are unmasked (`labels[i] == input_ids[i]`).
    """
    # BP.6 §3.1 thinking-mode pre-conditions:
    # - Final message MUST be role='assistant' with train=True and canonical `<think>...</think>`.
    # - All non-final assistant turns MUST have train=False and ZERO `<think>`/`</think>` tags
    #   (matching Qwen3.5 Jinja's historical turn stripping and AgentRunner Turn-2 history).
    if enable_thinking:
        last_idx = len(record.messages) - 1
        if record.messages[last_idx].role != "assistant" or not record.messages[last_idx].train:
            raise LossMaskAlignmentError(
                f"record {record.id!r}: enable_thinking=True requires the final message to be "
                "a train=true assistant turn"
            )
        for idx, msg in enumerate(record.messages):
            if msg.role != "assistant":
                continue
            body_text = _message_text(msg)
            if idx != last_idx:
                if msg.train:
                    raise LossMaskAlignmentError(
                        f"record {record.id!r} message[{idx}]: enable_thinking=True requires "
                        "train=false on all non-final assistant turns"
                    )
                if THINK_OPEN_TAG in body_text or THINK_CLOSE_TAG in body_text:
                    raise LossMaskAlignmentError(
                        f"record {record.id!r} message[{idx}]: enable_thinking=True forbids "
                        "<think>/</think> tags in non-final assistant turns"
                    )
            else:
                _tb, _ab, think_err = parse_sft_thinking_message(
                    body_text, max_think_tokens=1_000_000
                )
                if think_err is not None:
                    raise LossMaskAlignmentError(
                        f"record {record.id!r} message[{idx}]: invalid thinking message: "
                        f"{think_err}"
                    )

    think_open_prefill = _detect_think_open_prefill(processor) if enable_thinking else ""

    full_text, images, hf_messages, assistant_prefill = render_chat_template(
        processor,
        record.messages,
        dataset_dir=dataset_dir,
        add_generation_prompt=False,
        enable_thinking=enable_thinking,
        load_images=True,
    )
    model_inputs, full_ids = _tokenize_full(
        processor, full_text, images, return_tensors=return_tensors
    )
    text_only_ids = _tokenize_text_only(processor, full_text)
    image_pad_id = _get_image_pad_token_id(processor)
    boundary_map = _build_text_to_full_index_map(text_only_ids, full_ids, image_pad_id)

    labels = [IGNORE_INDEX] * len(full_ids)
    trained_turn_indices: list[int] = []
    trained_spans: list[tuple[int, int]] = []
    masked_asst_indices: list[int] = []
    masked_asst_spans: list[tuple[int, int]] = []

    for idx, msg in enumerate(record.messages):
        if msg.role != "assistant":
            continue
        expected_body = _message_text(msg)
        c_start, c_end, closing_delim = _find_char_span_by_sentinel(
            processor,
            hf_messages,
            full_text,
            idx,
            expected_body,
            assistant_prefill=assistant_prefill,
            enable_thinking=enable_thinking,
            is_trained_thinking=(enable_thinking and msg.train),
            think_open_prefill=think_open_prefill,
        )
        if msg.train and not closing_delim:
            suffix_preview = full_text[c_end : c_end + 32]
            raise LossMaskAlignmentError(
                f"record {record.id!r} message[{idx}] (train=true) has no recognized closing "
                f"EOS/turn delimiter (suffix starts with {suffix_preview!r})"
            )
        turn_close_end = c_end + len(closing_delim)

        if boundary_map is not None:
            t_start, t_end = _align_char_span_to_text_tokens(
                processor, full_text, text_only_ids, c_start, turn_close_end, idx
            )
            f_start = boundary_map[t_start]
            f_end = boundary_map[t_end]
            # Verify mapped slice matches the exact non-image tokens from text_only_ids.
            if full_ids[f_start:f_end] != text_only_ids[t_start:t_end]:
                raise LossMaskAlignmentError(
                    f"record {record.id!r} message[{idx}] mapped full_ids slice diverged "
                    "from text_only_ids"
                )
        else:
            # Fallback when processor alters tokens beyond simple image_pad run expansion:
            # run full multimodal tokenization on prefixes up to content_start and turn_close_end.
            imgs_before = [
                _load_rgb_image(resolve_image_path(p.path, dataset_dir))
                for m in record.messages[:idx]
                for p in m.parts
                if isinstance(p, ImagePartSpec)
            ]
            _, pref_full = _tokenize_full(
                processor, full_text[:c_start], imgs_before, return_tensors=return_tensors
            )
            _, close_full = _tokenize_full(
                processor, full_text[:turn_close_end], imgs_before, return_tensors=return_tensors
            )
            if (
                full_ids[: len(pref_full)] != pref_full
                or full_ids[: len(close_full)] != close_full
            ):
                raise LossMaskAlignmentError(
                    f"record {record.id!r} message[{idx}] multimodal prefix alignment failed"
                )
            f_start = len(pref_full)
            f_end = len(close_full)

        if f_start >= f_end or f_start < 0 or f_end > len(full_ids):
            raise LossMaskAlignmentError(
                f"record {record.id!r} message[{idx}] produced invalid span [{f_start}, {f_end})"
            )

        if msg.train:
            # Spans must be strictly ordered and non-overlapping.
            if trained_spans and f_start < trained_spans[-1][1]:
                raise LossMaskAlignmentError(
                    f"record {record.id!r} overlapping trained spans at message[{idx}]"
                )
            for pos in range(f_start, f_end):
                labels[pos] = full_ids[pos]
            trained_turn_indices.append(idx)
            trained_spans.append((f_start, f_end))
        else:
            masked_asst_indices.append(idx)
            masked_asst_spans.append((f_start, f_end))

    # Strict post-conditions:
    expected_trained_turns = [
        i for i, m in enumerate(record.messages) if m.role == "assistant" and m.train
    ]
    if trained_turn_indices != expected_trained_turns:
        raise LossMaskAlignmentError(
            f"record {record.id!r}: trained turns {trained_turn_indices} != "
            f"expected {expected_trained_turns}"
        )

    # Confirm 0 overlap with masked assistant turns and 100% masked vision tokens.
    for m_start, m_end in masked_asst_spans:
        if any(labels[p] != IGNORE_INDEX for p in range(m_start, m_end)):
            raise LossMaskAlignmentError(
                f"record {record.id!r}: train=false assistant span [{m_start}, {m_end}) "
                "was not 100% masked to -100"
            )

    vision_ids = _get_special_vision_token_ids(processor)
    vision_count = 0
    for pos, tid in enumerate(full_ids):
        if tid in vision_ids:
            vision_count += 1
            if labels[pos] != IGNORE_INDEX:
                raise LossMaskAlignmentError(
                    f"record {record.id!r}: vision token id={tid} at pos={pos} was unmasked"
                )

    unmasked = sum(1 for v in labels if v != IGNORE_INDEX)
    masked = len(labels) - unmasked
    if unmasked == 0:
        raise LossMaskAlignmentError(f"record {record.id!r}: 0 unmasked training tokens")

    report = LossMaskReport(
        record_id=record.id,
        total_tokens=len(full_ids),
        unmasked_tokens=unmasked,
        masked_tokens=masked,
        trained_turn_indices=tuple(trained_turn_indices),
        trained_token_spans=tuple(trained_spans),
        masked_assistant_turn_indices=tuple(masked_asst_indices),
        masked_assistant_token_spans=tuple(masked_asst_spans),
        vision_token_count=vision_count,
    )
    return MaskedSftExample(
        inputs=model_inputs,
        input_ids=full_ids,
        labels=labels,
        report=report,
    )


def verify_loss_masking(
    records: Sequence[SftRecord],
    processor: Any,
    *,
    dataset_dir: Path | None = None,
    enable_thinking: bool = False,
) -> list[LossMaskReport]:
    """Run strict per-message loss-masking verification over `records`."""
    reports: list[LossMaskReport] = []
    for rec in records:
        example = build_sft_labels(
            rec,
            processor,
            dataset_dir=dataset_dir,
            enable_thinking=enable_thinking,
        )
        reports.append(example.report)
    return reports


@dataclass(frozen=True, slots=True)
class LengthAuditSummary:
    """Summary statistics from `verify_zero_truncation` or `verify_grpo_prompt_lengths`."""

    count: int
    max_allowed: int
    min_tokens: int
    mean_tokens: float
    max_tokens: int
    max_record_id: str


def _probe_image_token_delta(
    processor: Any,
    img_path: Path,
    *,
    enable_thinking: bool,
) -> int | None:
    """Measure exact extra token count added by one image of `img_path`'s dimensions."""
    try:
        img = _load_rgb_image(img_path)
        probe_msgs = [{"role": "user", "content": [{"type": "image", "image": img}]}]
        probe_text = _apply_chat_template_safe(
            processor,
            probe_msgs,
            add_generation_prompt=False,
            enable_thinking=enable_thinking,
        )
        text_ids = _tokenize_text_only(processor, probe_text)
        _, full_ids = _tokenize_full(processor, probe_text, [img])
        delta = len(full_ids) - len(text_ids)
        return delta if delta >= 0 else None
    except Exception:
        return None


def _batch_tokenize_text_lengths(processor: Any, texts: Sequence[str]) -> list[int]:
    """Compute exact text-only token counts using batched Rust tokenization when available."""
    tok = _extract_text_tokenizer(processor)
    out: list[int] = []
    chunk_size = 256
    for start in range(0, len(texts), chunk_size):
        chunk = list(texts[start : start + chunk_size])
        try:
            encoded = tok(chunk, add_special_tokens=False)
            raw_ids = encoded["input_ids"] if isinstance(encoded, Mapping) else encoded.input_ids
            if (
                isinstance(raw_ids, list)
                and len(raw_ids) == len(chunk)
                and all(isinstance(seq, (list, tuple)) for seq in raw_ids)
            ):
                chunk_lens = [len(seq) for seq in raw_ids]
                out.extend(chunk_lens)
                continue
        except Exception:
            pass
        for txt in chunk:
            out.append(len(_tokenize_text_only(processor, txt)))
    return out


def _measure_sequence_lengths(
    records: Sequence[Any],
    *,
    get_id: Callable[[Any], str],
    get_messages: Callable[[Any], Sequence[SftMessage | ChatMessage]],
    processor: Any,
    dataset_dir: Path | None,
    add_generation_prompt: bool,
    enable_thinking: bool,
) -> list[tuple[str, int]]:
    """Compute exact multimodal token lengths with a cross-checked `(w, h)` image-delta cache.

    In Qwen2/3/3.5-VL processors, vision token count depends solely on image `(width, height)`.
    Probing each distinct `(w, h)` once (reading only PNG/image headers on repeated files; full
    pixel decode occurs during collation), batch-tokenizing rendered text, and cross-checking
    representative + longest records with full `_tokenize_full` yields bit-exact lengths ~50x
    faster on 6,000-record runs, automatically falling back to full per-record tokenization if
    any cross-check diverges (including text-only BOS/EOS discrepancies).
    """
    delta_by_size: dict[tuple[int, int], int] = {}
    size_by_path: dict[Path, tuple[int, int]] = {}
    first_idx_by_size: dict[tuple[int, int], int] = {}
    rendered_texts: list[str] = []
    img_deltas: list[int] = []
    img_counts: list[int] = []
    fast_ok = True

    for idx, rec in enumerate(records):
        msgs = get_messages(rec)
        img_paths = [
            resolve_image_path(part.path, dataset_dir)
            for msg in msgs
            for part in msg.parts
            if isinstance(part, ImagePartSpec)
        ]
        img_sizes: list[tuple[int, int]] = []
        for path in img_paths:
            sz = size_by_path.get(path)
            if sz is None:
                with Image.open(path) as im:
                    sz = (int(im.size[0]), int(im.size[1]))
                size_by_path[path] = sz
            img_sizes.append(sz)
            first_idx_by_size.setdefault(sz, idx)
            if sz not in delta_by_size:
                delta = _probe_image_token_delta(processor, path, enable_thinking=enable_thinking)
                if delta is None:
                    fast_ok = False
                    break
                delta_by_size[sz] = delta
        if not fast_ok:
            break

        try:
            full_text, _, _, _ = render_chat_template(
                processor,
                msgs,
                dataset_dir=dataset_dir,
                add_generation_prompt=add_generation_prompt,
                enable_thinking=enable_thinking,
                load_images=False,
            )
        except Exception:
            fast_ok = False
            break

        rendered_texts.append(full_text)
        img_deltas.append(sum(delta_by_size[sz] for sz in img_sizes))
        img_counts.append(len(img_sizes))

    estimated: list[tuple[int, Any, int, int]] = []  # (idx, rec, est_len, n_images)
    if fast_ok:
        try:
            text_lens = _batch_tokenize_text_lengths(processor, rendered_texts)
            for idx, (rec, t_len, i_delta, n_img) in enumerate(
                zip(records, text_lens, img_deltas, img_counts, strict=True)
            ):
                estimated.append((idx, rec, t_len + i_delta, n_img))
        except Exception:
            fast_ok = False

    if fast_ok and estimated:
        verify_indices: set[int] = set()
        # Verify top-16 longest records overall so reported max_tokens & ceiling checks are exact.
        for idx, _rec, _est_len, _n_img in sorted(
            estimated, key=lambda row: row[2], reverse=True
        )[:16]:
            verify_indices.add(idx)
        # Verify representative slices: 0-image, exact 1-image, 2+-image, max(n_img), every (w, h).
        for idx, _rec, _est_len, n_img in estimated:
            if n_img == 0:
                verify_indices.add(idx)
                break
        for idx, _rec, _est_len, n_img in estimated:
            if n_img == 1:
                verify_indices.add(idx)
                break
        for idx, _rec, _est_len, n_img in estimated:
            if n_img >= 2:
                verify_indices.add(idx)
                break
        max_n_img = max(n_img for _, _, _, n_img in estimated)
        if max_n_img > 2:
            for idx, _rec, _est_len, n_img in estimated:
                if n_img == max_n_img:
                    verify_indices.add(idx)
                    break
        verify_indices.update(first_idx_by_size.values())

        for idx in sorted(verify_indices):
            _, rec, est_len, _ = estimated[idx]
            full_text, images, _, _ = render_chat_template(
                processor,
                get_messages(rec),
                dataset_dir=dataset_dir,
                add_generation_prompt=add_generation_prompt,
                enable_thinking=enable_thinking,
                load_images=True,
            )
            _, full_ids = _tokenize_full(processor, full_text, images)
            if len(full_ids) != est_len:
                fast_ok = False
                break

    if fast_ok:
        return [(get_id(rec), est_len) for _, rec, est_len, _ in estimated]

    # Exact fallback: full multimodal tokenization on every record.
    exact_lengths: list[tuple[str, int]] = []
    for rec in records:
        full_text, images, _, _ = render_chat_template(
            processor,
            get_messages(rec),
            dataset_dir=dataset_dir,
            add_generation_prompt=add_generation_prompt,
            enable_thinking=enable_thinking,
            load_images=True,
        )
        _, full_ids = _tokenize_full(processor, full_text, images)
        exact_lengths.append((get_id(rec), len(full_ids)))
    return exact_lengths


def verify_zero_truncation(
    records: Sequence[SftRecord],
    processor: Any,
    *,
    dataset_dir: Path | None = None,
    max_seq_length: int = DEFAULT_SFT_MAX_SEQ_LENGTH,
    enable_thinking: bool = False,
) -> LengthAuditSummary:
    """Assert ZERO SFT records exceed `max_seq_length` (never silently clips closing ``` or EOS)."""
    if max_seq_length < 1:
        raise ValueError(f"max_seq_length must be >= 1, got {max_seq_length}")
    if not records:
        raise ValueError("records must be non-empty")

    lengths = _measure_sequence_lengths(
        records,
        get_id=lambda r: r.id,
        get_messages=lambda r: r.messages,
        processor=processor,
        dataset_dir=dataset_dir,
        add_generation_prompt=False,
        enable_thinking=enable_thinking,
    )
    offenders = [(rid, n_tok) for rid, n_tok in lengths if n_tok > max_seq_length]

    if offenders:
        preview = ", ".join(f"{rid} ({n} > {max_seq_length})" for rid, n in offenders[:10])
        more = f" (+{len(offenders) - 10} more)" if len(offenders) > 10 else ""
        raise TruncationError(
            f"zero-truncation gate failed: {len(offenders)}/{len(records)} SFT record(s) exceed "
            f"max_seq_length={max_seq_length}: {preview}{more}",
            offenders=offenders,
        )

    tok_counts = [n for _, n in lengths]
    max_rid, max_tok = max(lengths, key=lambda pair: pair[1])
    return LengthAuditSummary(
        count=len(records),
        max_allowed=max_seq_length,
        min_tokens=min(tok_counts),
        mean_tokens=sum(tok_counts) / len(tok_counts),
        max_tokens=max_tok,
        max_record_id=max_rid,
    )


def verify_grpo_prompt_lengths(
    records: Sequence[GrpoRecord],
    processor: Any,
    *,
    dataset_dir: Path | None = None,
    max_prompt_length: int = DEFAULT_GRPO_MAX_PROMPT_LENGTH,
    enable_thinking: bool = False,
) -> LengthAuditSummary:
    """Assert ZERO GRPO prompt records exceed `max_prompt_length` (§6.3)."""
    if max_prompt_length < 1:
        raise ValueError(f"max_prompt_length must be >= 1, got {max_prompt_length}")
    if not records:
        raise ValueError("records must be non-empty")

    lengths = _measure_sequence_lengths(
        records,
        get_id=lambda r: r.id,
        get_messages=lambda r: r.prompt_messages,
        processor=processor,
        dataset_dir=dataset_dir,
        add_generation_prompt=True,
        enable_thinking=enable_thinking,
    )
    offenders = [(rid, n_tok) for rid, n_tok in lengths if n_tok > max_prompt_length]

    if offenders:
        preview = ", ".join(f"{rid} ({n} > {max_prompt_length})" for rid, n in offenders[:10])
        more = f" (+{len(offenders) - 10} more)" if len(offenders) > 10 else ""
        raise TruncationError(
            f"zero-truncation gate failed: {len(offenders)}/{len(records)} GRPO prompt(s) exceed "
            f"max_prompt_length={max_prompt_length}: {preview}{more}",
            offenders=offenders,
        )

    tok_counts = [n for _, n in lengths]
    max_rid, max_tok = max(lengths, key=lambda pair: pair[1])
    return LengthAuditSummary(
        count=len(records),
        max_allowed=max_prompt_length,
        min_tokens=min(tok_counts),
        mean_tokens=sum(tok_counts) / len(tok_counts),
        max_tokens=max_tok,
        max_record_id=max_rid,
    )


class SftRecordDataset(list[dict[str, Any]]):
    """Lightweight map-style dataset for offline tests and list-accepting trainers.

    Subclasses `list`, exposes `column_names`, and stores mapping-shaped entries
    (`{"id": ..., "record": SftRecord}`) so constructor-level `is_conversational(sample)`
    inspection (`sample.keys()`) succeeds without triggering dict re-validation in
    `PerMessageTrainCollator`. For vanilla `trl.SFTTrainer` (which strictly checks
    `isinstance(train_dataset, datasets.Dataset)`), prefer `build_trl_sft_dataset()`.
    """

    def __init__(self, records: Sequence[SftRecord]) -> None:
        self.column_names: list[str] = ["id", "record"]
        super().__init__({"id": rec.id, "record": rec} for rec in records)


def build_trl_sft_dataset(
    records: Sequence[SftRecord],
    *,
    split_prefix: str = "train",
) -> tuple[Any, dict[str, SftRecord]]:
    """Build a genuine `datasets.Dataset` (when installed) + O(1) lookup table for TRL `SFTTrainer`.

    Arrow stores only lightweight `("row_key", "id")` strings — avoiding Pydantic dict
    re-validation and image-path serialization overhead — while passing strict vanilla
    `trl >= 1.20` `isinstance(train_dataset, datasets.Dataset)` and Unsloth checks alike.
    Falls back to `SftRecordDataset` when `datasets` is not installed (offline CPU CI).
    """
    lookup: dict[str, SftRecord] = {}
    rows: list[dict[str, str]] = []
    for idx, rec in enumerate(records):
        row_key = f"{split_prefix}:{idx}:{rec.id}"
        lookup[row_key] = rec
        rows.append({"row_key": row_key, "id": rec.id})

    try:
        from datasets import Dataset  # type: ignore[import-not-found]
    except ImportError:
        return SftRecordDataset(records), lookup

    return Dataset.from_list(rows), lookup


def _normalize_vision_value_to_tensors(
    val: Any,
    *,
    is_grid: bool,
    torch_mod: Any,
) -> list[Any]:
    """Normalize a processor vision field (`Tensor`, `ndarray`, or `list` thereof) to tensors."""
    raw_items = list(val) if isinstance(val, (list, tuple)) else [val]
    out: list[Any] = []
    for item in raw_items:
        if item is None:
            continue
        tensor = item if isinstance(item, torch_mod.Tensor) else torch_mod.as_tensor(item)
        if is_grid:
            tensor = tensor.reshape(-1, 3)
        elif tensor.ndim >= 3:
            tensor = tensor.reshape(-1, tensor.shape[-1])
        out.append(tensor)
    return out


@dataclass
class PerMessageTrainCollator:
    """Multimodal SFT data collator applying exact per-message `train` loss masking.

    Lazily imports `torch` only when `return_tensors == "pt"` so unit tests can inspect
    collated Python lists without requiring PyTorch installed.
    """

    processor: Any
    dataset_dir: Path | None = None
    max_seq_length: int = DEFAULT_SFT_MAX_SEQ_LENGTH
    enable_thinking: bool = False
    return_tensors: Literal["pt", "list"] = "pt"
    on_batch_reports: Callable[[list[LossMaskReport]], None] | None = None
    records_by_key: Mapping[str, SftRecord] | None = None
    _pad_token_id: int = field(init=False)

    def __post_init__(self) -> None:
        tok = _extract_text_tokenizer(self.processor)
        pad_id = getattr(tok, "pad_token_id", None)
        if pad_id is None:
            pad_id = getattr(tok, "eos_token_id", 0)
        self._pad_token_id = int(pad_id if pad_id is not None else 0)

    def _coerce_record(self, item: SftRecord | Mapping[str, Any]) -> SftRecord:
        if isinstance(item, SftRecord):
            return item
        wrapped = item.get("record")
        if isinstance(wrapped, SftRecord):
            return wrapped
        if self.records_by_key is not None:
            row_key = item.get("row_key")
            if isinstance(row_key, str) and row_key in self.records_by_key:
                return self.records_by_key[row_key]
            rec_id = item.get("id")
            if isinstance(rec_id, str) and rec_id in self.records_by_key:
                return self.records_by_key[rec_id]
        return SftRecord.model_validate(item)

    def __call__(self, features: Sequence[SftRecord | Mapping[str, Any]]) -> dict[str, Any]:
        if not features:
            raise ValueError("PerMessageTrainCollator received an empty batch")

        examples: list[MaskedSftExample] = []
        for raw in features:
            rec = self._coerce_record(raw)
            ex = build_sft_labels(
                rec,
                self.processor,
                dataset_dir=self.dataset_dir,
                enable_thinking=self.enable_thinking,
                return_tensors=self.return_tensors,
            )
            if len(ex.input_ids) > self.max_seq_length:
                raise TruncationError(
                    f"record {rec.id!r} length {len(ex.input_ids)} exceeds "
                    f"max_seq_length={self.max_seq_length}",
                    offenders=[(rec.id, len(ex.input_ids))],
                )
            examples.append(ex)

        if self.on_batch_reports is not None:
            self.on_batch_reports([ex.report for ex in examples])

        max_len = max(len(ex.input_ids) for ex in examples)
        padded_ids: list[list[int]] = []
        padded_mask: list[list[int]] = []
        padded_labels: list[list[int]] = []

        for ex in examples:
            pad_n = max_len - len(ex.input_ids)
            padded_ids.append(ex.input_ids + [self._pad_token_id] * pad_n)
            padded_mask.append([1] * len(ex.input_ids) + [0] * pad_n)
            padded_labels.append(ex.labels + [IGNORE_INDEX] * pad_n)

        # Forward ONLY `mm_token_type_ids` (never `token_type_ids`, which breaks Qwen3.5 forward).
        padded_mm_types: list[list[int]] | None = None
        if any(ex.inputs.get("mm_token_type_ids") is not None for ex in examples):
            padded_mm_types = []
            for ex in examples:
                raw_val = ex.inputs.get("mm_token_type_ids")
                if raw_val is not None:
                    seq = _to_int_list(raw_val)
                    if len(seq) != len(ex.input_ids):
                        raise LossMaskAlignmentError(
                            f"mm_token_type_ids length ({len(seq)}) != input_ids length "
                            f"({len(ex.input_ids)}) for record {ex.report.record_id!r}"
                        )
                else:
                    seq = [0] * len(ex.input_ids)
                pad_n = max_len - len(seq)
                padded_mm_types.append(seq + [0] * pad_n)

        if self.return_tensors == "list":
            batch: dict[str, Any] = {
                "input_ids": padded_ids,
                "attention_mask": padded_mask,
                "labels": padded_labels,
            }
            if padded_mm_types is not None:
                batch["mm_token_type_ids"] = padded_mm_types
            return batch

        import torch

        batch = {
            "input_ids": torch.tensor(padded_ids, dtype=torch.long),
            "attention_mask": torch.tensor(padded_mask, dtype=torch.long),
            "labels": torch.tensor(padded_labels, dtype=torch.long),
        }
        if padded_mm_types is not None:
            batch["mm_token_type_ids"] = torch.tensor(padded_mm_types, dtype=torch.long)

        # Concatenate multimodal vision tensors across batch items (normalizing list/ndarray).
        for key, is_grid in (
            ("pixel_values", False),
            ("image_grid_thw", True),
            ("pixel_values_videos", False),
            ("video_grid_thw", True),
        ):
            tensors: list[Any] = []
            for ex in examples:
                val = ex.inputs.get(key)
                if val is not None:
                    tensors.extend(
                        _normalize_vision_value_to_tensors(val, is_grid=is_grid, torch_mod=torch)
                    )
            if tensors:
                batch[key] = torch.cat(tensors, dim=0)

        return batch
