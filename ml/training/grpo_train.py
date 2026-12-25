"""Stage 2 single-turn GRPO / RLVR trainer over `linux-x64` Native AOT CLI (BP.5 §6.3).

Initializes language-only bf16 LoRA from the winning Stage 1 SFT checkpoint and optimizes
the hierarchical verifiable reward (`ml/training/grpo_reward.py`) via TRL `GRPOTrainer`
and a persistent `CliWorkerPool` (zero OpenGL viewer calls inside GRPO).
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import inspect
import json
import math
import os
import shutil
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

DEFAULT_GRPO_BASE_MODEL = "unsloth/Qwen3.5-4B"
CLI_HEALTH_PROBE_SOURCE = "settings { derivations = 1; }\naxiom: F;\n"


def _ensure_import_paths() -> None:
    ml_dir = Path(__file__).resolve().parent.parent
    for path in (str(ml_dir), str(ml_dir / "src")):
        if path not in sys.path:
            sys.path.insert(0, path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="grpo_train.py",
        description="Stage 2 verifiable-reward GRPO trainer for RubberPlant BP.5 (Qwen3.5).",
    )
    parser.add_argument(
        "--sft-adapter",
        required=True,
        help="Path to Stage 1 SFT LoRA adapter or merged bf16 checkpoint.",
    )
    parser.add_argument(
        "--grpo-jsonl",
        default=None,
        help=(
            "Path to §5.3 grpo_train.jsonl (single-turn verifiable tasks, no silhouette_*). "
            "Required unless --export-checkpoint is specified."
        ),
    )
    parser.add_argument(
        "--cli-binary",
        default=None,
        help="Path to linux-x64 Native AOT `rubberplant` binary (or RUBBERPLANT_CLI env).",
    )
    parser.add_argument(
        "--base-dir",
        default="examples",
        help="Directory containing `surfaces/*.s` for `.s` include resolution (default: examples).",
    )
    parser.add_argument(
        "--cli-workers",
        type=int,
        default=4,
        help="Persistent CliWorkerPool workers (4 on L4, 8 on A100; default: 4).",
    )
    parser.add_argument(
        "--cli-timeout-s",
        type=float,
        default=5.0,
        help="Per-command timeout in seconds for `rubberplant batch --json` (default: 5.0).",
    )
    parser.add_argument("--output-dir", required=True, help="Local checkpoint output directory.")
    parser.add_argument(
        "--save-to-drive-dir",
        default=None,
        help="Optional Google Drive directory synced on every checkpoint save.",
    )
    parser.add_argument(
        "--max-prompt-length",
        type=int,
        default=8192,
        help="Zero-truncation max GRPO prompt length (default: 8192).",
    )
    parser.add_argument(
        "--max-completion-length",
        type=int,
        default=3072,
        help="Max GRPO completion length (default: 3072).",
    )
    parser.add_argument(
        "--num-generations",
        type=int,
        default=4,
        help="Rollouts per prompt G (4 on L4, 8 on A100; default: 4).",
    )
    parser.add_argument(
        "--beta",
        type=float,
        default=0.04,
        help="KL penalty coefficient beta (default: 0.04).",
    )
    parser.add_argument(
        "--lr", type=float, default=5e-6, help="GRPO learning rate (default: 5e-6)."
    )
    parser.add_argument("--max-steps", type=int, default=300, help="GRPO optimizer steps (300).")
    parser.add_argument(
        "--grad-accum",
        type=int,
        default=None,
        help=(
            "Gradient accumulation steps "
            "(default: matches --num-generations for TRL divisibility)."
        ),
    )
    parser.add_argument(
        "--save-steps",
        type=int,
        default=100,
        help="Checkpoint save interval (default: 100 — also visual-drift check cadence).",
    )
    parser.add_argument(
        "--logging-steps", type=int, default=5, help="Logging interval (default: 5)."
    )
    parser.add_argument("--save-total-limit", type=int, default=4, help="Retained checkpoints (4).")
    parser.add_argument(
        "--lora-r", type=int, default=32, help="LoRA rank if starting from merged bf16."
    )
    parser.add_argument(
        "--lora-alpha", type=int, default=64, help="LoRA alpha if starting from merged bf16."
    )
    parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42).")
    parser.add_argument("--run-name", default="grpo_v1", help="Run identifier (default: grpo_v1).")
    parser.add_argument(
        "--expected-prompt-pack-sha256",
        default=None,
        help="Optional explicit Prompt Pack v2 SHA-256 to enforce.",
    )
    parser.add_argument(
        "--verify-prompt-pack",
        action="store_true",
        help="Enforce prompt_pack_sha256 against repo load_prompt_pack('v2').",
    )
    parser.add_argument(
        "--merge-bf16-dir",
        default=None,
        help="Optional output directory for merged bf16 weights after GRPO.",
    )
    parser.add_argument(
        "--merged-sft-dir",
        default=None,
        help=(
            "Optional local SSD cache dir for merging a Stage 1 LoRA SFT adapter into bf16 "
            "before attaching fresh GRPO LoRA (so KL disable_adapter anchors to Stage 1 SFT, "
            "not zero-shot base). Defaults to `<output-dir>/_sft_merged_bf16`."
        ),
    )
    parser.add_argument(
        "--starter-token-margin",
        type=int,
        default=400,
        help=(
            "Minimum completion token headroom above `starter_source` tokens; edit tasks whose "
            "starter exceeds `max_completion_length - margin` are skipped (default: 400)."
        ),
    )
    parser.add_argument(
        "--resume-from-checkpoint",
        default=None,
        help=(
            "Optional checkpoint path to resume from, or 'auto' to resume from the latest "
            "checkpoint-* in --output-dir (restoring from --save-to-drive-dir if newer)."
        ),
    )
    parser.add_argument(
        "--max-samples",
        type=int,
        default=None,
        help="Optional cap on GRPO records for debugging.",
    )
    parser.add_argument(
        "--enable-thinking",
        action="store_true",
        help=(
            "Enable BP.6 §5.3 bounded-thinking GRPO: render prompts with enable_thinking=True "
            "and score completions with decoupled answer_tokens + think_tokens shaping."
        ),
    )
    parser.add_argument(
        "--export-checkpoint",
        default=None,
        help=(
            "Optional path to a saved Stage 2 GRPO checkpoint (e.g. checkpoint-75) to merge "
            "cleanly onto the merged Stage 1 SFT bf16 base into --merge-bf16-dir without "
            "running training (fixes ephemeral /content/... base_model_name_or_path references)."
        ),
    )
    return parser


def _probe_cli_pool(engine: Any) -> None:
    """Verify the `linux-x64` Native AOT `rubberplant` worker pool responds cleanly."""
    resp = engine._pool.submit(
        lambda cli: cli.check(source=CLI_HEALTH_PROBE_SOURCE, base_dir=engine.base_dir)
    ).result()
    if not resp.ok:
        raise RuntimeError(
            f"CliWorkerPool health probe failed (exit={resp.exit_code}): {resp.stderr.strip()}"
        )


def resolve_grpo_grad_accum(
    grad_accum: int | None,
    *,
    num_generations: int,
    per_device_batch_size: int = 1,
) -> int:
    """Resolve and validate `gradient_accumulation_steps` for TRL `GRPOConfig` divisibility."""
    if num_generations < 2:
        raise ValueError(f"num_generations must be >= 2 for GRPO, got {num_generations}")
    eff = num_generations if grad_accum is None else int(grad_accum)
    if eff < 1:
        raise ValueError(f"grad_accum must be >= 1, got {eff}")
    if (per_device_batch_size * eff) % num_generations != 0:
        raise ValueError(
            f"per_device_batch_size ({per_device_batch_size}) * grad_accum ({eff}) must be "
            f"divisible by num_generations ({num_generations}) for TRL GRPOConfig"
        )
    return eff


def validate_grpo_text_only_prompts(records: Sequence[Any]) -> None:
    """Reject any image parts in Stage 2A text-only GRPO prompts (avoids orphan `<|image_pad|>`)."""
    from training.dataset import ImagePartSpec

    offenders: list[str] = []
    for rec in records:
        if any(
            isinstance(part, ImagePartSpec)
            for msg in rec.prompt_messages
            for part in msg.parts
        ):
            offenders.append(str(rec.id))
    if offenders:
        preview = ", ".join(offenders[:10])
        more = f" (+{len(offenders) - 10} more)" if len(offenders) > 10 else ""
        raise ValueError(
            f"Stage 2A GRPO requires text-only prompt_messages; found image part(s) in "
            f"{len(offenders)} record(s): {preview}{more}"
        )


def resolve_grpo_trainer_tokenizer_kwarg(trainer_cls: Any) -> str:
    """Return `'processing_class'` for TRL >= 0.12 (handling Unsloth `**kwargs` wrappers)."""
    has_var_kw = False
    for cls in getattr(trainer_cls, "__mro__", (trainer_cls,)):
        if cls is object:
            continue
        try:
            params = inspect.signature(cls.__init__).parameters
        except (TypeError, ValueError):
            continue
        if "processing_class" in params:
            return "processing_class"
        if "tokenizer" in params:
            return "tokenizer"
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            has_var_kw = True
    return "processing_class" if has_var_kw else "tokenizer"


def _extract_tokenizer(processor: Any) -> Any:
    tok = getattr(processor, "tokenizer", None)
    return tok if tok is not None else processor


def _to_flat_int_ids(raw: Any) -> list[int]:
    if hasattr(raw, "tolist"):
        raw = raw.tolist()
    if isinstance(raw, list) and raw and isinstance(raw[0], list):
        raw = raw[0]
    if not isinstance(raw, (list, tuple)):
        return []
    return [int(x) for x in raw]


def _count_text_tokens(processor_or_tok: Any, text: str) -> int:
    tok_obj = _extract_tokenizer(processor_or_tok)
    if hasattr(tok_obj, "encode"):
        try:
            ids = tok_obj.encode(text, add_special_tokens=False)
            return len(_to_flat_int_ids(ids))
        except TypeError:
            ids = tok_obj.encode(text)
            return len(_to_flat_int_ids(ids))
    try:
        encoded = tok_obj(text, add_special_tokens=False)
    except TypeError:
        encoded = tok_obj(text)
    raw_ids = encoded["input_ids"] if isinstance(encoded, Mapping) else encoded.input_ids
    return len(_to_flat_int_ids(raw_ids))


def filter_grpo_records_by_starter_length(
    records: Sequence[Any],
    processor: Any,
    *,
    max_completion_length: int,
    safety_margin: int = 400,
) -> tuple[list[Any], list[str]]:
    """Drop edit records whose `starter_source` cannot fit inside `max_completion_length`."""
    if not isinstance(max_completion_length, int) or isinstance(max_completion_length, bool):
        raise ValueError(
            f"max_completion_length must be an int, got {max_completion_length!r}"
        )
    if not isinstance(safety_margin, int) or isinstance(safety_margin, bool):
        raise ValueError(f"safety_margin must be an int, got {safety_margin!r}")
    if safety_margin < 0:
        raise ValueError(f"safety_margin must be >= 0, got {safety_margin}")
    max_starter_tokens = max_completion_length - safety_margin
    if max_starter_tokens <= 0:
        raise ValueError(
            f"max_completion_length ({max_completion_length}) must exceed "
            f"safety_margin ({safety_margin})"
        )
    if not records:
        raise ValueError("GRPO records must be non-empty")
    tok_obj = _extract_tokenizer(processor)
    kept: list[Any] = []
    dropped: list[str] = []
    for rec in records:
        starter = getattr(rec, "starter_source", None)
        if starter and _count_text_tokens(tok_obj, str(starter)) > max_starter_tokens:
            dropped.append(str(rec.id))
            continue
        kept.append(rec)
    if not kept:
        raise ValueError(
            f"All {len(records)} GRPO record(s) exceeded starter token limit "
            f"({max_starter_tokens}); raise --max-completion-length"
        )
    return kept, dropped


MERGE_MARKER_FILENAME = ".merge_complete.json"


def compute_adapter_fingerprint(adapter_dir: Path) -> dict[str, Any]:
    """Compute a deterministic SHA-256 + byte-size fingerprint of a PEFT LoRA adapter dir."""
    files: dict[str, dict[str, Any]] = {}
    candidates: list[Path] = []
    cfg = adapter_dir / "adapter_config.json"
    if cfg.is_file():
        candidates.append(cfg)
    for pattern in ("adapter_model*.safetensors", "adapter_model*.bin"):
        candidates.extend(sorted(adapter_dir.glob(pattern)))
    seen: set[str] = set()
    for p in candidates:
        if p.name in seen or not p.is_file():
            continue
        seen.add(p.name)
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        files[p.name] = {"size": p.stat().st_size, "sha256": h.hexdigest()}
    return {"files": files}


def validate_merged_model_shards(merged_dir: Path) -> bool:
    """Return True iff `merged_dir` contains `config.json` and all non-empty model shards."""
    if not (merged_dir / "config.json").is_file():
        return False
    index_path = merged_dir / "model.safetensors.index.json"
    if index_path.is_file():
        try:
            index_data = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        weight_map = index_data.get("weight_map")
        if not isinstance(weight_map, Mapping) or not weight_map:
            return False
        shards = sorted({str(v) for v in weight_map.values()})
        return all(
            (merged_dir / shard).is_file() and (merged_dir / shard).stat().st_size > 0
            for shard in shards
        )
    shards = [p for p in merged_dir.glob("*.safetensors") if p.is_file() and p.stat().st_size > 0]
    return bool(shards)


def is_valid_merged_sft_cache(merged_dir: Path, sft_adapter: Path) -> bool:
    """Return True iff `merged_dir` is a complete bf16 merge matching `sft_adapter`."""
    marker_path = merged_dir / MERGE_MARKER_FILENAME
    if not marker_path.is_file() or not validate_merged_model_shards(merged_dir):
        return False
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    expected = compute_adapter_fingerprint(sft_adapter)
    return bool(expected["files"]) and marker.get("adapter_fingerprint") == expected


def _paths_overlap(a: Path, b: Path) -> bool:
    """Return True if `a` and `b` are equal or one is an ancestor directory of the other."""
    ra = a.resolve()
    rb = b.resolve()
    return ra == rb or ra in rb.parents or rb in ra.parents


def validate_grpo_paths(
    *,
    sft_adapter: Path,
    merged_sft_dir: Path | None,
    merge_bf16_dir: Path | None,
    output_dir: Path | None = None,
) -> None:
    """Reject equal or nested input/cache/output directories before loading or deleting files."""
    if merged_sft_dir is not None:
        if _paths_overlap(merged_sft_dir, sft_adapter):
            raise ValueError("--merged-sft-dir must not equal or overlap --sft-adapter")
        if merge_bf16_dir is not None and _paths_overlap(merged_sft_dir, merge_bf16_dir):
            raise ValueError("--merged-sft-dir must not equal or overlap --merge-bf16-dir")
        if output_dir is not None:
            rm = merged_sft_dir.resolve()
            ro = output_dir.resolve()
            if rm == ro or rm in ro.parents:
                raise ValueError("--merged-sft-dir must not equal or contain --output-dir")
    if merge_bf16_dir is not None:
        if _paths_overlap(merge_bf16_dir, sft_adapter):
            raise ValueError("--merge-bf16-dir must not equal or overlap --sft-adapter")
        if output_dir is not None and _paths_overlap(merge_bf16_dir, output_dir):
            raise ValueError("--merge-bf16-dir must not equal or overlap --output-dir")


def resolve_reward_log_drive_path(
    drive_dir: Path,
    filename: str = "grpo_reward_log.jsonl",
) -> Path:
    """Place Drive reward log in run root when `drive_dir` is `.../checkpoints`, else inside it."""
    target_dir = drive_dir.parent if drive_dir.name == "checkpoints" else drive_dir
    return target_dir / filename


def resolve_final_adapter_drive_parent(drive_dir: Path) -> Path:
    """Sync `final_grpo_adapter` to run root when `drive_dir` is `.../checkpoints`."""
    return drive_dir.parent if drive_dir.name == "checkpoints" else drive_dir


def atomic_copy_file(src: Path, dst: Path) -> None:
    """Copy `src` to `dst` atomically via a sibling temp file + `os.replace`."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{dst.name}.tmp"
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def read_checkpoint_global_step(ckpt_dir: Path) -> int:
    """Read optimizer `global_step` from `trainer_state.json` (falling back to folder suffix)."""
    state_path = ckpt_dir / "trainer_state.json"
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(state, Mapping):
                gs = state.get("global_step")
                if isinstance(gs, int) and not isinstance(gs, bool) and gs >= 0:
                    return gs
        except (OSError, ValueError):
            pass
    name = ckpt_dir.name
    if name.startswith("checkpoint-"):
        suffix = name.split("-", 1)[1]
        if suffix.isdigit():
            return int(suffix)
    return 0


def _resolve_log_row_step(
    row: Mapping[str, Any],
    *,
    grad_accum: int | None = None,
    num_generations: int | None = None,
    per_device_batch_size: int = 1,
) -> int | None:
    step_val = row.get("step")
    if isinstance(step_val, int) and not isinstance(step_val, bool) and step_val >= 1:
        return step_val
    batch_val = row.get("batch")
    if not isinstance(batch_val, int) or isinstance(batch_val, bool) or batch_val < 1:
        return None
    if grad_accum is not None and num_generations is not None:
        return compute_optimizer_step(
            batch_val,
            grad_accum=grad_accum,
            num_generations=num_generations,
            per_device_batch_size=per_device_batch_size,
        )
    return batch_val


def _safe_finite_float(val: Any, default: float = 0.0) -> float:
    if isinstance(val, bool):
        return default
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _safe_nonneg_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val if val >= 0 else default
    if isinstance(val, float) and math.isfinite(val):
        iv = int(val)
        return iv if iv >= 0 else default
    return default


def restore_reward_log_on_resume(
    local_log: Path,
    drive_log: Path | None,
    *,
    max_step: int | None = None,
    grad_accum: int | None = None,
    num_generations: int | None = None,
) -> int:
    """Restore Drive reward log on resume, prune orphaned rows `> max_step`, return batch count."""
    if drive_log is not None and drive_log.is_file():
        local_lines = (
            sum(1 for ln in local_log.read_text(encoding="utf-8").splitlines() if ln.strip())
            if local_log.is_file()
            else 0
        )
        drive_lines = sum(
            1 for ln in drive_log.read_text(encoding="utf-8").splitlines() if ln.strip()
        )
        if drive_lines > local_lines:
            local_log.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(drive_log, local_log)
    if not local_log.is_file():
        return 0

    kept_lines: list[str] = []
    pruned = False
    last_batch = 0
    non_empty = 0
    for ln in local_log.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        row: Any = None
        try:
            row = json.loads(ln)
        except ValueError:
            if max_step is not None:
                pruned = True
                continue
        if max_step is not None and isinstance(row, Mapping):
            row_step = _resolve_log_row_step(
                row, grad_accum=grad_accum, num_generations=num_generations
            )
            if row_step is not None and row_step > max_step:
                pruned = True
                continue
        kept_lines.append(ln)
        non_empty += 1
        if isinstance(row, Mapping):
            b = _safe_nonneg_int(row.get("batch", 0), 0)
            if b > last_batch:
                last_batch = b

    if pruned:
        tmp_log = local_log.parent / f".{local_log.name}.prune.tmp"
        tmp_log.write_text(
            ("\n".join(kept_lines) + "\n") if kept_lines else "", encoding="utf-8"
        )
        os.replace(tmp_log, local_log)
    return max(last_batch, non_empty)


def verify_resume_adapter_config(
    resume_ckpt: Path,
    *,
    lora_r: int,
    lora_alpha: int,
) -> None:
    """Verify resume checkpoint LoRA rank/alpha match the configured Stage 2 LoRA."""
    cfg_path = resume_ckpt / "adapter_config.json"
    if not cfg_path.is_file():
        return
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    ckpt_r = cfg.get("r")
    ckpt_alpha = cfg.get("lora_alpha")
    if ckpt_r is not None and int(ckpt_r) != int(lora_r):
        raise ValueError(
            f"resume checkpoint {resume_ckpt} has lora r={ckpt_r}, expected --lora-r={lora_r}"
        )
    if ckpt_alpha is not None and int(ckpt_alpha) != int(lora_alpha):
        raise ValueError(
            f"resume checkpoint {resume_ckpt} has lora_alpha={ckpt_alpha}, "
            f"expected --lora-alpha={lora_alpha}"
        )


def configure_grpo_tokenizer(processor: Any) -> Any:
    """Ensure left-padding and a defined pad token on the tokenizer passed to `GRPOTrainer`."""
    tok_obj = _extract_tokenizer(processor)
    tok_obj.padding_side = "left"
    if (
        getattr(tok_obj, "pad_token", None) is None
        or getattr(tok_obj, "pad_token_id", None) is None
    ):
        eos = getattr(tok_obj, "eos_token", None)
        if eos is not None:
            tok_obj.pad_token = eos
        eos_id = getattr(tok_obj, "eos_token_id", None)
        if getattr(tok_obj, "pad_token_id", None) is None and eos_id is not None:
            tok_obj.pad_token_id = eos_id
    return tok_obj


def compute_optimizer_step(
    batch_num: int,
    *,
    grad_accum: int,
    num_generations: int,
    per_device_batch_size: int = 1,
) -> int:
    """Map 1-based reward-callback `batch_num` to 1-based optimizer `step` (BP.6 §5.3).

    Aligns 25-step reward windows 1-to-1 with `checkpoint-25..150` across both A100-80GB
    (`G=8, grad_accum=8` -> `1` batch/step) and A100-40GB (`G=4, grad_accum=8` -> `2` batches/step).
    """
    if isinstance(batch_num, bool) or not isinstance(batch_num, int) or batch_num < 1:
        raise ValueError(f"batch_num must be an int >= 1, got {batch_num!r}")
    if (
        isinstance(per_device_batch_size, bool)
        or not isinstance(per_device_batch_size, int)
        or per_device_batch_size < 1
    ):
        raise ValueError(
            f"per_device_batch_size must be an int >= 1, got {per_device_batch_size!r}"
        )
    eff_ga = resolve_grpo_grad_accum(
        grad_accum,
        num_generations=num_generations,
        per_device_batch_size=per_device_batch_size,
    )
    batches_per_step = max(1, (per_device_batch_size * eff_ga) // num_generations)
    return (batch_num + batches_per_step - 1) // batches_per_step


def select_grpo_hardware_preset(
    total_vram_bytes: int,
    *,
    is_9b: bool,
) -> dict[str, Any]:
    """Select hardware-adaptive GRPO group/accumulation preset and fail fast on <36 GB for 9B."""
    _ensure_import_paths()
    from training.sft_train import MIN_VRAM_GB_FOR_9B_BF16

    vram_gb = float(total_vram_bytes) / float(1024**3)
    if is_9b and vram_gb < MIN_VRAM_GB_FOR_9B_BF16:
        raise RuntimeError(
            f"Qwen3.5-9B Stage 2 GRPO in bf16 LoRA requires >= {MIN_VRAM_GB_FOR_9B_BF16:.0f} GB "
            f"VRAM (Colab A100 40GB/80GB), but detected GPU has only {vram_gb:.1f} GB VRAM "
            "(likely Colab L4 fallback). Switch runtime to A100 before retrying."
        )
    if vram_gb >= 70.0:
        return {
            "preset": "a100_80gb",
            "vram_gb": round(vram_gb, 1),
            "num_generations": 8,
            "grad_accum": 8,
            "cli_workers": 8,
        }
    if vram_gb >= MIN_VRAM_GB_FOR_9B_BF16:
        return {
            "preset": "a100_40gb",
            "vram_gb": round(vram_gb, 1),
            "num_generations": 4,
            "grad_accum": 8,
            "cli_workers": 4,
        }
    return {
        "preset": "l4_24gb",
        "vram_gb": round(vram_gb, 1),
        "num_generations": 4,
        "grad_accum": 4,
        "cli_workers": 4,
    }


def infer_sft_base_model_name(sft_dir: Path) -> str:
    """Infer base model identifier (e.g. `unsloth/Qwen3.5-9B`) from SFT adapter or merged dir."""
    adapter_cfg = sft_dir / "adapter_config.json"
    if adapter_cfg.is_file():
        try:
            data = json.loads(adapter_cfg.read_text(encoding="utf-8"))
            base = data.get("base_model_name_or_path")
            if isinstance(base, str) and base.strip():
                return base.strip()
        except (OSError, ValueError):
            pass
    marker_path = sft_dir / MERGE_MARKER_FILENAME
    if marker_path.is_file():
        try:
            data = json.loads(marker_path.read_text(encoding="utf-8"))
            base = data.get("base_model_name_or_path")
            if isinstance(base, str) and base.strip():
                return base.strip()
        except (OSError, ValueError):
            pass
    cfg_path = sft_dir / "config.json"
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            base = data.get("_name_or_path")
            if isinstance(base, str) and base.strip():
                return base.strip()
        except (OSError, ValueError):
            pass
    # Fall back to folder/parent names (e.g. `.../sft_v2_9b/final_adapter`).
    _ensure_import_paths()
    from training.sft_train import is_9b_model_name

    hint = f"{sft_dir.parent.name}/{sft_dir.name}"
    if is_9b_model_name(hint):
        return "unsloth/Qwen3.5-9B"
    return DEFAULT_GRPO_BASE_MODEL


def summarize_reward_log_windows(
    log_path: Path,
    *,
    window_steps: int = 25,
    grad_accum: int | None = None,
    num_generations: int | None = None,
    per_device_batch_size: int = 1,
    available_checkpoints: Sequence[str] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Aggregate `grpo_reward_log.jsonl` into step-aligned windows and recommend peak checkpoint.

    Returns `(window_summaries, recommended_peak_checkpoint)`. Handles both new rows carrying
    explicit `"step"` and legacy BP.5 rows containing only `"batch"`, deduplicating overwritten
    steps if a prior run crashed and restarted from an earlier checkpoint.
    """
    if isinstance(window_steps, bool) or not isinstance(window_steps, int) or window_steps < 1:
        raise ValueError(f"window_steps must be an int >= 1, got {window_steps!r}")
    if not log_path.is_file():
        return [], None

    parsed_rows: list[tuple[int, int | None, Mapping[str, Any]]] = []
    for raw_line in log_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, Mapping):
            continue
        step = _resolve_log_row_step(
            row,
            grad_accum=grad_accum,
            num_generations=num_generations,
            per_device_batch_size=per_device_batch_size,
        )
        if step is None:
            continue
        batch_raw = row.get("batch")
        batch_num = (
            batch_raw
            if isinstance(batch_raw, int) and not isinstance(batch_raw, bool) and batch_raw >= 1
            else None
        )
        # If step regresses (or batch restarts within the same step), discard overwritten rows
        # from the earlier interrupted run so resumed steps are never double-counted.
        if parsed_rows:
            prev_step, prev_batch, _ = parsed_rows[-1]
            if step < prev_step or (
                step == prev_step
                and batch_num is not None
                and prev_batch is not None
                and batch_num <= prev_batch
            ):
                parsed_rows = [item for item in parsed_rows if item[0] < step]
        parsed_rows.append((step, batch_num, row))

    buckets: dict[int, dict[str, Any]] = {}
    for step, _, row in parsed_rows:
        count = max(1, _safe_nonneg_int(row.get("count", 1), 1))
        win_idx = (step - 1) // window_steps
        b = buckets.setdefault(
            win_idx,
            {
                "step_start": win_idx * window_steps + 1,
                "step_end": (win_idx + 1) * window_steps,
                "max_seen_step": step,
                "batches": 0,
                "rollouts": 0,
                "sum_reward": 0.0,
                "sum_p_target": 0.0,
                "sum_tokens": 0.0,
                "sum_think_tokens": 0.0,
                "think_rollouts": 0,
                "passed_all_gates": 0,
                "anti_cheat_hits": 0,
            },
        )
        b["max_seen_step"] = max(b["max_seen_step"], step)
        b["batches"] += 1
        b["rollouts"] += count
        b["sum_reward"] += _safe_finite_float(row.get("mean_reward", 0.0)) * count
        b["sum_p_target"] += _safe_finite_float(row.get("mean_p_target", 0.0)) * count
        b["sum_tokens"] += _safe_finite_float(row.get("mean_tokens", 0.0)) * count
        raw_think = row.get("mean_think_tokens")
        if raw_think is not None and not isinstance(raw_think, bool):
            try:
                tf = float(raw_think)
            except (TypeError, ValueError):
                tf = float("nan")
            if math.isfinite(tf):
                b["sum_think_tokens"] += tf * count
                b["think_rollouts"] += count
        gate_outcomes = row.get("gate_outcomes")
        if isinstance(gate_outcomes, Mapping):
            b["passed_all_gates"] += _safe_nonneg_int(gate_outcomes.get("passed_all_gates", 0))
        b["anti_cheat_hits"] += _safe_nonneg_int(row.get("anti_cheat_hits", 0))

    summaries: list[dict[str, Any]] = []
    for win_idx in sorted(buckets):
        b = buckets[win_idx]
        rollouts = max(1, b["rollouts"])
        think_rollouts = b["think_rollouts"]
        summaries.append(
            {
                "window_index": win_idx + 1,
                "step_start": b["step_start"],
                "step_end": b["step_end"],
                "max_seen_step": b["max_seen_step"],
                "complete": b["max_seen_step"] >= b["step_end"],
                "checkpoint_name": f"checkpoint-{b['step_end']}",
                "batches": b["batches"],
                "rollouts": b["rollouts"],
                "mean_reward": round(b["sum_reward"] / rollouts, 4),
                "mean_p_target": round(b["sum_p_target"] / rollouts, 4),
                "mean_tokens": round(b["sum_tokens"] / rollouts, 1),
                "mean_think_tokens": (
                    round(b["sum_think_tokens"] / think_rollouts, 1)
                    if think_rollouts > 0
                    else None
                ),
                "pass_rate": round(b["passed_all_gates"] / rollouts, 4),
                "anti_cheat_hits": b["anti_cheat_hits"],
            }
        )

    if not summaries:
        return [], None

    candidates = summaries
    if available_checkpoints is not None:
        avail_set = set(available_checkpoints)
        matched = [s for s in summaries if s["checkpoint_name"] in avail_set]
        if matched:
            candidates = matched
        else:
            return summaries, None
    else:
        complete = [s for s in summaries if s["complete"]]
        if complete:
            candidates = complete

    best = max(
        candidates,
        key=lambda s: (
            s["mean_reward"],
            s["mean_p_target"],
            s["pass_rate"],
            s["step_end"],
        ),
    )
    return summaries, str(best["checkpoint_name"])


def prepare_checkpoint_for_base_load(
    ckpt_dir: Path,
    *,
    merged_sft_base_dir: Path,
    staging_dir: Path,
) -> Path:
    """Stage GRPO LoRA adapter weights with `base_model_name_or_path` set to `merged_sft_base_dir`.

    Never mutates `ckpt_dir` in place. Copies ONLY adapter config + adapter weight files (omitting
    GRPO checkpoint-local text-only tokenizer configs and optimizer/scheduler states) so
    `FastVisionModel.from_pretrained` always loads the complete multimodal processor from
    `merged_sft_base_dir`.
    """
    src = ckpt_dir.resolve()
    base = merged_sft_base_dir.resolve()
    dst = staging_dir.resolve()

    if not src.is_dir():
        raise FileNotFoundError(f"GRPO checkpoint directory does not exist: {src}")
    cfg_src = src / "adapter_config.json"
    if not cfg_src.is_file():
        raise FileNotFoundError(
            f"GRPO checkpoint is missing adapter_config.json (not a LoRA adapter): {src}"
        )
    weight_files = sorted(
        {
            p
            for pat in ("adapter_model*.safetensors", "adapter_model*.bin")
            for p in src.glob(pat)
            if p.is_file()
        }
    )
    if not weight_files:
        raise FileNotFoundError(
            f"GRPO checkpoint is missing adapter_model weights (.safetensors/.bin): {src}"
        )
    if not validate_merged_model_shards(base):
        raise ValueError(f"merged Stage 1 SFT base is missing or incomplete: {base}")
    if _paths_overlap(dst, src):
        raise ValueError("staging_dir must not equal or overlap ckpt_dir")
    if _paths_overlap(dst, base):
        raise ValueError("staging_dir must not equal or overlap merged_sft_base_dir")

    cfg_data = json.loads(cfg_src.read_text(encoding="utf-8"))
    if not isinstance(cfg_data, dict):
        raise ValueError(f"adapter_config.json must be a JSON object: {cfg_src}")

    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    for wf in weight_files:
        shutil.copy2(wf, dst / wf.name)

    cfg_data["base_model_name_or_path"] = str(base)
    (dst / "adapter_config.json").write_text(
        json.dumps(cfg_data, indent=2) + "\n", encoding="utf-8"
    )
    return dst


def _ensure_merged_sft_base(
    *,
    sft_adapter: Path,
    merged_sft_dir: Path | None,
    max_seq_length: int,
    fast_vision_model_cls: Any,
    audit_reloaded_lora_fn: Any,
    torch_mod: Any,
) -> tuple[Path, dict[str, Any] | None, str | None]:
    """Return `(sft_base_path, sft_adapter_fingerprint, sft_base_model_name)`."""
    is_sft_lora = (sft_adapter / "adapter_config.json").is_file()
    if not (is_sft_lora and merged_sft_dir is not None):
        return sft_adapter, None, infer_sft_base_model_name(sft_adapter)

    sft_adapter_fingerprint = compute_adapter_fingerprint(sft_adapter)
    cfg_data = json.loads((sft_adapter / "adapter_config.json").read_text(encoding="utf-8"))
    sft_base_model_name = cfg_data.get("base_model_name_or_path")
    if is_valid_merged_sft_cache(merged_sft_dir, sft_adapter):
        print(
            f"[grpo] Reusing verified merged Stage 1 SFT bf16 base: {merged_sft_dir}",
            flush=True,
        )
    else:
        print(
            f"[grpo] Auditing & merging Stage 1 SFT LoRA into bf16 KL reference base: "
            f"{merged_sft_dir}",
            flush=True,
        )
        tmp_merge_dir = merged_sft_dir.parent / f".{merged_sft_dir.name}.tmp"
        if tmp_merge_dir.exists():
            shutil.rmtree(tmp_merge_dir)
        tmp_merge_dir.mkdir(parents=True, exist_ok=True)
        base_model, base_proc = fast_vision_model_cls.from_pretrained(
            model_name=str(sft_adapter),
            max_seq_length=max_seq_length,
            load_in_4bit=False,
        )
        sft_audit = audit_reloaded_lora_fn(base_model, strict=True)
        print(
            f"[grpo] Stage 1 SFT adapter audit passed: "
            f"lora_params={sft_audit.trainable_params:,}, 0 vision/projector LoRA tensors.",
            flush=True,
        )
        base_model.save_pretrained_merged(
            str(tmp_merge_dir), base_proc, save_method="merged_16bit"
        )
        del base_model, base_proc
        gc.collect()
        torch_mod.cuda.empty_cache()
        if not validate_merged_model_shards(tmp_merge_dir):
            raise RuntimeError(
                f"Stage 1 SFT merge produced incomplete shards in {tmp_merge_dir}"
            )
        marker = {
            "sft_adapter": str(sft_adapter),
            "base_model_name_or_path": sft_base_model_name,
            "adapter_fingerprint": sft_adapter_fingerprint,
        }
        (tmp_merge_dir / MERGE_MARKER_FILENAME).write_text(
            json.dumps(marker, indent=2) + "\n", encoding="utf-8"
        )
        if merged_sft_dir.exists():
            shutil.rmtree(merged_sft_dir)
        os.replace(tmp_merge_dir, merged_sft_dir)
    return merged_sft_dir, sft_adapter_fingerprint, sft_base_model_name


def export_grpo_checkpoint(args: argparse.Namespace) -> dict[str, Any]:
    """Merge a selected Stage 2 GRPO LoRA checkpoint onto Stage 1 SFT bf16 base (BP.6 §5.3)."""
    _ensure_import_paths()
    from training.sft_train import audit_reloaded_lora_model, build_gguf_commands

    if not args.merge_bf16_dir:
        raise ValueError("--export-checkpoint requires --merge-bf16-dir")
    ckpt_dir = Path(args.export_checkpoint).resolve()
    if not (ckpt_dir / "adapter_config.json").is_file():
        raise FileNotFoundError(
            f"--export-checkpoint does not contain adapter_config.json: {ckpt_dir}"
        )
    sft_adapter = Path(args.sft_adapter).resolve()
    if not sft_adapter.is_dir():
        raise FileNotFoundError(f"--sft-adapter directory does not exist: {sft_adapter}")
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    is_sft_lora = (sft_adapter / "adapter_config.json").is_file()
    merged_sft_dir = (
        (
            Path(args.merged_sft_dir).resolve()
            if args.merged_sft_dir
            else (output_dir / "_sft_merged_bf16").resolve()
        )
        if is_sft_lora
        else None
    )
    merge_bf16_dir = Path(args.merge_bf16_dir).resolve()
    validate_grpo_paths(
        sft_adapter=sft_adapter,
        merged_sft_dir=merged_sft_dir,
        merge_bf16_dir=merge_bf16_dir,
        output_dir=output_dir,
    )
    if _paths_overlap(ckpt_dir, merge_bf16_dir):
        raise ValueError("--export-checkpoint must not equal or overlap --merge-bf16-dir")
    if merged_sft_dir is not None and _paths_overlap(ckpt_dir, merged_sft_dir):
        raise ValueError("--export-checkpoint must not equal or overlap --merged-sft-dir")

    # Lazy GPU imports (Unsloth MUST be imported before torch/transformers/trl).
    from unsloth import FastVisionModel  # type: ignore[import-not-found]

    max_total_len = args.max_prompt_length + args.max_completion_length
    import torch  # type: ignore[import-not-found]

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA GPU is required for --export-checkpoint bf16 merge")

    enable_thinking = bool(args.enable_thinking)
    sft_base_path, _, sft_base_model_name = _ensure_merged_sft_base(
        sft_adapter=sft_adapter,
        merged_sft_dir=merged_sft_dir,
        max_seq_length=max_total_len,
        fast_vision_model_cls=FastVisionModel,
        audit_reloaded_lora_fn=audit_reloaded_lora_model,
        torch_mod=torch,
    )
    model_name_for_gguf = sft_base_model_name or infer_sft_base_model_name(sft_adapter)

    staging_dir = output_dir / f"_export_staging_{ckpt_dir.name}"
    staged_ckpt = prepare_checkpoint_for_base_load(
        ckpt_dir, merged_sft_base_dir=sft_base_path, staging_dir=staging_dir
    )
    try:
        print(
            f"[grpo-export] Loading {ckpt_dir.name} onto merged Stage 1 SFT base: {sft_base_path}",
            flush=True,
        )
        model, processor = FastVisionModel.from_pretrained(
            model_name=str(staged_ckpt),
            max_seq_length=max_total_len,
            load_in_4bit=False,
        )
        lora_audit = audit_reloaded_lora_model(model, strict=True)
        print(
            f"[grpo-export] Checkpoint LoRA audit passed: "
            f"lora_params={lora_audit.trainable_params:,}, 0 vision/projector LoRA tensors.",
            flush=True,
        )
        tmp_export_dir = merge_bf16_dir.parent / f".{merge_bf16_dir.name}.tmp"
        if tmp_export_dir.exists():
            shutil.rmtree(tmp_export_dir)
        tmp_export_dir.mkdir(parents=True, exist_ok=True)
        model.save_pretrained_merged(
            str(tmp_export_dir), processor, save_method="merged_16bit"
        )
        del model, processor
        gc.collect()
        torch.cuda.empty_cache()
        if not validate_merged_model_shards(tmp_export_dir):
            raise RuntimeError(
                f"Checkpoint export produced incomplete bf16 shards in {tmp_export_dir}"
            )
        if merge_bf16_dir.exists():
            shutil.rmtree(merge_bf16_dir)
        os.replace(tmp_export_dir, merge_bf16_dir)
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
    gguf_cmds = build_gguf_commands(
        merge_bf16_dir=merge_bf16_dir,
        run_name=args.run_name,
        model_name=model_name_for_gguf,
        enable_thinking=enable_thinking,
    )
    print("[grpo-export] GGUF export commands (paired with untouched base mmproj):", flush=True)
    for cmd in gguf_cmds:
        print(f"  {cmd}", flush=True)

    return {
        "mode": "export_checkpoint",
        "run_name": args.run_name,
        "checkpoint": str(ckpt_dir),
        "model": model_name_for_gguf,
        "enable_thinking": enable_thinking,
        "sft_merged_base_dir": str(sft_base_path),
        "merge_bf16_dir": str(merge_bf16_dir),
        "lora_audit": lora_audit.to_dict(),
        "gguf_commands": gguf_cmds,
    }


def run_grpo(args: argparse.Namespace) -> dict[str, Any]:
    """Execute Stage 2 single-turn GRPO over verifiable `rubberplant` CLI rewards."""
    _ensure_import_paths()
    if getattr(args, "export_checkpoint", None):
        return export_grpo_checkpoint(args)
    if not args.grpo_jsonl:
        raise ValueError("--grpo-jsonl is required unless --export-checkpoint is specified")

    eff_grad_accum = resolve_grpo_grad_accum(
        args.grad_accum,
        num_generations=args.num_generations,
        per_device_batch_size=1,
    )
    enable_thinking = bool(getattr(args, "enable_thinking", False))

    from training.dataset import (
        load_grpo_jsonl,
        render_chat_template,
        verify_grpo_prompt_lengths,
    )
    from training.grpo_reward import (
        CONCISE_ZERO_TOKENS,
        GrpoRewardEngine,
        RewardBreakdown,
        make_trl_reward_func,
    )
    from training.sft_train import (
        apply_language_only_lora,
        audit_reloaded_lora_model,
        build_gguf_commands,
        check_gpu_vram_for_model,
        prepare_trainer_config_kwargs,
        resolve_resume_checkpoint,
        sync_checkpoint_to_drive,
    )

    if args.max_completion_length <= CONCISE_ZERO_TOKENS:
        raise ValueError(
            f"--max-completion-length ({args.max_completion_length}) must be > "
            f"{CONCISE_ZERO_TOKENS}"
        )
    if args.starter_token_margin < 0 or args.max_completion_length <= args.starter_token_margin:
        raise ValueError(
            f"--starter-token-margin ({args.starter_token_margin}) must be in "
            f"[0, max_completion_length={args.max_completion_length})"
        )

    grpo_path = Path(args.grpo_jsonl).resolve()
    base_dir = Path(args.base_dir).resolve()
    if not base_dir.is_dir():
        raise FileNotFoundError(
            f"--base-dir does not exist: {base_dir} (bundle examples/surfaces/*.s for .s includes)"
        )
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    drive_dir = Path(args.save_to_drive_dir).resolve() if args.save_to_drive_dir else None
    sft_adapter = Path(args.sft_adapter).resolve()
    if not sft_adapter.is_dir():
        raise FileNotFoundError(f"--sft-adapter directory does not exist: {sft_adapter}")
    is_sft_lora = (sft_adapter / "adapter_config.json").is_file()
    merged_sft_dir = (
        (
            Path(args.merged_sft_dir).resolve()
            if args.merged_sft_dir
            else (output_dir / "_sft_merged_bf16").resolve()
        )
        if is_sft_lora
        else None
    )
    merge_bf16_dir = Path(args.merge_bf16_dir).resolve() if args.merge_bf16_dir else None
    validate_grpo_paths(
        sft_adapter=sft_adapter,
        merged_sft_dir=merged_sft_dir,
        merge_bf16_dir=merge_bf16_dir,
        output_dir=output_dir,
    )

    resume_ckpt = resolve_resume_checkpoint(
        args.resume_from_checkpoint, output_dir=output_dir, drive_dir=drive_dir
    )
    if resume_ckpt is not None:
        verify_resume_adapter_config(resume_ckpt, lora_r=args.lora_r, lora_alpha=args.lora_alpha)
        print(f"[grpo] Will resume training from checkpoint: {resume_ckpt}", flush=True)

    print(f"[grpo] Loading GRPO task dataset: {grpo_path}", flush=True)
    records = load_grpo_jsonl(
        grpo_path,
        expected_prompt_pack_sha256=args.expected_prompt_pack_sha256,
        verify_prompt_pack=bool(args.verify_prompt_pack),
        max_records=args.max_samples,
    )
    validate_grpo_text_only_prompts(records)
    print(
        f"[grpo] Loaded {len(records)} text-only verifiable GRPO task(s) (0 silhouette_*).",
        flush=True,
    )

    # Lazy GPU imports (Unsloth before TRL/Transformers).
    from unsloth import FastVisionModel  # type: ignore[import-not-found]

    max_total_len = args.max_prompt_length + args.max_completion_length
    print(
        f"[grpo] Loading Stage 1 checkpoint (bf16, load_in_4bit=False): {sft_adapter}",
        flush=True,
    )
    import torch  # type: ignore[import-not-found]
    from datasets import Dataset  # type: ignore[import-not-found]
    from transformers import TrainerCallback  # type: ignore[import-not-found]
    from trl import GRPOConfig, GRPOTrainer  # type: ignore[import-not-found]

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA GPU is required for Stage 2 GRPO training")
    inferred_base_model = infer_sft_base_model_name(sft_adapter)
    vram_gb = check_gpu_vram_for_model(
        inferred_base_model, torch.cuda.get_device_properties(0).total_memory
    )
    print(
        f"[grpo] GPU VRAM: {vram_gb:.1f} GB | inferred_base={inferred_base_model} | "
        f"enable_thinking={enable_thinking} | G={args.num_generations} | ga={eff_grad_accum}",
        flush=True,
    )

    # If starting from a Stage 1 LoRA adapter, audit it for vision/projector leaks and atomically
    # merge it into a fingerprinted local bf16 base first so that attaching a fresh Stage 2 GRPO
    # LoRA makes `model.disable_adapter()` anchor KL (`beta`) to Stage 1 SFT, not zero-shot base!
    sft_base_path, sft_adapter_fingerprint, sft_base_model_name = _ensure_merged_sft_base(
        sft_adapter=sft_adapter,
        merged_sft_dir=merged_sft_dir,
        max_seq_length=max_total_len,
        fast_vision_model_cls=FastVisionModel,
        audit_reloaded_lora_fn=audit_reloaded_lora_model,
        torch_mod=torch,
    )
    model_name_for_gguf = sft_base_model_name or inferred_base_model

    model, processor = FastVisionModel.from_pretrained(
        model_name=str(sft_base_path),
        max_seq_length=max_total_len,
        load_in_4bit=False,
        use_gradient_checkpointing="unsloth",
    )

    # Filter out edit tasks whose starter `.rp` alone cannot fit under `max_completion_length`.
    records, dropped_long_starters = filter_grpo_records_by_starter_length(
        records,
        processor,
        max_completion_length=args.max_completion_length,
        safety_margin=args.starter_token_margin,
    )
    records_by_id = {rec.id: rec for rec in records}
    if dropped_long_starters:
        print(
            f"[grpo] Filtered {len(dropped_long_starters)} record(s) whose starter_source "
            f"exceeded {args.max_completion_length - args.starter_token_margin} tokens "
            f"(kept {len(records)}): {', '.join(dropped_long_starters[:8])}",
            flush=True,
        )

    # --- Pre-flight Gate 1: Zero-truncation check on all GRPO prompts ---
    print(
        f"[grpo] Checking zero prompt truncation (max_prompt_length={args.max_prompt_length}, "
        f"enable_thinking={enable_thinking})...",
        flush=True,
    )
    prompt_audit = verify_grpo_prompt_lengths(
        records,
        processor,
        dataset_dir=grpo_path.parent,
        max_prompt_length=args.max_prompt_length,
        enable_thinking=enable_thinking,
    )
    print(
        f"[grpo] GRPO prompts OK: min={prompt_audit.min_tokens}, "
        f"mean={prompt_audit.mean_tokens:.1f}, max={prompt_audit.max_tokens} "
        f"({prompt_audit.max_record_id})",
        flush=True,
    )

    # Attach fresh language-only bf16 LoRA on top of the merged Stage 1 SFT base & audit freeze.
    model, lora_audit = apply_language_only_lora(
        FastVisionModel,
        model,
        lora_r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=0.0,
        seed=args.seed,
    )
    FastVisionModel.for_training(model)
    print(
        f"[grpo] Language-only LoRA audit passed: trainable={lora_audit.trainable_params:,} / "
        f"{lora_audit.total_params:,} ({lora_audit.trainable_ratio:.2%}), "
        "0 vision/projector trainable params.",
        flush=True,
    )

    # Pre-render prompts with exact `enable_thinking` parity (matches SFT & llama-server).
    ds_rows: list[dict[str, Any]] = []
    for rec in records:
        prompt_text, _, _, _ = render_chat_template(
            processor,
            rec.prompt_messages,
            dataset_dir=grpo_path.parent,
            add_generation_prompt=True,
            enable_thinking=enable_thinking,
            load_images=False,
        )
        ds_rows.append({"prompt": prompt_text, "record_id": rec.id})
    train_dataset = Dataset.from_list(ds_rows)

    batch_log_path = output_dir / "grpo_reward_log.jsonl"
    drive_log_path = (
        resolve_reward_log_drive_path(drive_dir, batch_log_path.name)
        if drive_dir is not None
        else None
    )
    if resume_ckpt is not None:
        resume_step = read_checkpoint_global_step(resume_ckpt)
        initial_batch_count = restore_reward_log_on_resume(
            batch_log_path,
            drive_log_path,
            max_step=(resume_step if resume_step > 0 else None),
            grad_accum=eff_grad_accum,
            num_generations=args.num_generations,
        )
    else:
        if batch_log_path.is_file():
            batch_log_path.unlink()
        initial_batch_count = 0
    batch_counter = [initial_batch_count]
    trainer_ref: list[Any] = [None]

    def _log_batch(breakdowns: list[RewardBreakdown]) -> None:
        batch_counter[0] += 1
        active_trainer = trainer_ref[0]
        trainer_state = (
            getattr(active_trainer, "state", None) if active_trainer is not None else None
        )
        raw_gs = getattr(trainer_state, "global_step", None)
        if isinstance(raw_gs, int) and not isinstance(raw_gs, bool) and raw_gs >= 0:
            step_num = raw_gs + 1
        else:
            step_num = compute_optimizer_step(
                batch_counter[0],
                grad_accum=eff_grad_accum,
                num_generations=args.num_generations,
                per_device_batch_size=1,
            )
        n = max(1, len(breakdowns))
        stops = Counter(b.stopped_at or "passed_all_gates" for b in breakdowns)
        mean_r = sum(b.reward for b in breakdowns) / n
        mean_pt = sum(b.p_target for b in breakdowns) / n
        mean_tok = sum(b.completion_tokens for b in breakdowns) / n
        mean_think = sum(b.think_tokens for b in breakdowns) / n
        mean_ans = sum(b.answer_tokens for b in breakdowns) / n
        mean_tpen = sum(b.think_penalty for b in breakdowns) / n
        anti_cheats = sum(1 for b in breakdowns if b.anti_cheat_penalty < 0.0)
        entry = {
            "batch": batch_counter[0],
            "step": step_num,
            "count": len(breakdowns),
            "mean_reward": round(mean_r, 4),
            "mean_p_target": round(mean_pt, 4),
            "mean_tokens": round(mean_tok, 1),
            "mean_think_tokens": round(mean_think, 1),
            "mean_answer_tokens": round(mean_ans, 1),
            "mean_think_penalty": round(mean_tpen, 4),
            "anti_cheat_hits": anti_cheats,
            "gate_outcomes": dict(stops),
        }
        with batch_log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    callbacks: list[Any] = []
    if drive_dir is not None:

        class _DriveSyncCallback(TrainerCallback):  # type: ignore[misc]
            def on_save(self, cb_args: Any, state: Any, control: Any, **_: Any) -> None:
                ckpt = Path(cb_args.output_dir) / f"checkpoint-{state.global_step}"
                if ckpt.is_dir():
                    dst = sync_checkpoint_to_drive(
                        ckpt, drive_dir, save_total_limit=args.save_total_limit
                    )
                    print(f"[grpo] Synced checkpoint to Drive: {dst}", flush=True)
                if batch_log_path.is_file() and drive_log_path is not None:
                    atomic_copy_file(batch_log_path, drive_log_path)

        callbacks.append(_DriveSyncCallback())

    tok_obj = configure_grpo_tokenizer(processor)
    with GrpoRewardEngine(
        cli_binary=args.cli_binary,
        workers=args.cli_workers,
        timeout_s=args.cli_timeout_s,
        base_dir=base_dir,
        max_completion_length=args.max_completion_length,
        token_counter=lambda txt: _count_text_tokens(tok_obj, txt),
        enable_thinking=enable_thinking,
    ) as engine:
        _probe_cli_pool(engine)
        print(
            f"[grpo] CliWorkerPool healthy ({args.cli_workers} workers, base_dir={base_dir}).",
            flush=True,
        )

        reward_func = make_trl_reward_func(
            engine,
            records_by_id,
            tokenizer=processor,
            on_batch_scored=_log_batch,
        )

        grpo_cfg_kwargs: dict[str, Any] = {
            "output_dir": str(output_dir),
            "run_name": args.run_name,
            "learning_rate": args.lr,
            "beta": args.beta,
            "adam_beta1": 0.9,
            "adam_beta2": 0.99,
            "weight_decay": 0.05,
            "lr_scheduler_type": "cosine",
            "optim": "adamw_8bit",
            "per_device_train_batch_size": 1,
            "gradient_accumulation_steps": eff_grad_accum,
            "num_generations": args.num_generations,
            "generation_batch_size": args.num_generations,
            "max_prompt_length": args.max_prompt_length,
            "max_completion_length": args.max_completion_length,
            "mask_truncated_completions": True,
            "max_steps": args.max_steps,
            "logging_steps": args.logging_steps,
            "save_strategy": "steps",
            "save_steps": args.save_steps,
            "save_total_limit": args.save_total_limit,
            "bf16": True,
            "fp16": False,
            "seed": args.seed,
            "report_to": "none",
        }
        grpo_args = GRPOConfig(
            **prepare_trainer_config_kwargs(
                GRPOConfig,
                grpo_cfg_kwargs,
                warmup_ratio=0.05,
            )
        )

        tok_kwarg = resolve_grpo_trainer_tokenizer_kwarg(GRPOTrainer)
        trainer_kwargs: dict[str, Any] = {
            "model": model,
            "reward_funcs": [reward_func],
            "args": grpo_args,
            "train_dataset": train_dataset,
            "callbacks": callbacks,
            tok_kwarg: tok_obj,
        }

        trainer = GRPOTrainer(**trainer_kwargs)
        trainer_ref[0] = trainer
        train_result = trainer.train(
            resume_from_checkpoint=str(resume_ckpt) if resume_ckpt is not None else None
        )

    if batch_log_path.is_file() and drive_log_path is not None:
        atomic_copy_file(batch_log_path, drive_log_path)

    final_adapter_dir = output_dir / "final_grpo_adapter"
    model.save_pretrained(str(final_adapter_dir))
    processor.save_pretrained(str(final_adapter_dir))
    base_manifest = {
        "note": (
            "Stage 2 GRPO LoRA was trained on top of the merged Stage 1 SFT bf16 base. "
            "Do NOT load this adapter directly onto the unfine-tuned base model; merge the "
            "Stage 1 SFT adapter first or use the exported merged bf16 / GGUF weights."
        ),
        "stage1_base_model": sft_base_model_name,
        "stage1_sft_adapter": str(sft_adapter),
        "stage1_sft_fingerprint": sft_adapter_fingerprint,
        "lora_r": args.lora_r,
        "lora_alpha": args.lora_alpha,
    }
    (final_adapter_dir / "grpo_base_manifest.json").write_text(
        json.dumps(base_manifest, indent=2) + "\n", encoding="utf-8"
    )
    print(f"[grpo] Saved final GRPO LoRA adapter to {final_adapter_dir}", flush=True)

    if drive_dir is not None:
        sync_checkpoint_to_drive(
            final_adapter_dir,
            resolve_final_adapter_drive_parent(drive_dir),
            save_total_limit=0,
        )

    gguf_cmds: list[str] = []
    if merge_bf16_dir is not None:
        merge_dir = merge_bf16_dir
        merge_dir.mkdir(parents=True, exist_ok=True)
        model.save_pretrained_merged(str(merge_dir), processor, save_method="merged_16bit")
        gguf_cmds = build_gguf_commands(
            merge_bf16_dir=merge_dir,
            run_name=args.run_name,
            model_name=model_name_for_gguf,
            enable_thinking=enable_thinking,
        )
        print("[grpo] GGUF export commands (paired with untouched base mmproj):", flush=True)
        for cmd in gguf_cmds:
            print(f"  {cmd}", flush=True)

    avail_ckpts = sorted(
        {
            p.name
            for d in (output_dir, drive_dir)
            if d is not None and d.is_dir()
            for p in d.iterdir()
            if p.is_dir()
            and p.name.startswith("checkpoint-")
            and (p / "adapter_config.json").is_file()
        }
    )
    window_summaries, recommended_peak = summarize_reward_log_windows(
        batch_log_path,
        window_steps=args.save_steps,
        grad_accum=eff_grad_accum,
        num_generations=args.num_generations,
        available_checkpoints=avail_ckpts or None,
    )
    if window_summaries:
        print(
            f"[grpo] Step-aligned reward windows (window_steps={args.save_steps}, "
            f"recommended_peak={recommended_peak}):",
            flush=True,
        )
        for w in window_summaries:
            print(
                f"  {w['checkpoint_name']} (steps {w['step_start']}-{w['step_end']}, "
                f"n={w['rollouts']}): mean_R={w['mean_reward']:+.4f}, "
                f"p_target={w['mean_p_target']:.4f}, pass={w['pass_rate']:.1%}, "
                f"tok={w['mean_tokens']:.0f}, think_tok={w['mean_think_tokens']}",
                flush=True,
            )

    summary = {
        "run_name": args.run_name,
        "model": model_name_for_gguf,
        "enable_thinking": enable_thinking,
        "sft_adapter": str(sft_adapter),
        "sft_merged_base_dir": str(sft_base_path),
        "grpo_tasks": len(records),
        "filtered_long_starter_count": len(dropped_long_starters),
        "prompt_max_tokens": prompt_audit.max_tokens,
        "max_prompt_length": args.max_prompt_length,
        "max_completion_length": args.max_completion_length,
        "num_generations": args.num_generations,
        "grad_accum": eff_grad_accum,
        "beta": args.beta,
        "lr": args.lr,
        "lora_audit": lora_audit.to_dict(),
        "global_step": int(getattr(train_result, "global_step", 0)),
        "resumed_from_checkpoint": str(resume_ckpt) if resume_ckpt is not None else None,
        "final_adapter_dir": str(final_adapter_dir),
        "reward_log_jsonl": str(batch_log_path),
        "window_summaries": window_summaries,
        "recommended_peak_checkpoint": recommended_peak,
        "gguf_commands": gguf_cmds,
    }
    summary_path = output_dir / "grpo_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if drive_dir is not None:
        atomic_copy_file(
            summary_path, resolve_reward_log_drive_path(drive_dir, "grpo_summary.json")
        )
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    run_grpo(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
