"""Stage 1 VLM Catalog Selector & Stage 2 Out-of-Catalog Adapt Mode (BP.4 §7.1)."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..agent import AgentConfig, AgentResult, AgentRunner, VerificationBackend
from ..clients import ImagePart, Message, ModelClient, TextPart, Usage
from ..corpus.let_params import RpSyntaxScanError, parse_top_level_lets
from ..corpus.schema import (
    CATEGORIES,
    MAX_TUNABLE_PARAMS,
    CorpusManifest,
    FamilyEntry,
    TunableParamSpec,
)

_FENCE_TAGGED_JSON_RE = re.compile(r"```(?:json|JSON)\s*\n(.*?)```", re.DOTALL)
_FENCE_ANY_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)


class SelectionParseError(ValueError):
    """Raised when a VLM catalog-selection response cannot be parsed or yields 0 valid families."""


class AdaptModeError(RuntimeError):
    """Raised when Stage 2 out-of-catalog adaptation fails to produce a valid tunable `.rp`."""


@dataclass(frozen=True, slots=True)
class FamilyProposal:
    """One ranked family proposal returned by the Stage 1 VLM catalog selector."""

    family_id: str
    confidence: float | None = None
    rationale: str = ""
    azimuth_hint_deg: float = 0.0
    elevation_hint_deg: float = 0.0
    warm_start: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "family_id": self.family_id,
            "confidence": self.confidence,
            "rationale": self.rationale,
            "camera_hint": {
                "azimuth_deg": self.azimuth_hint_deg,
                "elevation_deg": self.elevation_hint_deg,
            },
            "warm_start": dict(self.warm_start),
        }


@dataclass(frozen=True, slots=True)
class VlmSelectionResult:
    """Parsed Stage 1 VLM catalog selection output + telemetry."""

    candidates: tuple[FamilyProposal, ...]
    out_of_catalog: bool
    raw_text: str
    model: str
    provider: str
    usage: Usage
    latency_ms: float
    estimated_usd: float | None
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidates": [c.to_dict() for c in self.candidates],
            "out_of_catalog": self.out_of_catalog,
            "model": self.model,
            "provider": self.provider,
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "cached_tokens": self.usage.cached_tokens,
            },
            "latency_ms": round(self.latency_ms, 2),
            "estimated_usd": self.estimated_usd,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True, slots=True)
class AdaptedFamilyResult:
    """Result of Stage 2 out-of-catalog adaptation via the 4A agent loop."""

    family_id: str
    starter_family_id: str
    source: str
    tunable_params: dict[str, TunableParamSpec]
    agent_result: AgentResult

    def to_dict(self) -> dict[str, Any]:
        return {
            "family_id": self.family_id,
            "starter_family_id": self.starter_family_id,
            "final_status": self.agent_result.final_status,
            "final_ok": self.agent_result.final_ok,
            "turns": len(self.agent_result.turns),
            "estimated_usd": self.agent_result.estimated_usd,
            "tunable_params": {
                name: {
                    "min": spec.min,
                    "max": spec.max,
                    "default": spec.default,
                    "scale": spec.scale,
                    "description": spec.description,
                }
                for name, spec in self.tunable_params.items()
            },
        }


def build_catalog_summary(
    manifest: CorpusManifest,
    *,
    aspect_ratios: Mapping[str, float] | None = None,
) -> str:
    """Build a compact text catalog of all corpus families for VLM Stage 1 selection."""
    by_cat: dict[str, list[FamilyEntry]] = {}
    for fam in manifest.families:
        by_cat.setdefault(fam.category, []).append(fam)

    lines: list[str] = [
        f"RubberPlant Botanical Catalog ({len(manifest.families)} families across "
        f"{len(by_cat)} categories):"
    ]
    ordered_cats = [c for c in CATEGORIES if c in by_cat] + [
        c for c in sorted(by_cat) if c not in CATEGORIES
    ]
    for cat in ordered_cats:
        lines.append(f"\n## {cat}")
        for fam in sorted(by_cat[cat], key=lambda f: f.family_id):
            param_bits = ", ".join(
                f"{k}[{spec.min:g}..{spec.max:g}]"
                for k, spec in fam.tunable_params.items()
            )
            ar_str = ""
            if aspect_ratios is not None and fam.family_id in aspect_ratios:
                ar_val = float(aspect_ratios[fam.family_id])
                if math.isfinite(ar_val) and ar_val > 0.0:
                    ar_str = f" | ar={ar_val:.2f}"
            tags_str = ",".join(fam.tags[:4])
            lines.append(
                f"- `{fam.family_id}`{ar_str} ({tags_str}): {fam.description} "
                f"| params: {param_bits}"
            )
    return "\n".join(lines)


def _reject_nonfinite(constant: str) -> Any:
    raise SelectionParseError(f"non-finite JSON constant {constant!r} is forbidden")


def _parse_json_object_from_text(raw_text: str) -> dict[str, Any]:
    text = raw_text.lstrip("\ufeff").strip()
    if not text:
        raise SelectionParseError("empty VLM selection response")

    decoder = json.JSONDecoder(parse_constant=_reject_nonfinite)

    # 1. Try json-tagged fenced blocks (last to first), then untagged fenced blocks (last to first).
    fenced_blocks: list[str] = [
        m.group(1).strip() for m in reversed(list(_FENCE_TAGGED_JSON_RE.finditer(text)))
    ]
    for m in reversed(list(_FENCE_ANY_RE.finditer(text))):
        body = m.group(1).strip()
        if body not in fenced_blocks:
            fenced_blocks.append(body)

    last_err: Exception | None = None
    for block in fenced_blocks:
        if not block:
            continue
        try:
            obj = json.loads(block, parse_constant=_reject_nonfinite)
        except SelectionParseError:
            raise
        except json.JSONDecodeError as exc:
            last_err = exc
            continue
        if isinstance(obj, dict):
            return obj

    # 2. Scan every `{` position with `raw_decode` so prose `{...}` does not shadow real JSON.
    pos = 0
    while True:
        start = text.find("{", pos)
        if start == -1:
            break
        try:
            obj, _ = decoder.raw_decode(text, start)
        except SelectionParseError:
            raise
        except json.JSONDecodeError as exc:
            last_err = exc
            pos = start + 1
            continue
        if isinstance(obj, dict):
            return obj
        pos = start + 1

    if last_err is not None:
        raise SelectionParseError(
            f"invalid JSON in VLM selection response: {last_err}"
        ) from last_err
    raise SelectionParseError("no JSON object found in VLM selection response")


def _parse_finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        f = float(val)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def _parse_bool_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() == "true"
    return False


def parse_selection_response(
    raw_text: str,
    manifest: CorpusManifest,
    *,
    top_k: int = 3,
) -> tuple[tuple[FamilyProposal, ...], bool, tuple[str, ...]]:
    """Parse and validate VLM JSON selection output against `manifest`."""
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError(f"top_k must be >= 1, got {top_k!r}")

    payload = _parse_json_object_from_text(raw_text)

    raw_candidates = payload.get("candidates")
    if raw_candidates is None and isinstance(payload.get("family_id"), str):
        raw_candidates = [payload]
    if not isinstance(raw_candidates, list) or not raw_candidates:
        raise SelectionParseError("VLM selection JSON missing non-empty 'candidates' list")

    by_id = {fam.family_id: fam for fam in manifest.families}
    warnings: list[str] = []
    seen: set[str] = set()
    parsed: list[FamilyProposal] = []

    for idx, item in enumerate(raw_candidates):
        if isinstance(item, str):
            item = {"family_id": item}
        if not isinstance(item, dict):
            warnings.append(f"candidate[{idx}] is not an object; skipped")
            continue

        fid = item.get("family_id")
        if not isinstance(fid, str) or fid.strip() not in by_id:
            warnings.append(f"unknown family_id {fid!r}; skipped")
            continue
        fid = fid.strip()
        if fid in seen:
            warnings.append(f"duplicate family_id {fid!r}; skipped")
            continue
        seen.add(fid)

        fam = by_id[fid]
        conf_val = _parse_finite_float(item.get("confidence"))
        conf = min(1.0, max(0.0, conf_val)) if conf_val is not None else None
        rationale = str(item.get("rationale") or "").strip()

        az_hint = 0.0
        el_hint = 0.0
        cam_hint = item.get("camera_hint")
        if isinstance(cam_hint, dict):
            az_f = _parse_finite_float(cam_hint.get("azimuth_deg"))
            el_f = _parse_finite_float(cam_hint.get("elevation_deg"))
            if az_f is not None:
                az_hint = az_f % 360.0
                if az_hint == 360.0:
                    az_hint = 0.0
            if el_f is not None:
                el_hint = min(89.0, max(-89.0, el_f))

        warm_start: dict[str, float] = {}
        raw_ws = item.get("warm_start")
        if isinstance(raw_ws, dict):
            for pname, pval in raw_ws.items():
                if pname not in fam.tunable_params:
                    warnings.append(f"{fid}: ignored unknown warm_start param {pname!r}")
                    continue
                pf = _parse_finite_float(pval)
                if pf is None:
                    warnings.append(f"{fid}: ignored non-numeric warm_start {pname!r}={pval!r}")
                    continue
                spec = fam.tunable_params[pname]
                clamped = min(spec.max, max(spec.min, pf))
                if clamped != pf:
                    warnings.append(
                        f"{fid}: clamped warm_start {pname}={pf:g} "
                        f"into [{spec.min:g}, {spec.max:g}]"
                    )
                warm_start[pname] = 0.0 if clamped == 0.0 else clamped

        parsed.append(
            FamilyProposal(
                family_id=fid,
                confidence=conf,
                rationale=rationale,
                azimuth_hint_deg=az_hint,
                elevation_hint_deg=el_hint,
                warm_start=warm_start,
            )
        )
        if len(parsed) >= top_k:
            break

    if not parsed:
        raise SelectionParseError(
            "VLM selection response contained 0 valid catalog family_ids"
            + (f" ({'; '.join(warnings)})" if warnings else "")
        )

    out_of_catalog = _parse_bool_flag(payload.get("out_of_catalog", False))
    return tuple(parsed), out_of_catalog, tuple(warnings)


_SELECTOR_SYSTEM_PROMPT = """\
You are a botanical morphology analyst matching a target plant image or silhouette to a \
catalog of parametric 3D L-system families (RubberPlant).

Return ONLY a valid JSON object matching this exact schema (no markdown prose outside JSON):
{
  "candidates": [
    {
      "family_id": "<exact family_id from the catalog>",
      "confidence": 0.85,
      "rationale": "<concise 1-sentence visual match justification>",
      "camera_hint": { "azimuth_deg": 0.0, "elevation_deg": 0.0 },
      "warm_start": { "<param_name>": 1.0 }
    }
  ],
  "out_of_catalog": false
}

Rules:
- Rank matching families best to worst, using exact `family_id` strings from the catalog.
- Use `elevation_deg = 0.0` for standard upright side/front views unless clearly viewed from above.
- Only include `warm_start` values inside the listed `[min..max]` range for that family.
- Set `out_of_catalog` to `true` only if no catalog family shares the target's branching structure.\
"""


def _load_png_bytes(item: bytes | Path) -> bytes:
    if isinstance(item, (bytes, bytearray)):
        return bytes(item)
    return Path(item).read_bytes()


def select_families(
    client: ModelClient,
    target_image_png: bytes,
    manifest: CorpusManifest,
    *,
    top_k: int = 3,
    thumbnail_sheets: Sequence[bytes | Path] = (),
    aspect_ratios: Mapping[str, float] | None = None,
    temperature: float = 0.1,
    max_tokens: int = 4096,
    seed: int | None = None,
    thinking_level: str | None = None,
) -> VlmSelectionResult:
    """Run Stage 1 VLM catalog selection returning top-`K` ranked families + warm-starts."""
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError(f"top_k must be >= 1, got {top_k!r}")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
        raise ValueError(f"max_tokens must be >= 1, got {max_tokens!r}")
    catalog_text = build_catalog_summary(manifest, aspect_ratios=aspect_ratios)
    user_text = (
        f"Inspect the target plant image and select the top {top_k} closest matching "
        f"family_id(s) from the catalog below. Return strictly valid JSON.\n\n"
        f"{catalog_text}"
    )

    parts: list[TextPart | ImagePart] = [TextPart(user_text)]
    if client.profile.supports_vision:
        parts.append(ImagePart(target_image_png, "image/png"))
        for sheet in thumbnail_sheets:
            parts.append(ImagePart(_load_png_bytes(sheet), "image/png"))

    messages = [
        Message.text("system", _SELECTOR_SYSTEM_PROMPT),
        Message(role="user", parts=parts),
    ]
    completion = client.complete(
        messages,
        temperature=temperature,
        max_tokens=max_tokens,
        seed=seed,
        thinking_level=thinking_level,
    )
    if not completion.text.strip():
        raise SelectionParseError(
            "empty VLM selection response "
            f"(finish_reason={completion.finish_reason}, "
            f"output_tokens={completion.usage.output_tokens}; "
            "if using a thinking model, increase max_tokens or lower thinking_level)"
        )
    candidates, out_of_catalog, warnings = parse_selection_response(
        completion.text,
        manifest,
        top_k=top_k,
    )
    pricing = client.profile.pricing
    est_usd = pricing.estimate_usd(completion.usage) if pricing is not None else None
    return VlmSelectionResult(
        candidates=candidates,
        out_of_catalog=out_of_catalog,
        raw_text=completion.text,
        model=client.profile.model,
        provider=client.profile.provider,
        usage=completion.usage,
        latency_ms=completion.latency_ms,
        estimated_usd=est_usd,
        warnings=warnings,
    )


def derive_adapted_param_specs(
    adapted_source: str,
    starter_family: FamilyEntry,
    *,
    max_params: int = MAX_TUNABLE_PARAMS,
) -> dict[str, TunableParamSpec]:
    """Extract 5–10 bounded continuous `let` specs from an adapted `.rp` for CMA-ES."""
    try:
        lets = parse_top_level_lets(adapted_source)
    except RpSyntaxScanError as exc:
        raise AdaptModeError(f"failed to scan adapted .rp prelude: {exc}") from exc
    numeric_lets = [
        decl
        for decl in lets.values()
        if decl.is_numeric_literal and decl.value is not None and math.isfinite(decl.value)
    ]
    if not numeric_lets:
        raise AdaptModeError("adapted .rp exposes 0 top-level numeric literal `let` parameters")

    # Prioritize parameters inherited from the starter family, then newly added numeric `let`s.
    starter_names = list(starter_family.tunable_params.keys())
    ordered = [d for d in numeric_lets if d.name in starter_family.tunable_params]
    ordered.sort(key=lambda d: starter_names.index(d.name))
    extras = [d for d in numeric_lets if d.name not in starter_family.tunable_params]
    selected = (ordered + extras)[:max_params]

    specs: dict[str, TunableParamSpec] = {}
    for decl in selected:
        assert decl.value is not None
        val = float(decl.value)
        if decl.name in starter_family.tunable_params:
            base = starter_family.tunable_params[decl.name]
            lo = min(base.min, val)
            hi = max(base.max, val)
            scale = base.scale
            if scale == "log" and lo <= 0.0:
                scale = "linear"
            if lo >= hi:
                delta = max(0.1, abs(lo) * 0.5)
                hi = lo + delta if math.isfinite(lo + delta) else lo
                if lo >= hi:
                    lo = hi - delta if math.isfinite(hi - delta) else hi - 1.0
            specs[decl.name] = TunableParamSpec(
                min=lo,
                max=hi,
                default=val,
                scale=scale,
                description=base.description,
            )
        else:
            if val > 0.0:
                lo = val * 0.5
                hi = val * 1.8 if math.isfinite(val * 1.8) else val
                if lo >= hi:
                    lo = min(val * 0.5, val - 1e-6)
                    hi = max(val, lo + 1e-6)
            elif val < 0.0:
                lo = val * 1.8 if math.isfinite(val * 1.8) else val
                hi = val * 0.5
                if lo >= hi:
                    hi = max(val * 0.5, val + 1e-6)
                    lo = min(val, hi - 1e-6)
            else:
                lo = -0.5
                hi = 0.5
            specs[decl.name] = TunableParamSpec(
                min=lo,
                max=hi,
                default=val,
                scale="linear",
                description=f"Adapted parameter `{decl.name}`",
            )
    return specs


def adapt_family_for_cmaes(
    *,
    client: ModelClient,
    starter_family: FamilyEntry,
    starter_source: str,
    target_image_png: bytes,
    verifier: VerificationBackend,
    instruction_hint: str | None = None,
    agent_config: AgentConfig | None = None,
    base_dir: Path | None = None,
    artifacts_dir: Path | None = None,
    trace_jsonl: Path | None = None,
    repo_root: Path | None = None,
) -> AdaptedFamilyResult:
    """Secondary Stage 2 mode: adapt closest archetype via 4A agent loop before CMA-ES."""
    hint = f" Additional target notes: {instruction_hint.strip()}" if instruction_hint else ""
    instruction = (
        f"Adapt this `{starter_family.family_id}` L-system structurally so its overall 3D "
        f"branching architecture and silhouette match the attached target plant image.{hint} "
        f"Keep the grammar 100% pure self-contained `.rp` (no `include` directives, no `@range` "
        f"tags) and expose 5 to 10 continuous top-level numeric literal `let` parameters in the "
        f"prelude controlling key proportions, angles, droop, and organ sizes so downstream "
        f"CMA-ES silhouette optimization can fine-tune them cleanly."
    )
    runner = AgentRunner(
        client,
        verifier,
        config=agent_config,
        repo_root=repo_root,
    )
    agent_res = runner.run_edit(
        starter_source,
        instruction,
        task_id=f"adapt_{starter_family.family_id}",
        base_dir=base_dir,
        artifacts_dir=artifacts_dir,
        trace_jsonl=trace_jsonl,
        reference_images=(ImagePart(target_image_png, "image/png"),),
    )
    # Never accept an unverified broken `.rp`: require final_ok or a verified best_valid_rp.
    adapted_rp = agent_res.final_rp if agent_res.final_ok else agent_res.best_valid_rp
    if adapted_rp is None:
        raise AdaptModeError(
            f"Stage 2 adapt loop failed for {starter_family.family_id} "
            f"(status={agent_res.final_status})"
        )
    tunable_params = derive_adapted_param_specs(adapted_rp, starter_family)
    return AdaptedFamilyResult(
        family_id=f"{starter_family.family_id}_adapted",
        starter_family_id=starter_family.family_id,
        source=adapted_rp,
        tunable_params=tunable_params,
        agent_result=agent_res,
    )


__all__ = [
    "AdaptModeError",
    "AdaptedFamilyResult",
    "FamilyProposal",
    "SelectionParseError",
    "VlmSelectionResult",
    "adapt_family_for_cmaes",
    "build_catalog_summary",
    "derive_adapted_param_specs",
    "parse_selection_response",
    "select_families",
]
