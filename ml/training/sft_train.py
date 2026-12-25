"""Stage 1 bf16 language-only LoRA SFT trainer for Qwen3.5 VLMs (BP.5 §6.2).

Run directly (`python ml/training/sft_train.py ...`) or as a module
(`python -m training.sft_train ...`). Heavy ML libraries (`torch`, `unsloth`, `trl`,
`datasets`) are lazily imported inside `run_sft()` so CLI parsing, LoRA parameter auditing,
and GGUF command helpers can be unit-tested offline without GPU dependencies.
"""

from __future__ import annotations

import argparse
import dataclasses
import inspect
import json
import re
import shutil
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_SFT_MODEL = "unsloth/Qwen3.5-4B"
MIN_VRAM_GB_FOR_9B_BF16 = 36.0
_MODEL_9B_RE = re.compile(r"(?:^|[-_/])9b(?:$|[-_/])", re.IGNORECASE)

_FORBIDDEN_VISION_SEGMENTS = frozenset(
    {
        "vision",
        "visual",
        "vision_tower",
        "vision_model",
        "vision_encoder",
        "vision_proj",
        "embed_vision",
        "image_proj",
        "img_proj",
        "multi_modal_projector",
        "multimodal_projector",
        "mm_projector",
        "patch_embed",
        "patch_merger",
        "deepstack_merger",
        "deepstack_merger_list",
        "merger",
    }
)


def _ensure_import_paths() -> None:
    ml_dir = Path(__file__).resolve().parent.parent
    for path in (str(ml_dir), str(ml_dir / "src")):
        if path not in sys.path:
            sys.path.insert(0, path)


@dataclass(frozen=True, slots=True)
class LoraAuditReport:
    """Trainable-parameter audit confirming language-only LoRA (frozen vision + projector)."""

    total_params: int
    trainable_params: int
    trainable_ratio: float
    trainable_tensor_count: int
    offending_params: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_params": self.total_params,
            "trainable_params": self.trainable_params,
            "trainable_ratio": round(self.trainable_ratio, 6),
            "trainable_tensor_count": self.trainable_tensor_count,
            "offending_params": list(self.offending_params),
        }


def is_vision_or_projector_param(name: str) -> bool:
    """Return True if parameter name belongs to a vision encoder or multimodal projector."""
    parts = [p.lower() for p in name.split(".") if p]
    for part in parts:
        if part in _FORBIDDEN_VISION_SEGMENTS:
            return True
        if part.startswith(("vision_", "visual_", "mm_projector", "multimodal_projector")):
            return True
        if "projector" in part and ("modal" in part or "mm" in part or "vision" in part):
            return True
    return False


def audit_language_only_lora(
    model_or_params: Any,
    *,
    strict: bool = True,
) -> LoraAuditReport:
    """Verify ZERO vision encoder or multimodal projector parameters have `requires_grad=True`."""
    named_params: Iterable[tuple[str, Any]] = (
        model_or_params.named_parameters()
        if hasattr(model_or_params, "named_parameters")
        else model_or_params
    )

    total = 0
    trainable = 0
    trainable_tensors = 0
    offending: list[str] = []

    for name, param in named_params:
        numel = int(param.numel()) if hasattr(param, "numel") else int(getattr(param, "size", 1))
        total += numel
        if bool(getattr(param, "requires_grad", False)):
            trainable += numel
            trainable_tensors += 1
            if is_vision_or_projector_param(name):
                offending.append(name)

    ratio = (trainable / total) if total > 0 else 0.0
    report = LoraAuditReport(
        total_params=total,
        trainable_params=trainable,
        trainable_ratio=ratio,
        trainable_tensor_count=trainable_tensors,
        offending_params=tuple(offending),
    )

    if strict:
        if offending:
            preview = ", ".join(offending[:10])
            more = f" (+{len(offending) - 10} more)" if len(offending) > 10 else ""
            raise RuntimeError(
                f"language-only LoRA audit failed: {len(offending)} vision/projector parameter(s) "
                f"have requires_grad=True (would break base mmproj compatibility): {preview}{more}"
            )
        if trainable == 0:
            raise RuntimeError(
                "language-only LoRA audit failed: 0 trainable language parameters found"
            )
    return report


def audit_reloaded_lora_model(
    model_or_params: Any,
    *,
    strict: bool = True,
) -> LoraAuditReport:
    """Audit all loaded `lora_` adapter tensors (even when frozen) for vision/projector leaks."""
    named_params: Iterable[tuple[str, Any]] = (
        model_or_params.named_parameters()
        if hasattr(model_or_params, "named_parameters")
        else model_or_params
    )
    total = 0
    lora_params = 0
    lora_tensors = 0
    offending: list[str] = []

    for name, param in named_params:
        numel = int(param.numel()) if hasattr(param, "numel") else int(getattr(param, "size", 1))
        total += numel
        if "lora_" in name:
            lora_params += numel
            lora_tensors += 1
            if is_vision_or_projector_param(name):
                offending.append(name)

    ratio = (lora_params / total) if total > 0 else 0.0
    report = LoraAuditReport(
        total_params=total,
        trainable_params=lora_params,
        trainable_ratio=ratio,
        trainable_tensor_count=lora_tensors,
        offending_params=tuple(offending),
    )
    if strict:
        if offending:
            preview = ", ".join(offending[:10])
            more = f" (+{len(offending) - 10} more)" if len(offending) > 10 else ""
            raise RuntimeError(
                f"reloaded LoRA adapter audit failed: {len(offending)} vision/projector LoRA "
                f"tensor(s) would break base mmproj compatibility: {preview}{more}"
            )
        if lora_params == 0:
            raise RuntimeError(
                "reloaded LoRA adapter audit failed: 0 `lora_` adapter parameters found"
            )
    return report


def apply_language_only_lora(
    fast_vision_model_cls: Any,
    model: Any,
    *,
    lora_r: int = 32,
    lora_alpha: int = 64,
    lora_dropout: float = 0.0,
    seed: int = 42,
) -> tuple[Any, LoraAuditReport]:
    """Attach language-only bf16 LoRA adapters and enforce frozen vision/projector audit."""
    kwargs: dict[str, Any] = {
        "finetune_vision_layers": False,
        "finetune_language_layers": True,
        "finetune_attention_modules": True,
        "finetune_mlp_modules": True,
        "r": lora_r,
        "lora_alpha": lora_alpha,
        "lora_dropout": lora_dropout,
        "bias": "none",
        "random_state": seed,
        "use_rslora": False,
    }

    try:
        sig = inspect.signature(fast_vision_model_cls.get_peft_model)
        has_var_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        if "finetune_multimodal_projector" in sig.parameters or has_var_kw:
            kwargs["finetune_multimodal_projector"] = False
    except (TypeError, ValueError):
        pass

    try:
        peft_model = fast_vision_model_cls.get_peft_model(model, **kwargs)
    except TypeError as exc:
        if (
            "finetune_multimodal_projector" in kwargs
            and "finetune_multimodal_projector" in str(exc)
        ):
            kwargs.pop("finetune_multimodal_projector")
            peft_model = fast_vision_model_cls.get_peft_model(model, **kwargs)
        else:
            raise

    report = audit_language_only_lora(peft_model, strict=True)
    return peft_model, report


def is_9b_model_name(model_name: str) -> bool:
    """Return True if `model_name` refers to a 9B-class checkpoint (requires A100 40–80 GB)."""
    return bool(_MODEL_9B_RE.search(model_name))


def check_gpu_vram_for_model(
    model_name: str,
    total_vram_bytes: int,
    *,
    min_vram_gb_9b: float = MIN_VRAM_GB_FOR_9B_BF16,
) -> float:
    """Fail fast if Colab fell back to a 24 GB L4/T4 when training `Qwen3.5-9B` in bf16."""
    vram_gb = float(total_vram_bytes) / float(1024**3)
    if is_9b_model_name(model_name) and vram_gb < min_vram_gb_9b:
        raise RuntimeError(
            f"Model {model_name!r} in bf16 LoRA requires >= {min_vram_gb_9b:.0f} GB VRAM "
            f"(Colab A100 40GB/80GB), but detected GPU has only {vram_gb:.1f} GB VRAM "
            "(likely fell back to an L4 24GB). Switch runtime to A100 before retrying."
        )
    return vram_gb


def build_gguf_commands(
    *,
    merge_bf16_dir: str | Path,
    run_name: str,
    llama_cpp_dir: str = "llama.cpp",
    base_mmproj: str | None = None,
    model_name: str = DEFAULT_SFT_MODEL,
    enable_thinking: bool = False,
    reasoning_budget: int = 512,
    quant_types: Sequence[str] | None = None,
) -> list[str]:
    """Return copy-paste GGUF export & local `llama-server` commands paired with base `mmproj`."""
    merged = str(merge_bf16_dir)
    is_9b = is_9b_model_name(model_name)
    eff_mmproj = (
        base_mmproj
        if base_mmproj is not None
        else ("mmproj-BF16.gguf" if is_9b else "mmproj-Qwen3.5-4B-BF16.gguf")
    )
    eff_quants = (
        tuple(quant_types)
        if quant_types is not None
        else (("Q4_K_M",) if is_9b else ("Q5_K_M", "Q8_0"))
    )
    bf16_out = f"{run_name}-BF16.gguf"
    cmds = [
        (
            f"python {llama_cpp_dir}/convert_hf_to_gguf.py {merged} "
            f"--outfile {bf16_out} --outtype bf16"
        ),
    ]
    for q in eff_quants:
        cmds.append(f"llama-quantize {bf16_out} {run_name}-{q}.gguf {q}")
    primary_gguf = f"{run_name}-{eff_quants[0]}.gguf" if eff_quants else bf16_out
    if is_9b:
        think_flag = f" --reasoning-budget {reasoning_budget}" if enable_thinking else ""
        cmds.append(
            f"llama-server -m {primary_gguf} --mmproj {eff_mmproj} "
            f"--host 127.0.0.1 --port 8081 -ngl 99 -c 32768 -ctk q8_0 -ctv q8_0 "
            f"-fa on -np 1{think_flag}"
        )
    else:
        think_flag = f" --reasoning-budget {reasoning_budget}" if enable_thinking else ""
        cmds.append(
            f"llama-server -m {primary_gguf} --mmproj {eff_mmproj} "
            "--jinja -c 49152 -np 2 --kv-unified -ngl 99 -fa on "
            f"--cache-type-k q8_0 --cache-type-v q8_0 --port 8080{think_flag}"
        )
    return cmds


def sync_checkpoint_to_drive(
    checkpoint_dir: Path,
    drive_dir: Path,
    *,
    save_total_limit: int = 3,
) -> Path:
    """Copy a saved checkpoint folder to Google Drive and prune old checkpoints."""
    drive_dir.mkdir(parents=True, exist_ok=True)
    target = drive_dir / checkpoint_dir.name
    tmp_target = drive_dir / f".{checkpoint_dir.name}.tmp"
    if tmp_target.exists():
        shutil.rmtree(tmp_target)
    shutil.copytree(checkpoint_dir, tmp_target)
    if target.exists():
        shutil.rmtree(target)
    tmp_target.rename(target)

    if save_total_limit > 0:
        ckpts = sorted(
            (p for p in drive_dir.iterdir() if p.is_dir() and p.name.startswith("checkpoint-")),
            key=lambda p: (
                int(p.name.split("-", 1)[1]) if p.name.split("-", 1)[1].isdigit() else -1,
                p.name,
            ),
        )
        while len(ckpts) > save_total_limit:
            stale = ckpts.pop(0)
            shutil.rmtree(stale, ignore_errors=True)
    return target


def _remove_path(path: Path) -> None:
    """Remove a directory, regular file, or symlink (including broken symlinks)."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _is_intact_checkpoint(entry: Path) -> bool:
    """Return True iff `trainer_state.json` exists and parses as a valid JSON object."""
    state_path = entry / "trainer_state.json"
    if not state_path.is_file():
        return False
    try:
        parsed = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(parsed, dict)


def _latest_step_checkpoint(root: Path | None) -> tuple[int, Path] | None:
    """Return `(step, path)` for the highest-step intact `checkpoint-<N>` directory under `root`.

    Requires a valid JSON `trainer_state.json` (written last by HuggingFace
    `Trainer._save_checkpoint`) so partial or truncated checkpoints left by Colab preemption
    or Drive FUSE disconnects are safely skipped.
    """
    if root is None or not root.is_dir():
        return None
    best: tuple[int, Path] | None = None
    for entry in root.iterdir():
        if not entry.is_dir() or not entry.name.startswith("checkpoint-"):
            continue
        suffix = entry.name.split("-", 1)[1]
        if not (suffix.isascii() and suffix.isdigit()):
            continue
        if not _is_intact_checkpoint(entry):
            continue
        step = int(suffix)
        if best is None or step > best[0]:
            best = (step, entry.resolve())
    return best


def resolve_resume_checkpoint(
    resume_arg: str | None,
    *,
    output_dir: Path,
    drive_dir: Path | None = None,
) -> Path | None:
    """Resolve `--resume-from-checkpoint` (`None`, explicit path, or `'auto'` from Drive)."""
    if resume_arg is None or not resume_arg.strip():
        return None
    token = resume_arg.strip()
    if token.lower() != "auto":
        ckpt = Path(token).resolve()
        if not ckpt.is_dir():
            raise FileNotFoundError(f"--resume-from-checkpoint directory not found: {ckpt}")
        return ckpt

    out_resolved = output_dir.resolve()
    drive_resolved = drive_dir.resolve() if drive_dir is not None else None
    local_best = _latest_step_checkpoint(out_resolved)
    drive_best = (
        None
        if (drive_resolved is None or drive_resolved == out_resolved)
        else _latest_step_checkpoint(drive_resolved)
    )
    if drive_best is not None and (local_best is None or drive_best[0] > local_best[0]):
        out_resolved.mkdir(parents=True, exist_ok=True)
        restored = out_resolved / drive_best[1].name
        tmp_restored = out_resolved / f".{drive_best[1].name}.restore.tmp"
        _remove_path(tmp_restored)
        shutil.copytree(drive_best[1], tmp_restored)
        _remove_path(restored)
        tmp_restored.rename(restored)
        return restored.resolve()
    return local_best[1] if local_best is not None else None


def _known_config_fields(cfg_cls: Any) -> set[str] | None:
    """Return known field names for a HF/TRL/Unsloth dataclass config (strict over `**kwargs`)."""
    if dataclasses.is_dataclass(cfg_cls):
        return {f.name for f in dataclasses.fields(cfg_cls)}
    for base in getattr(cfg_cls, "__mro__", ()):
        if dataclasses.is_dataclass(base):
            return {f.name for f in dataclasses.fields(base)}

    collected: set[str] = set()
    has_concrete_sig = False
    for base in getattr(cfg_cls, "__mro__", (cfg_cls,)):
        if base is object:
            continue
        try:
            sig = inspect.signature(base.__init__)
        except (TypeError, ValueError):
            continue
        params = [
            name
            for name, p in sig.parameters.items()
            if name != "self"
            and p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        ]
        if params:
            collected.update(params)
            has_concrete_sig = True
    return collected if has_concrete_sig else None


def prepare_trainer_config_kwargs(
    cfg_cls: Any,
    base_kwargs: dict[str, Any],
    *,
    warmup_ratio: float | None = None,
    eval_strategy: str | None = None,
    max_seq_length: int | None = None,
) -> dict[str, Any]:
    """Resolve Transformers v4/v5 & TRL config fields strictly against dataclass fields."""
    fields = _known_config_fields(cfg_cls)
    out = dict(base_kwargs)
    # Remove version-aliased keys before resolving a single canonical spelling per group.
    for alias in (
        "warmup_ratio",
        "eval_strategy",
        "evaluation_strategy",
        "max_length",
        "max_seq_length",
    ):
        out.pop(alias, None)

    if warmup_ratio is not None:
        if fields is None or "warmup_ratio" in fields:
            out["warmup_ratio"] = float(warmup_ratio)
        elif "warmup_steps" in fields and "warmup_steps" not in out:
            out["warmup_steps"] = float(warmup_ratio)

    if eval_strategy is not None:
        if fields is None or "eval_strategy" in fields:
            out["eval_strategy"] = eval_strategy
        elif "evaluation_strategy" in fields:
            out["evaluation_strategy"] = eval_strategy

    if max_seq_length is not None:
        if fields is None or "max_length" in fields:
            out["max_length"] = int(max_seq_length)
        elif "max_seq_length" in fields:
            out["max_seq_length"] = int(max_seq_length)

    if fields is not None:
        out = {k: v for k, v in out.items() if k in fields}
    return out


def select_stratified_sanity_sample(
    records: Sequence[Any],
    *,
    max_per_kind: int = 4,
) -> list[Any]:
    """Select up to `max_per_kind` records per `task_kind` so all slices are mask-checked."""
    counts: dict[str, int] = {}
    selected: list[Any] = []
    for rec in records:
        kind = str(getattr(rec, "task_kind", "unknown"))
        cur = counts.get(kind, 0)
        if cur < max_per_kind:
            counts[kind] = cur + 1
            selected.append(rec)
    return selected


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sft_train.py",
        description="Stage 1 bf16 language-only LoRA SFT for RubberPlant BP.5 (Qwen3.5 VLM).",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_SFT_MODEL,
        help=f"Base Unsloth/HF VLM model ID (default: {DEFAULT_SFT_MODEL}).",
    )
    parser.add_argument("--train-jsonl", required=True, help="Path to §5.3 train.jsonl.")
    parser.add_argument("--dev-jsonl", default=None, help="Optional path to §5.3 sft_dev.jsonl.")
    parser.add_argument(
        "--dataset-dir",
        default=None,
        help="Root directory for relative image paths (default: parent of --train-jsonl).",
    )
    parser.add_argument("--output-dir", required=True, help="Local SSD checkpoint output dir.")
    parser.add_argument(
        "--save-to-drive-dir",
        default=None,
        help="Optional Drive directory synced on every checkpoint save.",
    )
    parser.add_argument(
        "--max-seq-length",
        type=int,
        default=12288,
        help="Hard zero-truncation sequence length (12288 L4, 16384 A100; default: 12288).",
    )
    parser.add_argument("--epochs", type=float, default=2.0, help="Training epochs (default: 2).")
    parser.add_argument(
        "--max-steps",
        type=int,
        default=-1,
        help="Optional optimizer step cap overriding --epochs when > 0.",
    )
    parser.add_argument("--lr", type=float, default=1e-4, help="Cosine peak LR (default: 1e-4).")
    parser.add_argument(
        "--warmup-ratio",
        type=float,
        default=0.05,
        help="Linear warmup fraction (default: 0.05).",
    )
    parser.add_argument(
        "--per-device-batch-size",
        type=int,
        default=1,
        help="Per-device batch size (default: 1).",
    )
    parser.add_argument(
        "--grad-accum",
        type=int,
        default=16,
        help="Gradient accumulation steps (default: 16; effective batch 16).",
    )
    parser.add_argument("--lora-r", type=int, default=32, help="LoRA rank (default: 32).")
    parser.add_argument("--lora-alpha", type=int, default=64, help="LoRA alpha (default: 64).")
    parser.add_argument(
        "--lora-dropout",
        type=float,
        default=0.0,
        help="LoRA dropout (default: 0.0).",
    )
    parser.add_argument(
        "--save-steps",
        type=int,
        default=100,
        help="Checkpoint save interval in steps (default: 100).",
    )
    parser.add_argument(
        "--eval-steps",
        type=int,
        default=100,
        help="Dev evaluation interval when --dev-jsonl is provided (default: 100).",
    )
    parser.add_argument("--logging-steps", type=int, default=10, help="Logging interval (10).")
    parser.add_argument(
        "--save-total-limit",
        type=int,
        default=3,
        help="Maximum retained checkpoints (default: 3).",
    )
    parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42).")
    parser.add_argument(
        "--run-name",
        default="sft_v1b_210",
        help="Run identifier (e.g. sft_v1a_45 or sft_v1b_210).",
    )
    parser.add_argument(
        "--expected-prompt-pack-sha256",
        default=None,
        help="Optional explicit Prompt Pack v2 SHA-256 to enforce across records.",
    )
    parser.add_argument(
        "--verify-prompt-pack",
        action="store_true",
        help="Enforce prompt_pack_sha256 against repo load_prompt_pack('v2').",
    )
    parser.add_argument(
        "--merge-bf16-dir",
        default=None,
        help="Optional output directory for merged bf16 weights ready for GGUF export.",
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
        "--max-train-samples",
        type=int,
        default=None,
        help="Optional cap on training records for quick diagnostics.",
    )
    parser.add_argument(
        "--max-dev-samples",
        type=int,
        default=None,
        help="Optional cap on dev records for quick diagnostics.",
    )
    parser.add_argument(
        "--enable-thinking",
        action="store_true",
        help=(
            "Train bounded-thinking SFT records using Qwen3.5 enable_thinking=True "
            "with paired-sentinel loss masking (BP.6 §3.1; default: False)."
        ),
    )
    return parser


def run_sft(args: argparse.Namespace) -> dict[str, Any]:
    """Execute Stage 1 bf16 language-only LoRA SFT with pre-flight safety gates."""
    _ensure_import_paths()

    from training.dataset import (
        PerMessageTrainCollator,
        build_trl_sft_dataset,
        load_sft_jsonl,
        verify_loss_masking,
        verify_zero_truncation,
    )

    train_path = Path(args.train_jsonl).resolve()
    dev_path = Path(args.dev_jsonl).resolve() if args.dev_jsonl else None
    dataset_dir = Path(args.dataset_dir).resolve() if args.dataset_dir else train_path.parent
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    drive_dir = Path(args.save_to_drive_dir).resolve() if args.save_to_drive_dir else None
    resume_ckpt = resolve_resume_checkpoint(
        args.resume_from_checkpoint, output_dir=output_dir, drive_dir=drive_dir
    )
    if resume_ckpt is not None:
        print(f"[sft] Will resume training from checkpoint: {resume_ckpt}", flush=True)

    print(f"[sft] Loading train dataset: {train_path}", flush=True)
    train_records = load_sft_jsonl(
        train_path,
        expected_prompt_pack_sha256=args.expected_prompt_pack_sha256,
        verify_prompt_pack=bool(args.verify_prompt_pack),
        max_records=args.max_train_samples,
    )
    dev_records = (
        load_sft_jsonl(
            dev_path,
            expected_prompt_pack_sha256=args.expected_prompt_pack_sha256,
            verify_prompt_pack=bool(args.verify_prompt_pack),
            max_records=args.max_dev_samples,
        )
        if dev_path is not None
        else None
    )
    print(
        f"[sft] Loaded {len(train_records)} train"
        + (f" and {len(dev_records)} dev" if dev_records else "")
        + " records.",
        flush=True,
    )

    # Lazy GPU imports (Unsloth must be imported before TRL/Transformers trainers).
    from unsloth import FastVisionModel  # type: ignore[import-not-found]

    print(f"[sft] Loading base model (bf16, load_in_4bit=False): {args.model}", flush=True)
    import torch  # type: ignore[import-not-found]
    from transformers import TrainerCallback  # type: ignore[import-not-found]
    from trl import SFTConfig, SFTTrainer  # type: ignore[import-not-found]

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA GPU is required for Stage 1 bf16 LoRA SFT")
    vram_gb = check_gpu_vram_for_model(
        args.model, torch.cuda.get_device_properties(0).total_memory
    )
    enable_thinking = bool(args.enable_thinking)
    print(
        f"[sft] GPU VRAM: {vram_gb:.1f} GB | model={args.model} | "
        f"enable_thinking={enable_thinking}",
        flush=True,
    )

    model, processor = FastVisionModel.from_pretrained(
        model_name=args.model,
        max_seq_length=args.max_seq_length,
        load_in_4bit=False,
        use_gradient_checkpointing="unsloth",
    )

    # --- Pre-flight Gate 1: Zero-truncation check ---
    print(
        f"[sft] Running zero-truncation gate (max_seq_length={args.max_seq_length}, "
        f"enable_thinking={enable_thinking})...",
        flush=True,
    )
    train_len_audit = verify_zero_truncation(
        train_records,
        processor,
        dataset_dir=dataset_dir,
        max_seq_length=args.max_seq_length,
        enable_thinking=enable_thinking,
    )
    print(
        f"[sft] Train lengths OK: min={train_len_audit.min_tokens}, "
        f"mean={train_len_audit.mean_tokens:.1f}, max={train_len_audit.max_tokens} "
        f"({train_len_audit.max_record_id})",
        flush=True,
    )
    if dev_records is not None:
        dev_len_audit = verify_zero_truncation(
            dev_records,
            processor,
            dataset_dir=dataset_dir,
            max_seq_length=args.max_seq_length,
            enable_thinking=enable_thinking,
        )
        print(
            f"[sft] Dev lengths OK: min={dev_len_audit.min_tokens}, "
            f"mean={dev_len_audit.mean_tokens:.1f}, max={dev_len_audit.max_tokens} "
            f"({dev_len_audit.max_record_id})",
            flush=True,
        )

    # --- Pre-flight Gate 2: Stratified per-message `train` loss-masking sanity check ---
    sanity_slice = select_stratified_sanity_sample(train_records, max_per_kind=4)
    mask_reports = verify_loss_masking(
        sanity_slice,
        processor,
        dataset_dir=dataset_dir,
        enable_thinking=enable_thinking,
    )
    checked_kinds = sorted({r.task_kind for r in sanity_slice})
    print(
        f"[sft] Loss-masking sanity check passed on {len(mask_reports)} stratified sample(s) "
        f"(kinds={checked_kinds}, trained tokens: {sum(r.unmasked_tokens for r in mask_reports)}, "
        f"masked tokens: {sum(r.masked_tokens for r in mask_reports)}, "
        f"masked vision tokens: {sum(r.vision_token_count for r in mask_reports)}).",
        flush=True,
    )

    # --- Language-only bf16 LoRA + strict vision/projector freeze audit ---
    model, lora_audit = apply_language_only_lora(
        FastVisionModel,
        model,
        lora_r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=args.lora_dropout,
        seed=args.seed,
    )
    FastVisionModel.for_training(model)
    print(
        f"[sft] Language-only LoRA audit passed: trainable={lora_audit.trainable_params:,} / "
        f"{lora_audit.total_params:,} ({lora_audit.trainable_ratio:.2%}), "
        "0 vision/projector trainable params.",
        flush=True,
    )

    train_dataset, records_by_key = build_trl_sft_dataset(train_records, split_prefix="train")
    eval_dataset = None
    if dev_records is not None:
        eval_dataset, dev_lookup = build_trl_sft_dataset(dev_records, split_prefix="dev")
        records_by_key.update(dev_lookup)

    collator = PerMessageTrainCollator(
        processor=processor,
        dataset_dir=dataset_dir,
        max_seq_length=args.max_seq_length,
        enable_thinking=enable_thinking,
        return_tensors="pt",
        records_by_key=records_by_key,
    )

    callbacks: list[Any] = []
    if drive_dir is not None:

        class _DriveSyncCallback(TrainerCallback):  # type: ignore[misc]
            def on_save(self, cb_args: Any, state: Any, control: Any, **_: Any) -> None:
                ckpt = Path(cb_args.output_dir) / f"checkpoint-{state.global_step}"
                if ckpt.is_dir():
                    dst = sync_checkpoint_to_drive(
                        ckpt, drive_dir, save_total_limit=args.save_total_limit
                    )
                    print(f"[sft] Synced checkpoint to Drive: {dst}", flush=True)

        callbacks.append(_DriveSyncCallback())

    sft_cfg_kwargs: dict[str, Any] = {
        "output_dir": str(output_dir),
        "run_name": args.run_name,
        "num_train_epochs": args.epochs,
        "max_steps": args.max_steps,
        "per_device_train_batch_size": args.per_device_batch_size,
        "per_device_eval_batch_size": 1,
        "gradient_accumulation_steps": args.grad_accum,
        "learning_rate": args.lr,
        "lr_scheduler_type": "cosine",
        "optim": "adamw_8bit",
        "bf16": True,
        "fp16": False,
        "logging_steps": args.logging_steps,
        "save_strategy": "steps",
        "save_steps": args.save_steps,
        "save_total_limit": args.save_total_limit,
        "seed": args.seed,
        "data_seed": args.seed,
        "remove_unused_columns": False,
        "packing": False,
        "dataset_text_field": "",
        "dataset_kwargs": {"skip_prepare_dataset": True},
        "report_to": "none",
    }
    if dev_records is not None:
        sft_cfg_kwargs["eval_steps"] = args.eval_steps

    training_args = SFTConfig(
        **prepare_trainer_config_kwargs(
            SFTConfig,
            sft_cfg_kwargs,
            warmup_ratio=args.warmup_ratio,
            eval_strategy="steps" if dev_records is not None else None,
            max_seq_length=args.max_seq_length,
        )
    )

    trainer_kwargs: dict[str, Any] = {
        "model": model,
        "args": training_args,
        "train_dataset": train_dataset,
        "eval_dataset": eval_dataset,
        "data_collator": collator,
        "callbacks": callbacks,
    }
    trainer_sig = inspect.signature(SFTTrainer.__init__)
    if "processing_class" in trainer_sig.parameters:
        trainer_kwargs["processing_class"] = processor
    else:
        trainer_kwargs["tokenizer"] = processor

    trainer = SFTTrainer(**trainer_kwargs)
    train_result = trainer.train(
        resume_from_checkpoint=str(resume_ckpt) if resume_ckpt is not None else None
    )

    final_adapter_dir = output_dir / "final_adapter"
    model.save_pretrained(str(final_adapter_dir))
    processor.save_pretrained(str(final_adapter_dir))
    print(f"[sft] Saved final language-only LoRA adapter to {final_adapter_dir}", flush=True)

    if drive_dir is not None:
        drive_run_root = drive_dir.parent if drive_dir.name == "checkpoints" else drive_dir
        sync_checkpoint_to_drive(final_adapter_dir, drive_run_root, save_total_limit=0)

    gguf_cmds: list[str] = []
    if args.merge_bf16_dir:
        merge_dir = Path(args.merge_bf16_dir).resolve()
        merge_dir.mkdir(parents=True, exist_ok=True)
        print(f"[sft] Merging language-only LoRA into bf16 checkpoint: {merge_dir}", flush=True)
        model.save_pretrained_merged(str(merge_dir), processor, save_method="merged_16bit")
        gguf_cmds = build_gguf_commands(
            merge_bf16_dir=merge_dir,
            run_name=args.run_name,
            model_name=args.model,
            enable_thinking=enable_thinking,
        )
        print("[sft] Next steps (GGUF conversion paired with untouched base mmproj):", flush=True)
        for cmd in gguf_cmds:
            print(f"  {cmd}", flush=True)

    summary = {
        "run_name": args.run_name,
        "model": args.model,
        "enable_thinking": enable_thinking,
        "train_count": len(train_records),
        "dev_count": len(dev_records) if dev_records else 0,
        "max_seq_length": args.max_seq_length,
        "train_max_tokens": train_len_audit.max_tokens,
        "lora_audit": lora_audit.to_dict(),
        "global_step": int(getattr(train_result, "global_step", 0)),
        "training_loss": float(getattr(train_result, "training_loss", 0.0)),
        "resumed_from_checkpoint": str(resume_ckpt) if resume_ckpt is not None else None,
        "final_adapter_dir": str(final_adapter_dir),
        "merge_bf16_dir": str(Path(args.merge_bf16_dir).resolve()) if args.merge_bf16_dir else None,
        "gguf_commands": gguf_cmds,
    }
    summary_path = output_dir / "sft_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if drive_dir is not None:
        drive_run_root = drive_dir.parent if drive_dir.name == "checkpoints" else drive_dir
        drive_run_root.mkdir(parents=True, exist_ok=True)
        tmp_summary = drive_run_root / ".sft_summary.json.tmp"
        shutil.copy2(summary_path, tmp_summary)
        tmp_summary.replace(drive_run_root / "sft_summary.json")
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    run_sft(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
