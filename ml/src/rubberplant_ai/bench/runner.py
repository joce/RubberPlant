"""Benchmark suite runner, stage-aware metric aggregation, and `run_manifest.json`."""

from __future__ import annotations

import contextlib
import json
import math
import queue
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..agent import (
    AgentConfig,
    AgentResult,
    AgentRunner,
    BatchVerificationBackend,
    PromptPackVersion,
    TurnRecord,
    find_unexercised_rules,
    load_prompt_pack,
    sanitize_task_id,
)
from ..bridge import (
    CliWorker,
    ViewerWorker,
    find_repo_root,
    resolve_cli_binary,
    resolve_viewer_binary,
)
from ..clients import ModelClient
from .assertions import (
    AssertionOutcome,
    SilhouetteCache,
    evaluate_assertions,
    prewarm_starter_silhouettes,
)
from .memorization import (
    audit_generation_memorization,
    summarize_generation_subject_split,
)
from .schema import (
    BenchmarkSuite,
    BenchmarkTask,
    TaskCategory,
    compute_file_sha256,
    compute_text_sha256,
    load_benchmark_suite,
)

_CATEGORIES: tuple[TaskCategory, ...] = ("param_edit", "struct_edit", "generation")


def final_verified_turn(result: AgentResult) -> TurnRecord | None:
    """Return the turn that produced `final_rp` (handling `<ACCEPT/>` on critique turns)."""
    if not result.turns:
        return None
    if result.final_status == "accepted" and len(result.turns) >= 2:
        return result.turns[-2]
    return result.turns[-1]


def _json_safe(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _git_metadata(repo_root: Path) -> dict[str, Any]:
    def _run(args: list[str]) -> str | None:
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()

    sha = _run(["rev-parse", "HEAD"])
    branch = _run(["rev-parse", "--abbrev-ref", "HEAD"])
    status = _run(["status", "--porcelain"])
    dirty: bool | None = bool(status) if status is not None else None
    return {"sha": sha, "branch": branch, "dirty": dirty}


@dataclass(frozen=True, slots=True)
class TaskRunResult:
    """Complete evaluation outcome for one benchmark task."""

    task_id: str
    category: TaskCategory
    instruction: str
    starter_path: str | None
    seed: int
    final_status: str
    final_ok: bool
    compile_at_1: bool
    compile_at_3: bool
    zero_warning: bool
    budget_pass: bool
    render_pass: bool
    constraint_pass_all: bool
    constraint_pass_rate: float
    unexercised_rules_count: int | None
    assertions: tuple[AssertionOutcome, ...] = field(default_factory=tuple)
    turns_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    estimated_usd: float | None = None
    wall_time_s: float = 0.0
    starter_png_rel: str | None = None
    final_png_rel: str | None = None
    starter_stats: dict[str, Any] | None = None
    final_stats: dict[str, Any] | None = None
    final_rp: str | None = None
    diagnostics: tuple[str, ...] = field(default_factory=tuple)
    draft_candidates_tried: int = 1

    def to_dict(self) -> dict[str, Any]:
        return _json_safe(
            {
                "task_id": self.task_id,
                "category": self.category,
                "instruction": self.instruction,
                "starter_path": self.starter_path,
                "seed": self.seed,
                "final_status": self.final_status,
                "final_ok": self.final_ok,
                "compile_at_1": self.compile_at_1,
                "compile_at_3": self.compile_at_3,
                "zero_warning": self.zero_warning,
                "budget_pass": self.budget_pass,
                "render_pass": self.render_pass,
                "constraint_pass_all": self.constraint_pass_all,
                "constraint_pass_rate": self.constraint_pass_rate,
                "unexercised_rules_count": self.unexercised_rules_count,
                "assertions": [a.to_dict() for a in self.assertions],
                "turns_count": self.turns_count,
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
                "cached_tokens": self.cached_tokens,
                "estimated_usd": self.estimated_usd,
                "wall_time_s": round(self.wall_time_s, 3),
                "starter_png_rel": self.starter_png_rel,
                "final_png_rel": self.final_png_rel,
                "starter_stats": self.starter_stats,
                "final_stats": self.final_stats,
                "final_rp": self.final_rp,
                "diagnostics": list(self.diagnostics),
                "draft_candidates_tried": self.draft_candidates_tried,
            }
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskRunResult:
        return cls(
            task_id=str(data["task_id"]),
            category=data["category"],
            instruction=str(data["instruction"]),
            starter_path=data.get("starter_path"),
            seed=int(data["seed"]),
            final_status=str(data["final_status"]),
            final_ok=bool(data["final_ok"]),
            compile_at_1=bool(data["compile_at_1"]),
            compile_at_3=bool(data["compile_at_3"]),
            zero_warning=bool(data["zero_warning"]),
            budget_pass=bool(data["budget_pass"]),
            render_pass=bool(data["render_pass"]),
            constraint_pass_all=bool(data["constraint_pass_all"]),
            constraint_pass_rate=float(data["constraint_pass_rate"]),
            unexercised_rules_count=data.get("unexercised_rules_count"),
            assertions=tuple(
                AssertionOutcome.from_dict(a) for a in (data.get("assertions") or ())
            ),
            turns_count=int(data.get("turns_count") or 0),
            input_tokens=int(data.get("input_tokens") or 0),
            output_tokens=int(data.get("output_tokens") or 0),
            cached_tokens=int(data.get("cached_tokens") or 0),
            estimated_usd=(
                None if data.get("estimated_usd") is None else float(data["estimated_usd"])
            ),
            wall_time_s=float(data.get("wall_time_s") or 0.0),
            starter_png_rel=data.get("starter_png_rel"),
            final_png_rel=data.get("final_png_rel"),
            starter_stats=data.get("starter_stats"),
            final_stats=data.get("final_stats"),
            final_rp=data.get("final_rp"),
            diagnostics=tuple(str(d) for d in (data.get("diagnostics") or ())),
            draft_candidates_tried=int(data.get("draft_candidates_tried") or 1),
        )


def _aggregate_group(items: Sequence[TaskRunResult]) -> dict[str, Any]:
    n = len(items)
    if n == 0:
        return {
            "task_count": 0,
            "compile@1": 0.0,
            "compile@3": 0.0,
            "zero_warning": 0.0,
            "budget_pass": 0.0,
            "render_pass": 0.0,
            "constraint_pass_all": 0.0,
            "constraint_pass_mean": 0.0,
            "informational": {
                "unexercised_rules_free_rate": 0.0,
                "avg_unexercised_rules": 0.0,
            },
            "avg_turns": 0.0,
            "avg_draft_candidates": 0.0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_cached_tokens": 0,
            "wall_time_s": 0.0,
            "estimated_usd": None,
        }

    unex_counts = [
        t.unexercised_rules_count for t in items if t.unexercised_rules_count is not None
    ]
    unex_free = sum(1 for c in unex_counts if c == 0) / len(unex_counts) if unex_counts else 0.0
    avg_unex = (sum(unex_counts) / len(unex_counts)) if unex_counts else 0.0
    costs = [t.estimated_usd for t in items if t.estimated_usd is not None]
    total_usd = (
        round(sum(costs), 6)
        if len(costs) == n and n > 0
        else (round(sum(costs), 6) if costs else None)
    )

    return {
        "task_count": n,
        "compile@1": round(sum(1 for t in items if t.compile_at_1) / n, 4),
        "compile@3": round(sum(1 for t in items if t.compile_at_3) / n, 4),
        "zero_warning": round(sum(1 for t in items if t.zero_warning) / n, 4),
        "budget_pass": round(sum(1 for t in items if t.budget_pass) / n, 4),
        "render_pass": round(sum(1 for t in items if t.render_pass) / n, 4),
        "constraint_pass_all": round(sum(1 for t in items if t.constraint_pass_all) / n, 4),
        "constraint_pass_mean": round(sum(t.constraint_pass_rate for t in items) / n, 4),
        "informational": {
            "unexercised_rules_free_rate": round(unex_free, 4),
            "avg_unexercised_rules": round(avg_unex, 3),
        },
        "avg_turns": round(sum(t.turns_count for t in items) / n, 3),
        "avg_draft_candidates": round(sum(t.draft_candidates_tried for t in items) / n, 3),
        "total_input_tokens": sum(t.input_tokens for t in items),
        "total_output_tokens": sum(t.output_tokens for t in items),
        "total_cached_tokens": sum(t.cached_tokens for t in items),
        "wall_time_s": round(sum(t.wall_time_s for t in items), 3),
        "estimated_usd": total_usd,
    }


def _evaluate_one_task(
    task: BenchmarkTask,
    *,
    client: ModelClient,
    cli: CliWorker,
    viewer: ViewerWorker,
    prompt_pack: Any,
    agent_config: AgentConfig,
    repo_root: Path,
    run_dir: Path,
    trace_jsonl: Path,
) -> TaskRunResult:
    t0 = time.monotonic()
    safe_id = sanitize_task_id(task.id)
    if len(task.id) > 80:
        safe_id = f"{safe_id[:64]}_{compute_text_sha256(task.id)[:8]}"
    task_art_dir = run_dir / "artifacts" / safe_id
    task_art_dir.mkdir(parents=True, exist_ok=True)
    base_dir = (repo_root / task.base_dir).resolve()

    backend = BatchVerificationBackend(cli, viewer)
    task_cfg = AgentConfig(
        temperature=agent_config.temperature,
        max_tokens=agent_config.max_tokens,
        seed=task.seed,
        model_seed=agent_config.model_seed,
        thinking_level=agent_config.thinking_level,
        budget=agent_config.budget,
        contact_sheet_size=agent_config.contact_sheet_size,
        attach_starter_image=agent_config.attach_starter_image,
        draft_candidates=agent_config.draft_candidates,
        draft_retry_temperature=agent_config.draft_retry_temperature,
    )
    runner = AgentRunner(
        client,
        backend,
        prompt_pack=prompt_pack,
        config=task_cfg,
        repo_root=repo_root,
    )

    starter_source: str | None = None
    starter_stats: dict[str, Any] | None = None
    starter_png_rel: str | None = None
    starter_cache: SilhouetteCache | None = None

    if task.category in ("param_edit", "struct_edit"):
        assert task.starter_path is not None
        starter_file = (repo_root / task.starter_path).resolve()
        starter_source = (
            starter_file.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        )
        starter_verif = backend.verify(
            starter_source,
            base_dir=base_dir,
            seed=task.seed,
            budget=task_cfg.budget,
            contact_sheet_size=task_cfg.contact_sheet_size,
        )
        if not starter_verif.ok or starter_verif.stats is None:
            raise RuntimeError(
                f"starter for {task.id!r} failed verification ({starter_verif.status}): "
                f"{'; '.join(starter_verif.diagnostics)}"
            )
        starter_stats = starter_verif.stats
        if starter_verif.contact_sheet_png is not None:
            sp_out = task_art_dir / "starter.png"
            sp_out.write_bytes(starter_verif.contact_sheet_png)
            starter_png_rel = sp_out.relative_to(run_dir).as_posix()
        starter_cache = prewarm_starter_silhouettes(
            task,
            starter_source=starter_source,
            starter_stats=starter_stats,
            base_dir=base_dir,
            viewer=viewer,
            budget=task_cfg.budget,
        )

        agent_res = runner.run_edit(
            starter_source,
            task.instruction,
            task_id=task.id,
            base_dir=base_dir,
            artifacts_dir=run_dir / "artifacts",
            trace_jsonl=trace_jsonl,
        )
    else:
        agent_res = runner.run_generate(
            task.instruction,
            task_id=task.id,
            base_dir=base_dir,
            artifacts_dir=run_dir / "artifacts",
            trace_jsonl=trace_jsonl,
        )

    final_turn = final_verified_turn(agent_res)
    compile_at_1 = bool(agent_res.turns and agent_res.turns[0].check_ok)
    compile_at_3 = bool(final_turn is not None and final_turn.check_ok)
    budget_pass = bool(final_turn is not None and final_turn.stats_ok)
    zero_warning = bool(
        final_turn is not None
        and final_turn.check_ok
        and final_turn.stats_ok
        and len(final_turn.warnings) == 0
    )
    render_pass = bool(final_turn is not None and final_turn.render_ok)

    final_png_rel: str | None = None
    if final_turn is not None and final_turn.png_path:
        src_png = Path(final_turn.png_path)
        if src_png.is_file():
            dst_png = task_art_dir / "final.png"
            shutil.copyfile(src_png, dst_png)
            final_png_rel = dst_png.relative_to(run_dir).as_posix()

    unexercised_count: int | None = None
    if agent_res.final_stats is not None:
        unexercised_count = len(find_unexercised_rules(agent_res.final_stats))

    if agent_res.final_ok and agent_res.final_rp is not None and agent_res.final_stats is not None:
        outcomes = tuple(
            evaluate_assertions(
                task,
                candidate_source=agent_res.final_rp,
                candidate_stats=agent_res.final_stats,
                base_dir=base_dir,
                cli=cli,
                viewer=viewer,
                budget=task_cfg.budget,
                starter_source=starter_source,
                starter_stats=starter_stats,
                starter_cache=starter_cache,
            )
        )
    else:
        reason = (
            "; ".join(final_turn.diagnostics)
            if final_turn is not None and final_turn.diagnostics
            else (
                final_turn.extract_error
                if final_turn is not None and final_turn.extract_error
                else "final_rp did not pass engine verification"
            )
        )
        outcomes = tuple(
            AssertionOutcome(
                kind=a.kind,
                role=a.role,
                passed=False,
                summary=f"not evaluated: {reason}",
            )
            for a in task.assertions
        )

    passed_n = sum(1 for o in outcomes if o.passed)
    pass_rate = passed_n / len(outcomes) if outcomes else 0.0
    pass_all = bool(outcomes) and passed_n == len(outcomes)

    diags = tuple(final_turn.diagnostics) if final_turn is not None else ()
    if not diags and final_turn is not None and final_turn.extract_error:
        diags = (final_turn.extract_error,)

    draft_candidates_tried = (
        len(agent_res.turns[0].draft_candidates)
        if agent_res.turns and agent_res.turns[0].draft_candidates is not None
        else 1
    )

    return TaskRunResult(
        task_id=task.id,
        category=task.category,
        instruction=task.instruction,
        starter_path=task.starter_path,
        seed=task.seed,
        final_status=agent_res.final_status,
        final_ok=agent_res.final_ok,
        compile_at_1=compile_at_1,
        compile_at_3=compile_at_3,
        zero_warning=zero_warning,
        budget_pass=budget_pass,
        render_pass=render_pass,
        constraint_pass_all=pass_all,
        constraint_pass_rate=pass_rate,
        unexercised_rules_count=unexercised_count,
        assertions=outcomes,
        turns_count=len(agent_res.turns),
        input_tokens=agent_res.total_usage.input_tokens,
        output_tokens=agent_res.total_usage.output_tokens,
        cached_tokens=agent_res.total_usage.cached_tokens,
        estimated_usd=agent_res.estimated_usd,
        wall_time_s=time.monotonic() - t0,
        starter_png_rel=starter_png_rel,
        final_png_rel=final_png_rel,
        starter_stats=starter_stats,
        final_stats=agent_res.final_stats,
        final_rp=agent_res.final_rp,
        diagnostics=diags,
        draft_candidates_tried=draft_candidates_tried,
    )


@dataclass(frozen=True, slots=True)
class BenchmarkRunReport:
    """Aggregate report returned by `run_benchmark`."""

    run_dir: str
    suite: str
    model: str
    provider: str
    manifest_path: str
    summary_path: str
    results_path: str
    overall: dict[str, Any]
    by_category: dict[str, dict[str, Any]]
    tasks: tuple[TaskRunResult, ...]
    wall_time_s: float
    generation_memorization: dict[str, Any] | None = None
    generation_subject_split: dict[str, Any] | None = None

    def to_summary_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "suite": self.suite,
            "model": self.model,
            "provider": self.provider,
            "run_dir": self.run_dir,
            "manifest_path": self.manifest_path,
            "results_path": self.results_path,
            "wall_time_s": round(self.wall_time_s, 3),
            "overall": self.overall,
            "by_category": self.by_category,
        }
        if self.generation_subject_split is not None:
            payload["generation_subject_split"] = self.generation_subject_split
        if self.generation_memorization is not None:
            payload["generation_memorization"] = self.generation_memorization
        payload["tasks"] = [
            {
                "task_id": t.task_id,
                "category": t.category,
                "final_status": t.final_status,
                "compile_at_1": t.compile_at_1,
                "compile_at_3": t.compile_at_3,
                "zero_warning": t.zero_warning,
                "budget_pass": t.budget_pass,
                "render_pass": t.render_pass,
                "constraint_pass_all": t.constraint_pass_all,
                "constraint_pass_rate": round(t.constraint_pass_rate, 4),
                "unexercised_rules_count": t.unexercised_rules_count,
                "turns_count": t.turns_count,
                "draft_candidates_tried": t.draft_candidates_tried,
                "estimated_usd": t.estimated_usd,
            }
            for t in self.tasks
        ]
        return _json_safe(payload)


def run_benchmark(
    *,
    suite_path: Path,
    client_factory: Callable[[], ModelClient],
    run_dir: Path,
    agent_config: AgentConfig | None = None,
    prompt_pack_version: PromptPackVersion | None = None,
    category: TaskCategory | None = None,
    task_ids: Sequence[str] | None = None,
    workers: int = 2,
    cli_binary: str | Path | None = None,
    viewer_binary: str | Path | None = None,
    repo_root: Path | None = None,
    resume: bool = False,
    on_task_done: Callable[[int, int, TaskRunResult], None] | None = None,
) -> BenchmarkRunReport:
    """Execute a benchmark suite with exclusive `(CliWorker, ViewerWorker)` ownership."""
    if not 1 <= workers <= 4:
        raise ValueError(f"workers must be in 1..4, got {workers}")

    t_start = time.monotonic()
    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
    suite_resolved = Path(suite_path).resolve()
    suite_obj: BenchmarkSuite = load_benchmark_suite(suite_resolved)

    selected = list(suite_obj.tasks)
    if category is not None:
        selected = [t for t in selected if t.category == category]
    if task_ids:
        wanted = set(task_ids)
        found = {t.id for t in selected}
        missing = sorted(wanted - found)
        if missing:
            raise ValueError("requested task_id(s) not found in suite: " + ", ".join(missing))
        selected = [t for t in selected if t.id in wanted]
    if not selected:
        raise ValueError("no matching benchmark tasks selected")

    eff_cfg = AgentConfig() if agent_config is None else agent_config
    eff_pack_version: PromptPackVersion = (
        prompt_pack_version
        if prompt_pack_version is not None
        else ("v2" if suite_obj.version >= 2 else "v1")
    )
    pack = load_prompt_pack(root, version=eff_pack_version)
    out_dir = Path(run_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    trace_jsonl = out_dir / "trajectories.jsonl"
    results_jsonl = out_dir / "results.jsonl"
    manifest_json = out_dir / "run_manifest.json"
    summary_json = out_dir / "summary.json"

    cli_spec = resolve_cli_binary(cli_binary, repo_root=root)
    viewer_spec = resolve_viewer_binary(viewer_binary, repo_root=root)

    starter_hashes: dict[str, str] = {}
    for task in selected:
        if task.starter_path is not None:
            sp = (root / task.starter_path).resolve()
            starter_hashes[task.id] = compute_text_sha256(sp.read_text(encoding="utf-8-sig"))

    with contextlib.ExitStack() as stack:
        probe_client = client_factory()
        probe_close = getattr(probe_client, "close", None)
        if callable(probe_close):
            stack.callback(probe_close)
        profile = probe_client.profile

        manifest_payload = _json_safe(
            {
                "schema_version": 1,
                "created_at_utc": datetime.now(UTC).isoformat(),
                "git": _git_metadata(root),
                "benchmark": {
                    "path": str(suite_resolved),
                    "suite": suite_obj.suite,
                    "version": suite_obj.version,
                    "task_count": len(selected),
                    "sha256": compute_file_sha256(suite_resolved),
                    "starter_hashes": starter_hashes,
                },
                "prompt_pack": {
                    "version": pack.version,
                    "sha256": pack.sha256,
                    "total_tokens": pack.total_tokens,
                    "digest_tokens": pack.digest_tokens,
                    "exemplars_tokens": pack.exemplars_tokens,
                    "exemplars": [ex.filename for ex in pack.exemplars],
                },
                "model": {
                    "provider": profile.provider,
                    "provider_alias": profile.provider_alias,
                    "model": profile.model,
                    "base_url": profile.base_url,
                    "supports_vision": profile.supports_vision,
                    "is_local": profile.is_local,
                },
                "generation": {
                    "temperature": eff_cfg.temperature,
                    "max_tokens": eff_cfg.max_tokens,
                    "thinking_level": eff_cfg.thinking_level,
                    "model_seed": eff_cfg.model_seed,
                    "attach_starter_image": eff_cfg.attach_starter_image,
                    "draft_candidates": eff_cfg.draft_candidates,
                    "draft_retry_temperature": eff_cfg.draft_retry_temperature,
                },
                "engine": {
                    "cli_source": cli_spec.source,
                    "cli_argv": list(cli_spec.argv),
                    "viewer_source": viewer_spec.source,
                    "viewer_argv": list(viewer_spec.argv),
                    "default_seed": eff_cfg.seed,
                    "budget": {
                        "max_modules": eff_cfg.budget.max_modules,
                        "max_primitives": eff_cfg.budget.max_primitives,
                    },
                },
                "render": {
                    "contact_sheet_size": eff_cfg.contact_sheet_size,
                    "assertion_silhouette_size": 384,
                    "assertion_camera_margin": 2.2,
                    "multi_seed_silhouette_size": 256,
                },
                "filters": {
                    "category": category,
                    "task_ids": list(task_ids) if task_ids else None,
                },
            }
        )
        if resume and manifest_json.is_file():
            try:
                prev_manifest = json.loads(manifest_json.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError(
                    f"cannot resume: unreadable existing {manifest_json}: {exc}"
                ) from exc
            prev_filters = prev_manifest.get("filters") or {}
            prev_tids = prev_filters.get("task_ids")
            cur_tids = manifest_payload["filters"]["task_ids"]
            prev_gen = prev_manifest.get("generation")
            if isinstance(prev_gen, dict):
                prev_gen = {
                    "draft_candidates": 1,
                    "draft_retry_temperature": None,
                    **prev_gen,
                }
            checks = (
                (
                    "benchmark.sha256",
                    (prev_manifest.get("benchmark") or {}).get("sha256"),
                    manifest_payload["benchmark"]["sha256"],
                ),
                (
                    "benchmark.starter_hashes",
                    (prev_manifest.get("benchmark") or {}).get("starter_hashes"),
                    manifest_payload["benchmark"]["starter_hashes"],
                ),
                (
                    "prompt_pack.sha256",
                    (prev_manifest.get("prompt_pack") or {}).get("sha256"),
                    manifest_payload["prompt_pack"]["sha256"],
                ),
                (
                    "model.provider",
                    (prev_manifest.get("model") or {}).get("provider"),
                    manifest_payload["model"]["provider"],
                ),
                (
                    "model.model",
                    (prev_manifest.get("model") or {}).get("model"),
                    manifest_payload["model"]["model"],
                ),
                (
                    "model.supports_vision",
                    (prev_manifest.get("model") or {}).get("supports_vision"),
                    manifest_payload["model"]["supports_vision"],
                ),
                ("generation", prev_gen, manifest_payload["generation"]),
                (
                    "engine.default_seed",
                    (prev_manifest.get("engine") or {}).get("default_seed"),
                    manifest_payload["engine"]["default_seed"],
                ),
                (
                    "engine.budget",
                    (prev_manifest.get("engine") or {}).get("budget"),
                    manifest_payload["engine"]["budget"],
                ),
                ("render", prev_manifest.get("render"), manifest_payload["render"]),
                (
                    "filters.category",
                    prev_filters.get("category"),
                    manifest_payload["filters"]["category"],
                ),
                (
                    "filters.task_ids",
                    sorted(prev_tids) if isinstance(prev_tids, list) else prev_tids,
                    sorted(cur_tids) if isinstance(cur_tids, list) else cur_tids,
                ),
            )
            mismatches = [
                f"{field} ({old!r} != {new!r})" for field, old, new in checks if old != new
            ]
            if mismatches:
                raise ValueError(
                    "cannot resume incompatible run directory: " + "; ".join(mismatches)
                )

        manifest_json.write_text(
            json.dumps(manifest_payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )

        results_by_id: dict[str, TaskRunResult] = {}
        selected_by_id = {t.id: t for t in selected}
        if resume and results_jsonl.is_file():
            for raw_line in results_jsonl.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    parsed_row = json.loads(line)
                    loaded = TaskRunResult.from_dict(parsed_row)
                except (ValueError, KeyError, TypeError):
                    continue
                task_def = selected_by_id.get(loaded.task_id)
                if (
                    task_def is not None
                    and loaded.category == task_def.category
                    and loaded.seed == task_def.seed
                ):
                    results_by_id[loaded.task_id] = loaded

        with results_jsonl.open("w", encoding="utf-8", newline="\n") as fh:
            for t in selected:
                prev = results_by_id.get(t.id)
                if prev is not None:
                    fh.write(
                        json.dumps(
                            prev.to_dict(),
                            ensure_ascii=False,
                            separators=(",", ":"),
                            allow_nan=False,
                        )
                        + "\n"
                    )

        pending = [t for t in selected if t.id not in results_by_id]
        eff_workers = min(workers, len(pending)) if pending else 0
        slot_queue: queue.Queue[tuple[CliWorker, ViewerWorker, ModelClient]] = queue.Queue()
        for idx in range(eff_workers):
            c_worker = stack.enter_context(
                CliWorker(cli_spec.argv, default_budget=eff_cfg.budget, repo_root=root)
            )
            v_worker = stack.enter_context(
                ViewerWorker(viewer_spec.argv, default_budget=eff_cfg.budget, repo_root=root)
            )
            if idx == 0:
                c_client = probe_client
            else:
                c_client = client_factory()
                c_close = getattr(c_client, "close", None)
                if callable(c_close):
                    stack.callback(c_close)
            slot_queue.put((c_worker, v_worker, c_client))

        done_lock = threading.Lock()
        done_count = len(results_by_id)
        total_tasks = len(selected)

        def _run_slot(task: BenchmarkTask) -> TaskRunResult:
            nonlocal done_count
            c_w, v_w, c_cl = slot_queue.get()
            try:
                res = _evaluate_one_task(
                    task,
                    client=c_cl,
                    cli=c_w,
                    viewer=v_w,
                    prompt_pack=pack,
                    agent_config=eff_cfg,
                    repo_root=root,
                    run_dir=out_dir,
                    trace_jsonl=trace_jsonl,
                )
            finally:
                slot_queue.put((c_w, v_w, c_cl))
            line = json.dumps(
                res.to_dict(),
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            with done_lock:
                with results_jsonl.open("a", encoding="utf-8", newline="\n") as fh:
                    fh.write(line + "\n")
                results_by_id[res.task_id] = res
                done_count += 1
                if on_task_done is not None:
                    on_task_done(done_count, total_tasks, res)
            return res

        if eff_workers == 1:
            for t in pending:
                _run_slot(t)
        elif eff_workers > 1:
            with ThreadPoolExecutor(max_workers=eff_workers, thread_name_prefix="rp-bench") as ex:
                futs = [ex.submit(_run_slot, t) for t in pending]
                for f in futs:
                    f.result()

        results = [results_by_id[t.id] for t in selected]

    with results_jsonl.open("w", encoding="utf-8", newline="\n") as fh:
        for res in results:
            fh.write(
                json.dumps(
                    res.to_dict(),
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                + "\n"
            )

    overall = _aggregate_group(results)
    by_cat: dict[str, dict[str, Any]] = {}
    for cat in _CATEGORIES:
        cat_items = [r for r in results if r.category == cat]
        if cat_items:
            by_cat[cat] = _aggregate_group(cat_items)

    has_generation = any(r.category == "generation" for r in results)
    gen_mem = audit_generation_memorization(results, root) if has_generation else None
    gen_split = (
        summarize_generation_subject_split(results, _aggregate_group)
        if has_generation
        else None
    )

    wall_total = time.monotonic() - t_start
    report = BenchmarkRunReport(
        run_dir=str(out_dir),
        suite=suite_obj.suite,
        model=profile.model,
        provider=profile.provider,
        manifest_path=str(manifest_json),
        summary_path=str(summary_json),
        results_path=str(results_jsonl),
        overall=overall,
        by_category=by_cat,
        tasks=tuple(results),
        wall_time_s=wall_total,
        generation_memorization=gen_mem,
        generation_subject_split=gen_split,
    )
    summary_json.write_text(
        json.dumps(
            _json_safe(report.to_summary_dict()),
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return report


__all__ = [
    "BenchmarkRunReport",
    "TaskRunResult",
    "final_verified_turn",
    "run_benchmark",
]
