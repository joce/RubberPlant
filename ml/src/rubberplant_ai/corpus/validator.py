"""Automated `corpus-validate` gate over `CliWorkerPool` (`batch --json`, BP.4 §6.3)."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..agent.stats_summary import find_dead_rules
from ..bridge import BridgeError, CliWorker, CliWorkerPool, ExecutionBudget, find_repo_root
from .let_params import (
    IncludeDecl,
    LetDeclaration,
    RpSyntaxScanError,
    has_forbidden_range_tag,
    has_weight_keyword,
    rewrite_let_values,
    scan_prelude,
)
from .probes import generate_box_probes
from .schema import (
    CorpusManifest,
    FamilyEntry,
    load_manifest,
    load_split_lock,
    split_lock_filename,
)

CORPUS_BUDGET = ExecutionBudget(max_modules=200_000, max_primitives=100_000)
MIN_DEFAULT_PRIMITIVES = 50
MAX_DEFAULT_PRIMITIVES = 80_000

_WARNING_CODE_RE = re.compile(r"\bwarning\s+(RP03\d\d)\b")


@dataclass(frozen=True, slots=True)
class FamilyValidationResult:
    """Validation outcome for one plant family across metadata, defaults, and box probes."""

    family_id: str
    category: str
    split: str
    path: str
    ok: bool
    errors: tuple[str, ...] = ()
    primitive_count: int | None = None
    height: float | None = None
    crown_width: float | None = None
    aspect_ratio: float | None = None
    probes_run: int = 0
    probes_passed: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "family_id": self.family_id,
            "category": self.category,
            "split": self.split,
            "path": self.path,
            "ok": self.ok,
            "errors": list(self.errors),
            "primitive_count": self.primitive_count,
            "height": self.height,
            "crown_width": self.crown_width,
            "aspect_ratio": self.aspect_ratio,
            "probes_run": self.probes_run,
            "probes_passed": self.probes_passed,
        }


@dataclass(frozen=True, slots=True)
class CorpusValidationReport:
    """Aggregate validation report for a corpus manifest or category fragment."""

    manifest_path: str
    corpus_dir: str
    fragment: bool
    ok: bool
    global_errors: tuple[str, ...] = ()
    families: tuple[FamilyValidationResult, ...] = field(default_factory=tuple)
    elapsed_s: float = 0.0

    @property
    def passed_count(self) -> int:
        return sum(1 for fam in self.families if fam.ok)

    @property
    def failed_count(self) -> int:
        return sum(1 for fam in self.families if not fam.ok)

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_path": self.manifest_path,
            "corpus_dir": self.corpus_dir,
            "fragment": self.fragment,
            "ok": self.ok,
            "total": len(self.families),
            "passed": self.passed_count,
            "failed": self.failed_count,
            "elapsed_s": round(self.elapsed_s, 3),
            "global_errors": list(self.global_errors),
            "families": [fam.to_dict() for fam in self.families],
        }


def _extract_warning_lines(stderr: str) -> list[str]:
    return [
        ln.strip()
        for ln in stderr.replace("\r\n", "\n").split("\n")
        if ln.strip() and _WARNING_CODE_RE.search(ln)
    ]


def _compact_stderr(stderr: str) -> str:
    lines = [ln.strip() for ln in stderr.replace("\r\n", "\n").split("\n") if ln.strip()]
    return " | ".join(lines[:4]) if lines else "command failed"


def _extract_geometry_metrics(
    stats: dict[str, Any], *, require_default_bounds: bool
) -> tuple[int | None, float | None, float | None, float | None, str | None]:
    geom = stats.get("geometry")
    if not isinstance(geom, dict):
        return None, None, None, None, "stats output missing 'geometry' object"

    counts: list[int] = []
    for key in ("segment_count", "polygon_count", "gc_count", "surface_count"):
        val = geom.get(key)
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            return None, None, None, None, f"stats missing valid integer {key!r}"
        counts.append(val)
    prim_total = sum(counts)

    if require_default_bounds:
        if not (MIN_DEFAULT_PRIMITIVES <= prim_total <= MAX_DEFAULT_PRIMITIVES):
            return (
                prim_total,
                None,
                None,
                None,
                f"default primitive count {prim_total} outside "
                f"[{MIN_DEFAULT_PRIMITIVES}, {MAX_DEFAULT_PRIMITIVES}]",
            )
    elif prim_total < 1:
        return prim_total, None, None, None, "probe produced 0 geometry primitives"

    bbox = geom.get("bbox")
    if not isinstance(bbox, dict):
        return prim_total, None, None, None, "geometry bbox is null/missing"

    height_raw = geom.get("height")
    width_raw = geom.get("crown_width")
    aspect_raw = geom.get("aspect_ratio")
    if (
        isinstance(height_raw, bool)
        or not isinstance(height_raw, (int, float))
        or not math.isfinite(float(height_raw))
    ):
        return prim_total, None, None, None, "geometry height is missing or non-finite"
    if (
        isinstance(width_raw, bool)
        or not isinstance(width_raw, (int, float))
        or not math.isfinite(float(width_raw))
    ):
        return prim_total, None, None, None, "geometry crown_width is missing or non-finite"

    height = float(height_raw)
    crown_width = float(width_raw)
    if height <= 0.0 and crown_width <= 0.0:
        return (
            prim_total,
            height,
            crown_width,
            None,
            "geometry has zero extent (height & width <= 0)",
        )

    aspect: float | None = None
    if (
        not isinstance(aspect_raw, bool)
        and isinstance(aspect_raw, (int, float))
        and math.isfinite(float(aspect_raw))
    ):
        aspect = float(aspect_raw)

    return prim_total, height, crown_width, aspect, None


def _check_filesystem_1to1(manifest: CorpusManifest, corpus_dir: Path) -> list[str]:
    errors: list[str] = []
    archetypes_dir = corpus_dir / "archetypes"
    if not archetypes_dir.is_dir():
        return [f"missing archetypes directory: {archetypes_dir}"]

    expected_paths = {fam.path for fam in manifest.families}
    actual_paths: set[str] = set()
    for file_path in sorted(archetypes_dir.rglob("*")):
        if not file_path.is_file():
            continue
        rel_posix = file_path.relative_to(corpus_dir).as_posix()
        if file_path.parent != archetypes_dir or file_path.suffix != ".rp":
            errors.append(f"unexpected non-flat or non-.rp file under archetypes/: {rel_posix}")
            continue
        actual_paths.add(rel_posix)

    for missing in sorted(expected_paths - actual_paths):
        errors.append(f"manifest entry missing archetype file: {missing}")
    for extra in sorted(actual_paths - expected_paths):
        errors.append(f"orphan archetype file not listed in manifest: {extra}")

    return errors


def _reject_includes(includes: Sequence[IncludeDecl]) -> list[str]:
    return [
        f"line {inc.line}: include `{inc.name}` ({inc.path!r}) is forbidden in corpus "
        "archetypes; corpus `.rp` files must be 100% self-contained without external `.s` surfaces"
        for inc in includes
    ]


def _validate_single_family(
    worker: CliWorker,
    family: FamilyEntry,
    *,
    corpus_dir: Path,
    latin_samples: int,
) -> FamilyValidationResult:
    errors: list[str] = []
    rp_path = (corpus_dir / family.path).resolve()
    if not rp_path.is_file():
        return FamilyValidationResult(
            family_id=family.family_id,
            category=family.category,
            split=family.split,
            path=family.path,
            ok=False,
            errors=(f"missing .rp file: {rp_path}",),
        )

    raw_bytes = rp_path.read_bytes()
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        errors.append("file contains UTF-8 BOM; must be plain UTF-8")
    try:
        source = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        return FamilyValidationResult(
            family_id=family.family_id,
            category=family.category,
            split=family.split,
            path=family.path,
            ok=False,
            errors=(f"invalid UTF-8 encoding: {exc}",),
        )

    if "\r" in source:
        errors.append("file contains CR/CRLF line endings; LF (`\\n`) is required")
    if has_forbidden_range_tag(source):
        errors.append("forbidden `@range` annotation found; archetypes must be pure `.rp`")

    prelude_ok = False
    lets: dict[str, LetDeclaration] = {}
    try:
        lets, includes = scan_prelude(source)
        prelude_ok = True
        errors.extend(_reject_includes(includes))
    except RpSyntaxScanError as exc:
        errors.append(f"prelude scan error: {exc}")

    if prelude_ok:
        for param_name, spec in family.tunable_params.items():
            decl = lets.get(param_name)
            if decl is None:
                errors.append(
                    f"tunable_params key `{param_name}` missing as top-level `let` in `.rp`"
                )
                continue
            if not decl.is_numeric_literal or decl.value is None:
                errors.append(
                    f"tunable_params key `{param_name}` (line {decl.line}) must be a single "
                    "numeric literal `let`, not an expression"
                )
                continue
            tol = 1e-9 * max(1.0, abs(spec.default))
            if abs(decl.value - spec.default) > tol:
                errors.append(
                    f"`let {param_name}` value {decl.value} does not match manifest default "
                    f"{spec.default}"
                )

    try:
        has_weight = has_weight_keyword(source)
        if has_weight != family.stochastic:
            errors.append(
                f"`stochastic` metadata is {family.stochastic}, but `weight` keyword present="
                f"{has_weight}"
            )
    except RpSyntaxScanError as exc:
        errors.append(f"comment scan error: {exc}")

    # Short-circuit engine checks only if source could not be decoded or scanned for lets.
    prim_count: int | None = None
    height: float | None = None
    crown_width: float | None = None
    aspect_ratio: float | None = None
    probes_run = 0
    probes_passed = 0

    try:
        check_resp = worker.check(source=source, base_dir=rp_path.parent)
        check_warns = _extract_warning_lines(check_resp.stderr)
        if not check_resp.ok:
            errors.append(f"check failed: {_compact_stderr(check_resp.stderr)}")
        elif check_warns:
            errors.append(f"check emitted warning(s): {' | '.join(check_warns)}")

        stats_resp = worker.stats(
            source=source,
            base_dir=rp_path.parent,
            args=["--seed", str(family.default_seed)],
            budget=CORPUS_BUDGET,
        )
        stats_warns = _extract_warning_lines(stats_resp.stderr)
        if not stats_resp.ok:
            errors.append(f"default stats failed: {_compact_stderr(stats_resp.stderr)}")
        elif stats_warns:
            errors.append(f"default stats emitted warning(s): {' | '.join(stats_warns)}")
        else:
            stats_json = stats_resp.json_stdout()
            deriv = stats_json.get("derivation")
            firings = deriv.get("rule_firings") if isinstance(deriv, dict) else None
            if not isinstance(firings, list) or not firings:
                errors.append("stats missing production `rule_firings` (no production rules)")
            else:
                dead = find_dead_rules(stats_json)
                if dead:
                    dead_desc = ", ".join(
                        f"L{d.get('line', '?')} {d.get('predecessor', '?')}/{d.get('arity', '?')}"
                        for d in dead[:5]
                    )
                    errors.append(f"{len(dead)} dead production rule(s): {dead_desc}")

            prim_count, height, crown_width, aspect_ratio, geom_err = _extract_geometry_metrics(
                stats_json, require_default_bounds=True
            )
            if geom_err is not None:
                errors.append(geom_err)
            else:
                geom_obj = stats_json.get("geometry")
                if isinstance(geom_obj, dict) and geom_obj.get("surface_count", 0) != 0:
                    errors.append("corpus archetypes must have surface_count == 0 (pure .rp only)")

        # Box-bound probes run only when check passed and all tunable lets are valid literals.
        can_probe = check_resp.ok and all(
            (k in lets and lets[k].is_numeric_literal) for k in family.tunable_params
        )
        if can_probe:
            probes = generate_box_probes(family, latin_samples=latin_samples)
            for probe in probes:
                probes_run += 1
                mutated = rewrite_let_values(source, probe.values)
                p_resp = worker.stats(
                    source=mutated,
                    base_dir=rp_path.parent,
                    args=["--seed", str(family.default_seed)],
                    budget=CORPUS_BUDGET,
                )
                p_warns = _extract_warning_lines(p_resp.stderr)
                if not p_resp.ok:
                    errors.append(
                        f"probe `{probe.name}` failed: {_compact_stderr(p_resp.stderr)}"
                    )
                    continue
                if p_warns:
                    errors.append(
                        f"probe `{probe.name}` emitted warning(s): {' | '.join(p_warns)}"
                    )
                    continue
                p_stats = p_resp.json_stdout()
                _, _, _, _, p_geom_err = _extract_geometry_metrics(
                    p_stats, require_default_bounds=False
                )
                if p_geom_err is not None:
                    errors.append(f"probe `{probe.name}` invalid geometry: {p_geom_err}")
                    continue
                probes_passed += 1
    except BridgeError as exc:
        errors.append(f"worker bridge error: {exc}")

    return FamilyValidationResult(
        family_id=family.family_id,
        category=family.category,
        split=family.split,
        path=family.path,
        ok=len(errors) == 0,
        errors=tuple(errors),
        primitive_count=prim_count,
        height=height,
        crown_width=crown_width,
        aspect_ratio=aspect_ratio,
        probes_run=probes_run,
        probes_passed=probes_passed,
    )


def validate_corpus(
    manifest_path: Path,
    *,
    corpus_dir: Path | None = None,
    split_lock_path: Path | None = None,
    fragment: bool = False,
    allow_partial: bool = False,
    category: str | None = None,
    family_ids: Sequence[str] | None = None,
    latin_samples: int = 5,
    max_workers: int | None = None,
    cli_binary: str | Path | None = None,
    repo_root: Path | None = None,
) -> CorpusValidationReport:
    """Validate corpus manifest, `.rp` `let` sync, default budgets/stats, and box probes."""
    t0 = time.monotonic()
    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
    manifest_resolved = Path(manifest_path).resolve()
    eff_corpus_dir = (
        Path(corpus_dir).resolve()
        if corpus_dir is not None
        else ((root / "corpus").resolve() if fragment else manifest_resolved.parent)
    )

    if latin_samples < 0:
        return CorpusValidationReport(
            manifest_path=str(manifest_resolved),
            corpus_dir=str(eff_corpus_dir),
            fragment=fragment,
            ok=False,
            global_errors=(f"latin_samples must be >= 0, got {latin_samples}",),
            elapsed_s=time.monotonic() - t0,
        )
    if max_workers is not None and max_workers < 1:
        return CorpusValidationReport(
            manifest_path=str(manifest_resolved),
            corpus_dir=str(eff_corpus_dir),
            fragment=fragment,
            ok=False,
            global_errors=(f"max_workers must be >= 1, got {max_workers}",),
            elapsed_s=time.monotonic() - t0,
        )

    if not manifest_resolved.is_file():
        return CorpusValidationReport(
            manifest_path=str(manifest_resolved),
            corpus_dir=str(eff_corpus_dir),
            fragment=fragment,
            ok=False,
            global_errors=(f"manifest file not found: {manifest_resolved}",),
            elapsed_s=time.monotonic() - t0,
        )

    try:
        manifest = load_manifest(manifest_resolved)
    except Exception as exc:
        return CorpusValidationReport(
            manifest_path=str(manifest_resolved),
            corpus_dir=str(eff_corpus_dir),
            fragment=fragment,
            ok=False,
            global_errors=(f"manifest schema error: {exc}",),
            elapsed_s=time.monotonic() - t0,
        )

    global_errors: list[str] = []
    has_filter = category is not None or bool(family_ids)

    if not fragment or split_lock_path is not None:
        lock_path = (
            Path(split_lock_path).resolve()
            if split_lock_path is not None
            else (eff_corpus_dir / split_lock_filename(manifest.split_version))
        )
        if not lock_path.is_file():
            global_errors.append(
                f"missing split lockfile for split_version={manifest.split_version}: {lock_path}"
            )
        else:
            try:
                lock = load_split_lock(lock_path)
            except (OSError, ValueError) as exc:
                global_errors.append(f"split lockfile error ({lock_path.name}): {exc}")
            else:
                global_errors.extend(manifest.check_split_lock(lock, fragment=fragment))

    if not fragment and not has_filter:
        global_errors.extend(manifest.check_stratification(fragment=False))
        global_errors.extend(_check_filesystem_1to1(manifest, eff_corpus_dir))
    elif fragment and not family_ids:
        global_errors.extend(
            manifest.check_stratification(fragment=True, allow_partial=allow_partial)
        )

    selected = list(manifest.families)
    if category is not None:
        selected = [f for f in selected if f.category == category]
    if family_ids:
        wanted = set(family_ids)
        found = {f.family_id for f in selected}
        for missing_id in sorted(wanted - found):
            global_errors.append(f"requested family_id not found in manifest: {missing_id!r}")
        selected = [f for f in selected if f.family_id in wanted]

    if not selected:
        if not global_errors:
            global_errors.append("no matching families to validate")
        return CorpusValidationReport(
            manifest_path=str(manifest_resolved),
            corpus_dir=str(eff_corpus_dir),
            fragment=fragment,
            ok=False,
            global_errors=tuple(global_errors),
            elapsed_s=time.monotonic() - t0,
        )

    with CliWorkerPool(
        max_workers=max_workers,
        binary=cli_binary,
        default_budget=CORPUS_BUDGET,
        repo_root=root,
    ) as pool:
        results = pool.map(
            lambda w, fam: _validate_single_family(
                w,
                fam,
                corpus_dir=eff_corpus_dir,
                latin_samples=latin_samples,
            ),
            selected,
        )

    ok = len(global_errors) == 0 and all(r.ok for r in results)
    return CorpusValidationReport(
        manifest_path=str(manifest_resolved),
        corpus_dir=str(eff_corpus_dir),
        fragment=fragment,
        ok=ok,
        global_errors=tuple(global_errors),
        families=tuple(results),
        elapsed_s=time.monotonic() - t0,
    )


__all__ = [
    "CORPUS_BUDGET",
    "CorpusValidationReport",
    "FamilyValidationResult",
    "MAX_DEFAULT_PRIMITIVES",
    "MIN_DEFAULT_PRIMITIVES",
    "validate_corpus",
]
