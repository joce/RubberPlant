"""Stage 2 single-turn GRPO / RLVR trainer over `linux-x64` Native AOT CLI (BP.5 §6.3).

Initializes language-only bf16 LoRA from the winning Stage 1 SFT checkpoint and optimizes
the hierarchical verifiable reward (`ml/training/grpo_reward.py`) via TRL `GRPOTrainer`
and a persistent `CliWorkerPool` (zero OpenGL viewer calls inside GRPO).
"""

from __future__ import annotations

import argparse
import inspect
import json
import sys
from collections import Counter
from collections.abc import Sequence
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
        required=True,
        help="Path to §5.3 grpo_train.jsonl (single-turn verifiable tasks, no silhouette_*).",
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
    return parser


def _ensure_language_lora_trainable(model: Any) -> None:
    """Ensure loaded PEFT LoRA language adapters have `requires_grad=True` (never vision)."""
    from training.sft_train import is_vision_or_projector_param

    has_trainable = any(p.requires_grad for _, p in model.named_parameters())
    if has_trainable:
        return
    for name, param in model.named_parameters():
        if "lora_" in name and not is_vision_or_projector_param(name):
            param.requires_grad = True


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


def configure_grpo_tokenizer(processor: Any) -> Any:
    """Ensure left-padding and a defined pad token on the tokenizer passed to `GRPOTrainer`."""
    tok_obj = getattr(processor, "tokenizer", processor)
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


def run_grpo(args: argparse.Namespace) -> dict[str, Any]:
    """Execute Stage 2 single-turn GRPO over verifiable `rubberplant` CLI rewards."""
    _ensure_import_paths()

    eff_grad_accum = resolve_grpo_grad_accum(
        args.grad_accum,
        num_generations=args.num_generations,
        per_device_batch_size=1,
    )

    from training.dataset import (
        load_grpo_jsonl,
        render_chat_template,
        verify_grpo_prompt_lengths,
    )
    from training.grpo_reward import GrpoRewardEngine, RewardBreakdown, make_trl_reward_func
    from training.sft_train import (
        apply_language_only_lora,
        audit_language_only_lora,
        build_gguf_commands,
        prepare_trainer_config_kwargs,
        resolve_resume_checkpoint,
        sync_checkpoint_to_drive,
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
    resume_ckpt = resolve_resume_checkpoint(
        args.resume_from_checkpoint, output_dir=output_dir, drive_dir=drive_dir
    )
    if resume_ckpt is not None:
        print(f"[grpo] Will resume training from checkpoint: {resume_ckpt}", flush=True)

    print(f"[grpo] Loading GRPO task dataset: {grpo_path}", flush=True)
    records = load_grpo_jsonl(
        grpo_path,
        expected_prompt_pack_sha256=args.expected_prompt_pack_sha256,
        verify_prompt_pack=bool(args.verify_prompt_pack),
        max_records=args.max_samples,
    )
    validate_grpo_text_only_prompts(records)
    records_by_id = {rec.id: rec for rec in records}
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

    model, processor = FastVisionModel.from_pretrained(
        model_name=str(sft_adapter),
        max_seq_length=max_total_len,
        load_in_4bit=False,
        use_gradient_checkpointing="unsloth",
    )

    # --- Pre-flight Gate 1: Zero-truncation check on all GRPO prompts ---
    print(
        f"[grpo] Checking zero prompt truncation (max_prompt_length={args.max_prompt_length})...",
        flush=True,
    )
    prompt_audit = verify_grpo_prompt_lengths(
        records,
        processor,
        dataset_dir=grpo_path.parent,
        max_prompt_length=args.max_prompt_length,
        enable_thinking=False,
    )
    print(
        f"[grpo] GRPO prompts OK: min={prompt_audit.min_tokens}, "
        f"mean={prompt_audit.mean_tokens:.1f}, max={prompt_audit.max_tokens} "
        f"({prompt_audit.max_record_id})",
        flush=True,
    )

    # Attach or resume language-only bf16 LoRA & audit frozen vision/projector params.
    if (sft_adapter / "adapter_config.json").is_file():
        FastVisionModel.for_training(model)
        _ensure_language_lora_trainable(model)
        lora_audit = audit_language_only_lora(model, strict=True)
    else:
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

    # Pre-render non-thinking prompts (`enable_thinking=False`) so TRL never enables CoT thinking.
    ds_rows: list[dict[str, Any]] = []
    for rec in records:
        prompt_text, _, _, _ = render_chat_template(
            processor,
            rec.prompt_messages,
            dataset_dir=grpo_path.parent,
            add_generation_prompt=True,
            enable_thinking=False,
            load_images=False,
        )
        ds_rows.append({"prompt": prompt_text, "record_id": rec.id})
    train_dataset = Dataset.from_list(ds_rows)

    batch_log_path = output_dir / "grpo_reward_log.jsonl"
    batch_counter = [0]

    def _log_batch(breakdowns: list[RewardBreakdown]) -> None:
        batch_counter[0] += 1
        n = max(1, len(breakdowns))
        stops = Counter(b.stopped_at or "passed_all_gates" for b in breakdowns)
        mean_r = sum(b.reward for b in breakdowns) / n
        mean_pt = sum(b.p_target for b in breakdowns) / n
        mean_tok = sum(b.completion_tokens for b in breakdowns) / n
        anti_cheats = sum(1 for b in breakdowns if b.anti_cheat_penalty < 0.0)
        entry = {
            "batch": batch_counter[0],
            "count": len(breakdowns),
            "mean_reward": round(mean_r, 4),
            "mean_p_target": round(mean_pt, 4),
            "mean_tokens": round(mean_tok, 1),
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

        callbacks.append(_DriveSyncCallback())

    with GrpoRewardEngine(
        cli_binary=args.cli_binary,
        workers=args.cli_workers,
        timeout_s=args.cli_timeout_s,
        base_dir=base_dir,
        max_completion_length=args.max_completion_length,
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

        tok_obj = configure_grpo_tokenizer(processor)
        trainer_kwargs: dict[str, Any] = {
            "model": model,
            "reward_funcs": [reward_func],
            "args": grpo_args,
            "train_dataset": train_dataset,
            "callbacks": callbacks,
        }
        if "processing_class" in inspect.signature(GRPOTrainer.__init__).parameters:
            trainer_kwargs["processing_class"] = tok_obj
        else:
            trainer_kwargs["tokenizer"] = tok_obj

        trainer = GRPOTrainer(**trainer_kwargs)
        train_result = trainer.train(
            resume_from_checkpoint=str(resume_ckpt) if resume_ckpt is not None else None
        )

    final_adapter_dir = output_dir / "final_grpo_adapter"
    model.save_pretrained(str(final_adapter_dir))
    processor.save_pretrained(str(final_adapter_dir))
    print(f"[grpo] Saved final GRPO LoRA adapter to {final_adapter_dir}", flush=True)

    if drive_dir is not None:
        sync_checkpoint_to_drive(final_adapter_dir, drive_dir, save_total_limit=0)

    gguf_cmds: list[str] = []
    if args.merge_bf16_dir:
        merge_dir = Path(args.merge_bf16_dir).resolve()
        merge_dir.mkdir(parents=True, exist_ok=True)
        model.save_pretrained_merged(str(merge_dir), processor, save_method="merged_16bit")
        gguf_cmds = build_gguf_commands(merge_bf16_dir=merge_dir, run_name=args.run_name)
        print("[grpo] GGUF export commands (paired with untouched base mmproj):", flush=True)
        for cmd in gguf_cmds:
            print(f"  {cmd}", flush=True)

    summary = {
        "run_name": args.run_name,
        "sft_adapter": str(sft_adapter),
        "grpo_tasks": len(records),
        "prompt_max_tokens": prompt_audit.max_tokens,
        "max_prompt_length": args.max_prompt_length,
        "max_completion_length": args.max_completion_length,
        "num_generations": args.num_generations,
        "beta": args.beta,
        "lr": args.lr,
        "lora_audit": lora_audit.to_dict(),
        "global_step": int(getattr(train_result, "global_step", 0)),
        "resumed_from_checkpoint": str(resume_ckpt) if resume_ckpt is not None else None,
        "final_adapter_dir": str(final_adapter_dir),
        "reward_log_jsonl": str(batch_log_path),
        "gguf_commands": gguf_cmds,
    }
    (output_dir / "grpo_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    run_grpo(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
