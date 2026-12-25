"""Hierarchical verifiable GRPO reward engine over `CliWorkerPool` (BP.5 §6.3).

Reuses `rubberplant_ai` primitives directly:
- `extract_response` (`rubberplant_ai.agent.extractor`)
- `evaluate_assertions` (`rubberplant_ai.bench.assertions`)
- `normalize_rules_tokens` (`rubberplant_ai.corpus.similarity`)
- `CliWorkerPool` / `CliWorker` / `DEFAULT_BUDGET` (`rubberplant_ai.bridge`)

Never spawns an OpenGL viewer and never applies naive `count == 0` rule-firing penalties.
"""

from __future__ import annotations

import difflib
import hashlib
import math
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rubberplant_ai.agent.extractor import extract_response
from rubberplant_ai.agent.prompts import estimate_tokens
from rubberplant_ai.bench.assertions import AssertionOutcome, evaluate_assertions, resolve_metric
from rubberplant_ai.bench.schema import (
    AssertionSpec,
    SilhouetteBandRatioAssertion,
    SilhouetteWidthRatioAssertion,
    StatsDeltaVsStarterAssertion,
    StatsRangeAssertion,
    StatsRatioVsStarterAssertion,
)
from rubberplant_ai.bridge import (
    DEFAULT_BUDGET,
    BridgeError,
    CliWorker,
    CliWorkerPool,
    ExecutionBudget,
)
from rubberplant_ai.corpus.similarity import normalize_rules_tokens

from .dataset import GrpoRecord

REWARD_MIN = -1.00
REWARD_MAX = 2.00

GATE1_FAIL_REWARD = -1.00
GATE1_PASS_BONUS = 0.10

GATE2_FAIL_REWARD = -0.60
GATE2_COMPILE_BONUS = 0.20
GATE2_ZERO_WARN_BONUS = 0.10

GATE3_BUDGET_FAIL_REWARD = -0.40
GATE3_EMPTY_FAIL_REWARD = -0.35
GATE3_PASS_BONUS = 0.20
MIN_GEOMETRY_PRIMITIVES = 20

GATE35_NOOP_REWARD = -0.30

GATE4_EDIT_TARGET_WEIGHT = 0.80
GATE4_EDIT_PRES_WEIGHT = 0.30
GATE4_GEN_TARGET_WEIGHT = 1.10
GATE4_SMOOTH_MAX = 0.15

PARAM_EDIT_SIMILARITY_FLOOR = 0.90
PARAM_EDIT_ANTICHEAT_PENALTY = -0.40

CONCISE_BONUS_MAX = 0.15
CONCISE_FULL_TOKENS = 2200
CONCISE_ZERO_TOKENS = 2800
OVERLONG_PENALTY_MAX = -0.25
DEFAULT_MAX_COMPLETION_LENGTH = 3072

# BP.6 §5.3 decoupled bounded-thinking GRPO constants
THINK_BUDGET_FREE_TOKENS = 512
THINK_BUDGET_MAX_TOKENS = 1024
THINK_OVERLONG_PENALTY_MAX = -0.20
TOTAL_PRETRUNC_MARGIN_TOKENS = 384
DEFAULT_MAX_COMPLETION_LENGTH_THINKING = 4608

_THINK_OPEN_TAG = "<think>"
_THINK_CLOSE_TAG = "</think>"
_WARNING_CODE_RE = re.compile(r"\bwarning\s+(RP03\d\d)\b")


@dataclass(frozen=True, slots=True)
class _GrpoEvalTask:
    """Minimal task view consumed by `evaluate_assertions` (`assertions` and `seed`)."""

    assertions: list[AssertionSpec]
    seed: int


@dataclass(frozen=True, slots=True)
class RewardBreakdown:
    """Structured per-rollout reward diagnostics matching BP.5 §6.3."""

    record_id: str
    reward: float
    stopped_at: str | None = None
    reason: str = ""
    gate1: float = 0.0
    gate2: float = 0.0
    gate3: float = 0.0
    gate4: float = 0.0
    smooth_shaping: float = 0.0
    anti_cheat_penalty: float = 0.0
    concise_bonus: float = 0.0
    overlong_penalty: float = 0.0
    think_penalty: float = 0.0
    p_target: float = 0.0
    p_pres: float = 0.0
    rule_similarity: float | None = None
    completion_tokens: int = 0
    think_tokens: int = 0
    answer_tokens: int = 0
    warnings: tuple[str, ...] = ()
    assertion_outcomes: tuple[AssertionOutcome, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "reward": round(self.reward, 6),
            "stopped_at": self.stopped_at,
            "reason": self.reason,
            "gate1": round(self.gate1, 6),
            "gate2": round(self.gate2, 6),
            "gate3": round(self.gate3, 6),
            "gate4": round(self.gate4, 6),
            "smooth_shaping": round(self.smooth_shaping, 6),
            "anti_cheat_penalty": round(self.anti_cheat_penalty, 6),
            "concise_bonus": round(self.concise_bonus, 6),
            "overlong_penalty": round(self.overlong_penalty, 6),
            "think_penalty": round(self.think_penalty, 6),
            "p_target": round(self.p_target, 6),
            "p_pres": round(self.p_pres, 6),
            "rule_similarity": (
                round(self.rule_similarity, 6) if self.rule_similarity is not None else None
            ),
            "completion_tokens": self.completion_tokens,
            "think_tokens": self.think_tokens,
            "answer_tokens": self.answer_tokens,
            "warnings": list(self.warnings),
            "assertion_outcomes": [o.to_dict() for o in self.assertion_outcomes],
        }


def _extract_warnings(stderr: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for line in stderr.replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if s and _WARNING_CODE_RE.search(s) and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _as_finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _check_gate3_geometry(stats: Mapping[str, Any]) -> str | None:
    """Verify finite bbox, `total_primitives >= 20`, and `width_max > 0` (§6.3 Gate 3)."""
    geom = stats.get("geometry")
    if not isinstance(geom, Mapping):
        return "stats missing 'geometry' object"

    bbox = geom.get("bbox")
    if not isinstance(bbox, Mapping):
        return "geometry bbox is null or missing"

    for key in ("min", "max", "extent"):
        vec = bbox.get(key)
        if not isinstance(vec, list) or len(vec) != 3:
            return f"geometry bbox.{key} must be a 3-element vector"
        if any(_as_finite_float(v) is None for v in vec):
            return f"geometry bbox.{key} contains non-finite values"

    height = _as_finite_float(geom.get("height"))
    crown_width = _as_finite_float(geom.get("crown_width"))
    if height is None or crown_width is None:
        return "geometry height or crown_width is non-finite"
    if height <= 0.0 and crown_width <= 0.0:
        return "geometry has zero extent (height <= 0 and crown_width <= 0)"

    total_prims = 0
    for key in ("segment_count", "polygon_count", "gc_count", "surface_count"):
        v = geom.get(key, 0)
        if isinstance(v, int) and not isinstance(v, bool):
            total_prims += v
    if total_prims < MIN_GEOMETRY_PRIMITIVES:
        return f"total_primitives={total_prims} < {MIN_GEOMETRY_PRIMITIVES}"

    width_max = _as_finite_float(geom.get("width_max"))
    if width_max is None or width_max <= 0.0:
        return f"width_max={width_max!r} <= 0"

    return None


def _normalize_whitespace(source: str) -> str:
    return " ".join(source.split())


def _canonical_stats_for_noop(stats: Mapping[str, Any]) -> dict[str, Any]:
    """Canonicalize geometry + derivation stats (ignoring `rule_firings[*].line`)."""

    def _norm(obj: Any) -> Any:
        if isinstance(obj, bool) or obj is None or isinstance(obj, str):
            return obj
        if isinstance(obj, (int, float)):
            f = float(obj)
            return round(0.0 if f == 0.0 else f, 7) if math.isfinite(f) else None
        if isinstance(obj, list):
            return [_norm(v) for v in obj]
        if isinstance(obj, Mapping):
            return {str(k): _norm(v) for k, v in sorted(obj.items())}
        return str(obj)

    geom = stats.get("geometry")
    deriv = stats.get("derivation")
    canon_deriv: dict[str, Any] = {}
    if isinstance(deriv, Mapping):
        for k, v in deriv.items():
            if k == "rule_firings" and isinstance(v, list):
                canon_firings = [
                    (
                        str(entry.get("predecessor", "")),
                        int(entry.get("arity", 0)),
                        int(entry.get("count", 0)),
                    )
                    for entry in v
                    if isinstance(entry, Mapping)
                ]
                canon_deriv["rule_firings"] = sorted(canon_firings)
            else:
                canon_deriv[str(k)] = _norm(v)

    return {
        "geometry": _norm(geom) if isinstance(geom, Mapping) else None,
        "derivation": canon_deriv,
    }


def _stats_equal_for_noop(
    cand_stats: Mapping[str, Any],
    starter_stats: Mapping[str, Any] | None,
) -> bool:
    if starter_stats is None:
        return False
    return _canonical_stats_for_noop(cand_stats) == _canonical_stats_for_noop(starter_stats)


def _trigram_set(tokens: tuple[str, ...]) -> set[tuple[str, str, str]]:
    if len(tokens) < 3:
        return {("", "", tok) for tok in tokens}
    return {(tokens[i], tokens[i + 1], tokens[i + 2]) for i in range(len(tokens) - 2)}


def compute_rule_similarity(starter_source: str, candidate_source: str) -> float:
    """Compute normalized structural rule similarity in `[0.0, 1.0]` via `normalize_rules_tokens`.

    Valid `let`/`settings`/in-rule numeric `param_edit` changes yield `1.000`. Taking
    `min(sequence_ratio, trigram_jaccard)` catches both rule rewrites and appended spike rules.
    """
    left = normalize_rules_tokens(starter_source)
    right = normalize_rules_tokens(candidate_source)
    if left == right:
        return 1.0
    if not left or not right:
        return 0.0
    seq = difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()
    lgrams = _trigram_set(left)
    rgrams = _trigram_set(right)
    jac = len(lgrams & rgrams) / len(lgrams | rgrams)
    return min(seq, jac)


def _clamp(value: float, lo: float, hi: float) -> float:
    """Clamp `value` to `[lo, hi]`, returning `lo` on NaN so NaN can never become `+2.00`."""
    if math.isnan(value):
        return lo
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


def _target_assertion_progress(
    assertion: AssertionSpec,
    outcome: AssertionOutcome,
    cand_stats: Mapping[str, Any],
    starter_stats: Mapping[str, Any] | None,
) -> float:
    """Return smooth progress `q ∈ [0.0, 1.0]` for one target assertion."""
    if outcome.passed:
        return 1.0

    if isinstance(assertion, StatsRatioVsStarterAssertion):
        if not isinstance(outcome.measured, Mapping):
            return 0.0
        ratio = _as_finite_float(outcome.measured.get("ratio"))
        if ratio is None or ratio <= 0.0:
            return 0.0
        if assertion.min_ratio is not None and ratio < assertion.min_ratio:
            if assertion.min_ratio > 1.0:
                return _clamp((ratio - 1.0) / (assertion.min_ratio - 1.0), 0.0, 0.999)
            return _clamp(ratio / assertion.min_ratio, 0.0, 0.999) * 0.5
        if assertion.max_ratio is not None and ratio > assertion.max_ratio:
            if assertion.max_ratio < 1.0:
                return _clamp((1.0 - ratio) / (1.0 - assertion.max_ratio), 0.0, 0.999)
            return _clamp(assertion.max_ratio / ratio, 0.0, 0.999) * 0.5
        return 0.0

    if isinstance(assertion, StatsDeltaVsStarterAssertion):
        if not isinstance(outcome.measured, Mapping):
            return 0.0
        delta = _as_finite_float(outcome.measured.get("delta"))
        if delta is None:
            return 0.0
        if assertion.min_delta is not None and delta < assertion.min_delta:
            if assertion.min_delta > 0.0:
                return _clamp(delta / assertion.min_delta, 0.0, 0.999)
            # Only grant overshoot credit if target interval lies strictly below 0 (max_delta < 0).
            if assertion.max_delta is not None and assertion.max_delta < 0.0:
                scale = max(abs(assertion.min_delta), 1.0)
                return _clamp(0.5 / (1.0 + (assertion.min_delta - delta) / scale), 0.0, 0.999)
            return 0.0
        if assertion.max_delta is not None and delta > assertion.max_delta:
            if assertion.max_delta < 0.0:
                return _clamp(delta / assertion.max_delta, 0.0, 0.999)
            # Only grant overshoot credit if target interval lies strictly above 0 (min_delta > 0).
            if assertion.min_delta is not None and assertion.min_delta > 0.0:
                scale = max(abs(assertion.max_delta), 1.0)
                return _clamp(0.5 / (1.0 + (delta - assertion.max_delta) / scale), 0.0, 0.999)
            return 0.0
        return 0.0

    if isinstance(assertion, StatsRangeAssertion):
        val = resolve_metric(cand_stats, assertion.metric)
        if val is None:
            return 0.0
        starter_val = (
            resolve_metric(starter_stats, assertion.metric) if starter_stats is not None else None
        )
        if assertion.min is not None and val < assertion.min:
            if starter_val is not None and starter_val < assertion.min:
                return _clamp((val - starter_val) / (assertion.min - starter_val), 0.0, 0.999)
            if assertion.min > 0.0:
                return _clamp(val / assertion.min, 0.0, 0.999)
            scale = max(abs(assertion.min), 1.0)
            return _clamp(1.0 / (1.0 + (assertion.min - val) / scale), 0.0, 0.999)
        if assertion.max is not None and val > assertion.max:
            if starter_val is not None and starter_val > assertion.max:
                return _clamp((starter_val - val) / (starter_val - assertion.max), 0.0, 0.999)
            if assertion.max > 0.0:
                return _clamp(assertion.max / val, 0.0, 0.999)
            if assertion.max < 0.0:
                # Negative upper bound (e.g. root depth min_y <= -1.0): 0 credit for val >= 0.
                return _clamp(val / assertion.max, 0.0, 0.999)
            return 0.0
        return 0.0

    return 0.0


def parse_thinking_completion(completion_text: str) -> tuple[str | None, str | None, str | None]:
    """Strictly split a bounded-thinking GRPO completion into `(think_body, answer_body, error)`.

    Supports both:
    - Prompt-prefilled completions (where the prompt ended with `<think>\\n` so the completion
      starts directly inside the scratchpad and closes with `</think>`), and
    - Standalone completions starting with `<think>...</think>`.

    Rejects missing `</think>`, empty scratchpad/answer, or duplicate/stray `<think>`/`</think>`
    tags as Gate 1 FAIL (`-1.00`).
    """
    if not completion_text or not completion_text.strip():
        return None, None, "empty thinking completion"

    normalized = completion_text.replace("\r\n", "\n").replace("\r", "\n")
    stripped_lead = normalized.lstrip()
    body = (
        stripped_lead[len(_THINK_OPEN_TAG) :]
        if stripped_lead.startswith(_THINK_OPEN_TAG)
        else normalized
    )

    close_idx = body.find(_THINK_CLOSE_TAG)
    if close_idx < 0:
        return None, None, "missing closing </think> tag"

    think_raw = body[:close_idx]
    answer_raw = body[close_idx + len(_THINK_CLOSE_TAG) :]

    if _THINK_OPEN_TAG in think_raw or _THINK_CLOSE_TAG in think_raw:
        return None, None, "duplicate <think> or </think> tag inside thinking block"
    if _THINK_OPEN_TAG in answer_raw or _THINK_CLOSE_TAG in answer_raw:
        return None, None, "stray <think> or </think> tag in post-</think> answer"

    think_clean = think_raw.strip()
    answer_clean = answer_raw.strip()
    if not think_clean:
        return None, None, "empty <think> scratchpad"
    if not answer_clean:
        return None, None, "empty post-</think> answer"

    return think_clean, answer_clean, None


def compute_thinking_budget_penalty(
    think_tokens: int,
    *,
    free_tokens: int = THINK_BUDGET_FREE_TOKENS,
    max_tokens: int = THINK_BUDGET_MAX_TOKENS,
    max_penalty: float = THINK_OVERLONG_PENALTY_MAX,
) -> float:
    """BP.6 §5.3 thinking-budget penalty: `0.0` <= 512, linear ramp to `-0.20` over 512..1024."""
    tok = max(0, int(think_tokens))
    if tok <= free_tokens:
        return 0.0
    if max_tokens <= free_tokens or tok >= max_tokens:
        return max_penalty
    frac = (tok - free_tokens) / float(max_tokens - free_tokens)
    return max_penalty * frac


def compute_total_pretrunc_penalty(
    completion_tokens: int,
    *,
    max_completion_length: int,
    margin: int = TOTAL_PRETRUNC_MARGIN_TOKENS,
    max_penalty: float = OVERLONG_PENALTY_MAX,
) -> float:
    """BP.6 §5.3 pre-truncation ramp (`0.0 -> -0.25` over final `margin` tokens before ceiling)."""
    tok = max(0, int(completion_tokens))
    ramp_start = max(0, int(max_completion_length) - max(1, int(margin)))
    if tok <= ramp_start:
        return 0.0
    if max_completion_length <= ramp_start or tok >= max_completion_length:
        return max_penalty
    frac = (tok - ramp_start) / float(max_completion_length - ramp_start)
    return max_penalty * frac


def compute_concise_shaping(
    *,
    completion_tokens: int,
    p_target: float,
    full_tokens: int = CONCISE_FULL_TOKENS,
    zero_tokens: int = CONCISE_ZERO_TOKENS,
    max_completion_length: int = DEFAULT_MAX_COMPLETION_LENGTH,
    starter_tokens: int | None = None,
) -> tuple[float, float]:
    """Compute `(concise_bonus, overlong_penalty)` per BP.5 §6.3.

    - `concise_bonus` is gated on `p_target`: `+0.15 * p_target` for `tok <= eff_full`,
      linearly decaying to `0.0` at `eff_zero`, and `0.0` above `eff_zero`.
    - `overlong_penalty` is UNCONDITIONAL (never multiplied by `p_target`): `0.0` for
      `tok <= eff_zero`, linearly ramping to `-0.25` at `max_completion_length`,
      clamped at `-0.25` above `max_completion_length`.
    - When `max_completion_length > 3072` and an edit task has a large `starter_tokens`,
      `eff_full` / `eff_zero` shift upward to preserve headroom for minimal edits without
      incentivizing rule stripping while keeping a pre-truncation ramp near the ceiling.
    """
    eff_full = full_tokens
    eff_zero = zero_tokens
    if (
        starter_tokens is not None
        and starter_tokens > 0
        and max_completion_length > DEFAULT_MAX_COMPLETION_LENGTH
    ):
        ramp_floor = max(
            zero_tokens,
            max_completion_length - (DEFAULT_MAX_COMPLETION_LENGTH - CONCISE_ZERO_TOKENS),
        )
        eff_zero = max(zero_tokens, min(ramp_floor, starter_tokens + 450))
        eff_full = max(full_tokens, min(eff_zero - 200, starter_tokens + 250))

    tok = max(0, int(completion_tokens))
    if tok <= eff_full:
        bonus = CONCISE_BONUS_MAX * p_target
    elif tok < eff_zero:
        frac = (eff_zero - tok) / float(eff_zero - eff_full)
        bonus = CONCISE_BONUS_MAX * p_target * frac
    else:
        bonus = 0.0

    if tok <= eff_zero:
        penalty = 0.0
    elif max_completion_length <= eff_zero or tok >= max_completion_length:
        penalty = OVERLONG_PENALTY_MAX
    else:
        frac = (tok - eff_zero) / float(max_completion_length - eff_zero)
        penalty = OVERLONG_PENALTY_MAX * frac

    return bonus, penalty


def _resolve_record_base_dir(
    record_base_dir: str,
    default_base_dir: Path | None,
) -> Path:
    raw = Path(record_base_dir)
    if raw.is_absolute():
        if raw.is_dir():
            return raw
        if default_base_dir is not None and default_base_dir.is_dir():
            return default_base_dir
        return raw
    if default_base_dir is not None:
        if default_base_dir.name == raw.name and default_base_dir.is_dir():
            return default_base_dir
        joined = default_base_dir / raw
        if joined.is_dir():
            return joined
        return default_base_dir
    return raw.resolve()


class GrpoRewardEngine:
    """Batched parallel GRPO verifiable reward engine backed by `CliWorkerPool`."""

    def __init__(
        self,
        *,
        pool: CliWorkerPool | None = None,
        cli_binary: str | Path | Sequence[str] | None = None,
        workers: int | None = None,
        timeout_s: float = 5.0,
        max_restarts: int = 2,
        budget: ExecutionBudget = DEFAULT_BUDGET,
        base_dir: str | Path | None = None,
        repo_root: Path | None = None,
        max_completion_length: int = DEFAULT_MAX_COMPLETION_LENGTH,
        token_counter: Callable[[str], int] | None = None,
        enable_thinking: bool = False,
        think_free_tokens: int = THINK_BUDGET_FREE_TOKENS,
        think_max_tokens: int = THINK_BUDGET_MAX_TOKENS,
    ) -> None:
        if max_completion_length <= CONCISE_ZERO_TOKENS:
            raise ValueError(
                f"max_completion_length ({max_completion_length}) must be > {CONCISE_ZERO_TOKENS}"
            )
        self._owns_pool = pool is None
        self._pool: CliWorkerPool = (
            pool
            if pool is not None
            else CliWorkerPool(
                max_workers=workers,
                binary=cli_binary,
                timeout_s=timeout_s,
                max_restarts=max_restarts,
                default_budget=budget,
                repo_root=repo_root,
            )
        )
        self.budget = budget
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else None
        self.max_completion_length = max_completion_length
        self._token_counter = token_counter
        self.enable_thinking = enable_thinking
        self.think_free_tokens = think_free_tokens
        self.think_max_tokens = think_max_tokens
        self._starter_stats_cache: dict[tuple[str, int, str, str], dict[str, Any]] = {}
        self._cache_lock = threading.Lock()

    def __enter__(self) -> GrpoRewardEngine:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying `CliWorkerPool` if owned by this engine."""
        if self._owns_pool:
            self._pool.close()

    def _count_tokens(self, text: str, explicit_tokens: int | None) -> int:
        if explicit_tokens is not None:
            return max(0, int(explicit_tokens))
        if self._token_counter is not None:
            return max(0, int(self._token_counter(text)))
        return estimate_tokens(text)

    def _get_starter_stats(
        self,
        cli: CliWorker,
        record: GrpoRecord,
        resolved_base_dir: Path,
    ) -> dict[str, Any] | None:
        if record.starter_stats is not None:
            return record.starter_stats
        if record.starter_source is None:
            return None
        src_sha = hashlib.sha256(record.starter_source.encode("utf-8")).hexdigest()
        cache_key = (record.id, record.seed, src_sha, str(resolved_base_dir))
        with self._cache_lock:
            if cache_key in self._starter_stats_cache:
                return self._starter_stats_cache[cache_key]
        try:
            resp = cli.stats(
                source=record.starter_source,
                base_dir=resolved_base_dir,
                args=["--seed", str(record.seed)],
                budget=self.budget,
            )
            stats = resp.json_stdout() if resp.ok else None
        except BridgeError:
            return None
        if stats is not None:
            with self._cache_lock:
                self._starter_stats_cache[cache_key] = stats
        return stats

    def _validate_no_silhouette_assertions(self, record: GrpoRecord) -> None:
        for idx, assertion in enumerate(record.assertions):
            if isinstance(
                assertion, (SilhouetteWidthRatioAssertion, SilhouetteBandRatioAssertion)
            ) or assertion.kind.startswith("silhouette_"):
                raise ValueError(
                    f"GrpoRecord {record.id!r} assertions[{idx}] contains viewer-only "
                    f"{assertion.kind!r}, forbidden in CLI-only GRPO"
                )

    def score_with_worker(
        self,
        cli: CliWorker,
        record: GrpoRecord,
        completion_text: str,
        *,
        completion_tokens: int | None = None,
    ) -> RewardBreakdown:
        """Score one candidate completion on an already-checked-out `CliWorker`."""
        self._validate_no_silhouette_assertions(record)
        tok = self._count_tokens(completion_text, completion_tokens)
        resolved_base_dir = _resolve_record_base_dir(record.base_dir, self.base_dir)

        # --- Gate 1: Extraction (and strict `<think>...</think>` parsing when enabled) ---
        think_tok = 0
        answer_tok = tok
        extract_target = completion_text
        if self.enable_thinking:
            think_body, answer_body, think_err = parse_thinking_completion(completion_text)
            if think_err is not None or think_body is None or answer_body is None:
                # Attribute full token length to think_tokens on unclosed `<think>` so runaway
                # thinking rollouts are never masked as `think_tokens=0` in reward logs.
                unclosed_think = think_err == "missing closing </think> tag"
                return RewardBreakdown(
                    record_id=record.id,
                    reward=GATE1_FAIL_REWARD,
                    stopped_at="gate1_extract",
                    reason=think_err or "invalid thinking completion",
                    completion_tokens=tok,
                    think_tokens=(tok if unclosed_think else 0),
                    answer_tokens=0,
                )
            think_tok = self._count_tokens(think_body, None)
            answer_tok = self._count_tokens(answer_body, None)
            extract_target = answer_body

        ext = extract_response(extract_target, turn_kind="draft")
        if ext.kind != "code" or ext.source is None:
            return RewardBreakdown(
                record_id=record.id,
                reward=GATE1_FAIL_REWARD,
                stopped_at="gate1_extract",
                reason=ext.error or "failed to extract ```rp block",
                completion_tokens=tok,
                think_tokens=think_tok,
                answer_tokens=answer_tok,
            )
        candidate_source = ext.source
        gate1 = GATE1_PASS_BONUS

        # --- Gate 2: Compile (`check`) ---
        try:
            check_resp = cli.check(source=candidate_source, base_dir=resolved_base_dir)
        except BridgeError as exc:
            return RewardBreakdown(
                record_id=record.id,
                reward=GATE2_FAIL_REWARD,
                stopped_at="gate2_compile",
                reason=f"cli check bridge failure: {exc}",
                gate1=gate1,
                completion_tokens=tok,
                think_tokens=think_tok,
                answer_tokens=answer_tok,
            )
        if not check_resp.ok:
            return RewardBreakdown(
                record_id=record.id,
                reward=GATE2_FAIL_REWARD,
                stopped_at="gate2_compile",
                reason=check_resp.stderr.strip() or "rubberplant check failed",
                gate1=gate1,
                completion_tokens=tok,
                think_tokens=think_tok,
                answer_tokens=answer_tok,
            )

        check_warnings = _extract_warnings(check_resp.stderr)
        gate2_after_check = GATE2_COMPILE_BONUS + (
            GATE2_ZERO_WARN_BONUS if not check_warnings else 0.0
        )

        # --- Gate 3: Budget & Geometry (`stats`) ---
        try:
            stats_resp = cli.stats(
                source=candidate_source,
                base_dir=resolved_base_dir,
                args=["--seed", str(record.seed)],
                budget=self.budget,
            )
        except BridgeError as exc:
            return RewardBreakdown(
                record_id=record.id,
                reward=GATE3_BUDGET_FAIL_REWARD,
                stopped_at="gate3_budget",
                reason=f"cli stats bridge failure: {exc}",
                gate1=gate1,
                gate2=gate2_after_check,
                completion_tokens=tok,
                think_tokens=think_tok,
                answer_tokens=answer_tok,
                warnings=tuple(check_warnings),
            )
        if not stats_resp.ok:
            return RewardBreakdown(
                record_id=record.id,
                reward=GATE3_BUDGET_FAIL_REWARD,
                stopped_at="gate3_budget",
                reason=stats_resp.stderr.strip() or "rubberplant stats failed",
                gate1=gate1,
                gate2=gate2_after_check,
                completion_tokens=tok,
                think_tokens=think_tok,
                answer_tokens=answer_tok,
                warnings=tuple(check_warnings),
            )
        try:
            cand_stats = stats_resp.json_stdout()
        except BridgeError as exc:
            return RewardBreakdown(
                record_id=record.id,
                reward=GATE3_BUDGET_FAIL_REWARD,
                stopped_at="gate3_budget",
                reason=f"invalid stats JSON: {exc}",
                gate1=gate1,
                gate2=gate2_after_check,
                completion_tokens=tok,
                think_tokens=think_tok,
                answer_tokens=answer_tok,
                warnings=tuple(check_warnings),
            )

        all_warnings: list[str] = list(check_warnings)
        for w in _extract_warnings(stats_resp.stderr):
            if w not in all_warnings:
                all_warnings.append(w)

        gate2 = GATE2_COMPILE_BONUS + (GATE2_ZERO_WARN_BONUS if not all_warnings else 0.0)

        geom_err = _check_gate3_geometry(cand_stats)
        if geom_err is not None:
            return RewardBreakdown(
                record_id=record.id,
                reward=GATE3_EMPTY_FAIL_REWARD,
                stopped_at="gate3_geometry",
                reason=geom_err,
                gate1=gate1,
                gate2=gate2,
                completion_tokens=tok,
                think_tokens=think_tok,
                answer_tokens=answer_tok,
                warnings=tuple(all_warnings),
            )
        gate3 = GATE3_PASS_BONUS

        # --- Gate 3.5: No-Op Edit Guard (verbatim check) ---
        is_edit = record.category in ("param_edit", "struct_edit")
        if (
            is_edit
            and record.starter_source is not None
            and _normalize_whitespace(candidate_source)
            == _normalize_whitespace(record.starter_source)
        ):
            return RewardBreakdown(
                record_id=record.id,
                reward=GATE35_NOOP_REWARD,
                stopped_at="gate35_noop",
                reason="verbatim whitespace-normalized copy of starter_source",
                gate1=gate1,
                gate2=gate2,
                gate3=gate3,
                completion_tokens=tok,
                think_tokens=think_tok,
                answer_tokens=answer_tok,
                warnings=tuple(all_warnings),
            )

        starter_stats = self._get_starter_stats(cli, record, resolved_base_dir) if is_edit else None

        # --- Gate 4: Role-Separated Assertions ---
        try:
            outcomes = evaluate_assertions(
                _GrpoEvalTask(assertions=record.assertions, seed=record.seed),  # type: ignore[arg-type]
                candidate_source=candidate_source,
                candidate_stats=cand_stats,
                base_dir=resolved_base_dir,
                cli=cli,
                viewer=None,
                budget=self.budget,
                starter_source=record.starter_source,
                starter_stats=starter_stats,
            )
        except BridgeError as exc:
            return RewardBreakdown(
                record_id=record.id,
                reward=GATE3_BUDGET_FAIL_REWARD,
                stopped_at="gate4_bridge",
                reason=f"assertion probe bridge failure: {exc}",
                gate1=gate1,
                gate2=gate2,
                gate3=gate3,
                completion_tokens=tok,
                think_tokens=think_tok,
                answer_tokens=answer_tok,
                warnings=tuple(all_warnings),
            )

        target_pairs = [
            (a, o) for a, o in zip(record.assertions, outcomes, strict=True) if o.role == "target"
        ]
        pres_pairs = [
            (a, o)
            for a, o in zip(record.assertions, outcomes, strict=True)
            if o.role == "preservation"
        ]

        target_passed = sum(1 for _, o in target_pairs if o.passed)
        p_target = (target_passed / len(target_pairs)) if target_pairs else 0.0
        p_pres = (
            (sum(1 for _, o in pres_pairs if o.passed) / len(pres_pairs)) if pres_pairs else 1.0
        )

        # --- Gate 3.5: No-Op Edit Guard (0 target passed + identical stats) ---
        if is_edit and target_pairs and target_passed == 0 and _stats_equal_for_noop(
            cand_stats, starter_stats
        ):
            return RewardBreakdown(
                record_id=record.id,
                reward=GATE35_NOOP_REWARD,
                stopped_at="gate35_noop",
                reason="0 target assertions passed and candidate stats equal starter_stats",
                gate1=gate1,
                gate2=gate2,
                gate3=gate3,
                p_target=0.0,
                p_pres=p_pres,
                completion_tokens=tok,
                think_tokens=think_tok,
                answer_tokens=answer_tok,
                warnings=tuple(all_warnings),
                assertion_outcomes=tuple(outcomes),
            )

        # Smooth distance shaping s ∈ [0.0, 0.15] across target assertions.
        if target_pairs:
            mean_prog = sum(
                _target_assertion_progress(a, o, cand_stats, starter_stats)
                for a, o in target_pairs
            ) / len(target_pairs)
            smooth = GATE4_SMOOTH_MAX * _clamp(mean_prog, 0.0, 1.0)
        else:
            smooth = 0.0

        if is_edit:
            pres_gate = 1.0 if p_target > 0.0 else 0.0
            gate4 = (
                GATE4_EDIT_TARGET_WEIGHT * p_target
                + smooth
                + GATE4_EDIT_PRES_WEIGHT * p_pres * pres_gate
            )
        else:
            gate4 = GATE4_GEN_TARGET_WEIGHT * p_target + smooth

        # --- Anti-Cheat Guard (`param_edit`) ---
        rule_sim: float | None = None
        anti_cheat = 0.0
        if record.category == "param_edit" and record.starter_source is not None:
            rule_sim = compute_rule_similarity(record.starter_source, candidate_source)
            if rule_sim < PARAM_EDIT_SIMILARITY_FLOOR:
                anti_cheat = PARAM_EDIT_ANTICHEAT_PENALTY

        # --- Concise-Output & Bounded-Thinking Shaping ---
        starter_tok = (
            self._count_tokens(record.starter_source, None)
            if record.starter_source is not None
            else None
        )
        think_penalty = 0.0
        if self.enable_thinking:
            # Decouple answer conciseness from `<think>` tokens so healthy 200-512 tok traces
            # keep full concise bonus (preventing thinking collapse), apply dedicated thinking
            # budget penalty over 512..1024, and preserve total-length pre-truncation ramp.
            concise_bonus, ans_overlong = compute_concise_shaping(
                completion_tokens=answer_tok,
                p_target=p_target,
                max_completion_length=self.max_completion_length,
                starter_tokens=starter_tok,
            )
            total_pretrunc = compute_total_pretrunc_penalty(
                tok, max_completion_length=self.max_completion_length
            )
            overlong_penalty = min(ans_overlong, total_pretrunc)
            think_penalty = compute_thinking_budget_penalty(
                think_tok,
                free_tokens=self.think_free_tokens,
                max_tokens=self.think_max_tokens,
            )
        else:
            concise_bonus, overlong_penalty = compute_concise_shaping(
                completion_tokens=tok,
                p_target=p_target,
                max_completion_length=self.max_completion_length,
                starter_tokens=starter_tok,
            )

        raw_total = (
            gate1
            + gate2
            + gate3
            + gate4
            + anti_cheat
            + concise_bonus
            + overlong_penalty
            + think_penalty
        )
        clamped = _clamp(raw_total, REWARD_MIN, REWARD_MAX)

        return RewardBreakdown(
            record_id=record.id,
            reward=clamped,
            stopped_at=None,
            reason="ok",
            gate1=gate1,
            gate2=gate2,
            gate3=gate3,
            gate4=gate4,
            smooth_shaping=smooth,
            anti_cheat_penalty=anti_cheat,
            concise_bonus=concise_bonus,
            overlong_penalty=overlong_penalty,
            think_penalty=think_penalty,
            p_target=p_target,
            p_pres=p_pres,
            rule_similarity=rule_sim,
            completion_tokens=tok,
            think_tokens=think_tok,
            answer_tokens=answer_tok,
            warnings=tuple(all_warnings),
            assertion_outcomes=tuple(outcomes),
        )

    def score_candidate(
        self,
        record: GrpoRecord,
        completion_text: str,
        *,
        completion_tokens: int | None = None,
    ) -> RewardBreakdown:
        """Score a single rollout using one worker from `CliWorkerPool`."""
        return self._pool.submit(
            lambda cli: self.score_with_worker(
                cli,
                record,
                completion_text,
                completion_tokens=completion_tokens,
            )
        ).result()

    def score_batch(
        self,
        items: Sequence[tuple[GrpoRecord, str, int | None] | tuple[GrpoRecord, str]],
    ) -> list[RewardBreakdown]:
        """Score a batch of rollouts in parallel across `CliWorkerPool`, preserving order."""

        def _eval(
            cli: CliWorker,
            item: tuple[GrpoRecord, str, int | None] | tuple[GrpoRecord, str],
        ) -> RewardBreakdown:
            if len(item) == 3:
                rec, text, tok = item
            else:
                rec, text = item
                tok = None
            return self.score_with_worker(cli, rec, text, completion_tokens=tok)

        return self._pool.map(_eval, items)


def _extract_completion_text(item: Any) -> str:
    """Normalize TRL `GRPOTrainer` completion entry (`str` or conversational message list)."""
    if item is None:
        return ""
    if isinstance(item, str):
        return item
    if isinstance(item, Sequence):
        if not item:
            return ""
        last = item[-1]
        if last is None:
            return ""
        if isinstance(last, Mapping):
            content = last.get("content")
            if content is None:
                return ""
            if isinstance(content, str):
                return content
            if isinstance(content, Sequence):
                return "".join(
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, Mapping)
                    and part.get("type") == "text"
                    and part.get("text") is not None
                )
            return str(content)
        return str(last)
    return str(item)


def _count_completion_ids(
    cids: Any,
    *,
    pad_token_id: int | None,
    eos_token_id: int | None,
) -> int | None:
    """Count unpadded completion tokens from TRL `completion_ids`."""
    raw = cids.tolist() if hasattr(cids, "tolist") else cids
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return None
    seq = [int(t) for t in raw]
    if not seq:
        return 0
    if pad_token_id is not None and eos_token_id is not None and pad_token_id == eos_token_id:
        for idx, tid in enumerate(seq):
            if tid == eos_token_id:
                return idx + 1
        return len(seq)
    if pad_token_id is not None:
        return sum(1 for tid in seq if tid != pad_token_id)
    return len(seq)


def make_trl_reward_func(
    engine: GrpoRewardEngine,
    records_by_id: Mapping[str, GrpoRecord],
    *,
    tokenizer: Any | None = None,
    on_batch_scored: Callable[[list[RewardBreakdown]], None] | None = None,
) -> Callable[..., list[float]]:
    """Wrap `GrpoRewardEngine` as a TRL `GRPOTrainer` reward function."""
    tok_obj = getattr(tokenizer, "tokenizer", tokenizer) if tokenizer is not None else None
    raw_pad = getattr(tok_obj, "pad_token_id", None) if tok_obj is not None else None
    raw_eos = getattr(tok_obj, "eos_token_id", None) if tok_obj is not None else None
    pad_token_id = (
        int(raw_pad) if isinstance(raw_pad, int) and not isinstance(raw_pad, bool) else None
    )
    eos_token_id = (
        int(raw_eos) if isinstance(raw_eos, int) and not isinstance(raw_eos, bool) else None
    )

    def _reward_func(
        prompts: Sequence[Any],
        completions: Sequence[Any],
        **kwargs: Any,
    ) -> list[float]:
        del prompts
        raw_ids = kwargs.get("record_id") or kwargs.get("id")
        if raw_ids is None or len(raw_ids) != len(completions):
            raise ValueError(
                "GRPO dataset must pass 'record_id' (or 'id') column aligned with completions"
            )
        completion_ids_list = kwargs.get("completion_ids")

        batch_items: list[tuple[GrpoRecord, str, int | None]] = []
        for idx, (rid, comp) in enumerate(zip(raw_ids, completions, strict=True)):
            rec = records_by_id.get(str(rid))
            if rec is None:
                raise KeyError(f"unknown GRPO record_id {rid!r}")
            text = _extract_completion_text(comp)
            tok_count: int | None = None
            if completion_ids_list is not None and idx < len(completion_ids_list):
                tok_count = _count_completion_ids(
                    completion_ids_list[idx],
                    pad_token_id=pad_token_id,
                    eos_token_id=eos_token_id,
                )
            elif tok_obj is not None:
                try:
                    encoded = tok_obj(text, add_special_tokens=False)
                    input_ids = (
                        encoded["input_ids"] if isinstance(encoded, Mapping) else encoded.input_ids
                    )
                    tok_count = len(input_ids)
                except Exception:
                    tok_count = None
            batch_items.append((rec, text, tok_count))

        breakdowns = engine.score_batch(batch_items)
        if on_batch_scored is not None:
            on_batch_scored(breakdowns)
        return [b.reward for b in breakdowns]

    _reward_func.__name__ = "rubberplant_verifiable_reward"
    return _reward_func
