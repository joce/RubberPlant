"""Zero-leakage, split-lock, and starter-integrity validation for `benchmarks/v1/`."""

from __future__ import annotations

import difflib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..agent.prompts import EXEMPLAR_SPECS
from ..agent.verify import BatchVerificationBackend
from ..bridge import DEFAULT_BUDGET, CliWorker, ViewerWorker, find_repo_root
from ..corpus.let_params import parse_includes
from ..corpus.schema import load_manifest, load_split_lock, split_lock_filename
from ..corpus.similarity import normalize_rules_tokens
from .assertions import evaluate_assertions, prewarm_starter_silhouettes
from .schema import BenchmarkSuite, compute_text_sha256, load_benchmark_suite

_SIMILARITY_WARN_THRESHOLD = 0.72


@dataclass(frozen=True, slots=True)
class BenchmarkValidationReport:
    """Result of validating `benchmarks/v1/smoke.json` and `benchmarks/v1/tasks.json`."""

    ok: bool
    smoke_count: int
    full_count: int
    errors: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "smoke_count": self.smoke_count,
            "full_count": self.full_count,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


def _trigram_set(tokens: tuple[str, ...]) -> set[tuple[str, str, str]]:
    if len(tokens) < 3:
        return {("", "", tok) for tok in tokens}
    return {(tokens[i], tokens[i + 1], tokens[i + 2]) for i in range(len(tokens) - 2)}


def _jaccard(a: set[tuple[str, str, str]], b: set[tuple[str, str, str]]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _check_fixture_similarity(
    fixture_paths: list[Path],
    *,
    train_sources: list[tuple[str, str]],
    exemplar_sources: list[tuple[str, str]],
    errors: list[str],
) -> None:
    refs: list[tuple[str, tuple[str, ...], set[tuple[str, str, str]]]] = []
    for label, src in [*train_sources, *exemplar_sources]:
        toks = normalize_rules_tokens(src)
        refs.append((label, toks, _trigram_set(toks)))

    for fp in fixture_paths:
        src = fp.read_text(encoding="utf-8")
        toks = normalize_rules_tokens(src)
        grams = _trigram_set(toks)
        for label, rtoks, rgrams in refs:
            jac = _jaccard(grams, rgrams)
            sm = difflib.SequenceMatcher(None, toks, rtoks, autojunk=False)
            if jac < _SIMILARITY_WARN_THRESHOLD and sm.quick_ratio() < _SIMILARITY_WARN_THRESHOLD:
                continue
            seq = sm.ratio()
            if max(jac, seq) >= _SIMILARITY_WARN_THRESHOLD:
                errors.append(
                    f"fixture {fp.name!r} is too structurally similar to {label} "
                    f"(jaccard={jac:.3f}, seq={seq:.3f} >= {_SIMILARITY_WARN_THRESHOLD})"
                )


def validate_benchmark_suites(
    repo_root: Path | None = None,
    *,
    smoke_path: Path | None = None,
    tasks_path: Path | None = None,
    check_renders: bool = True,
    check_unchanged_starters_fail: bool = True,
    cli_binary: str | Path | None = None,
    viewer_binary: str | Path | None = None,
) -> BenchmarkValidationReport:
    """Validate zero-leakage, schema counts, clean starter compilation, and starter non-pass."""
    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
    eff_smoke = (
        (root / "benchmarks" / "v1" / "smoke.json") if smoke_path is None else Path(smoke_path)
    )
    eff_tasks = (
        (root / "benchmarks" / "v1" / "tasks.json") if tasks_path is None else Path(tasks_path)
    )
    manifest_path = root / "corpus" / "manifest.json"
    errors: list[str] = []
    warnings: list[str] = []

    if not eff_smoke.is_file():
        errors.append(f"missing smoke suite: {eff_smoke}")
        return BenchmarkValidationReport(
            ok=False, smoke_count=0, full_count=0, errors=tuple(errors)
        )
    if not eff_tasks.is_file():
        errors.append(f"missing full suite: {eff_tasks}")
        return BenchmarkValidationReport(
            ok=False, smoke_count=0, full_count=0, errors=tuple(errors)
        )
    if not manifest_path.is_file():
        errors.append(f"missing corpus manifest: {manifest_path}")
        return BenchmarkValidationReport(
            ok=False, smoke_count=0, full_count=0, errors=tuple(errors)
        )

    manifest = load_manifest(manifest_path)
    lock_path = manifest_path.parent / split_lock_filename(manifest.split_version)
    if not lock_path.is_file():
        errors.append(f"missing corpus split lockfile: {lock_path}")
    else:
        lock = load_split_lock(lock_path)
        errors.extend(manifest.check_split_lock(lock))

    smoke: BenchmarkSuite = load_benchmark_suite(eff_smoke)
    full: BenchmarkSuite = load_benchmark_suite(eff_tasks)

    if smoke.suite != "smoke":
        errors.append(f"smoke.json must declare suite='smoke', got {smoke.suite!r}")
    if full.suite != "full":
        errors.append(f"tasks.json must declare suite='full', got {full.suite!r}")

    smoke_counts = Counter(t.category for t in smoke.tasks)
    if len(smoke.tasks) != 9 or any(
        smoke_counts[c] != 3 for c in ("param_edit", "struct_edit", "generation")
    ):
        errors.append(f"smoke.json must have 3/3/3 tasks (9 total), got {dict(smoke_counts)}")

    full_counts = Counter(t.category for t in full.tasks)
    if len(full.tasks) != 45 or any(
        full_counts[c] != 15 for c in ("param_edit", "struct_edit", "generation")
    ):
        errors.append(f"tasks.json must have 15/15/15 tasks (45 total), got {dict(full_counts)}")

    # Globally unique task IDs across smoke and full
    smoke_ids = {t.id for t in smoke.tasks}
    full_ids = {t.id for t in full.tasks}
    overlap_ids = sorted(smoke_ids & full_ids)
    if overlap_ids:
        errors.append(f"task IDs overlap between smoke.json and tasks.json: {overlap_ids}")

    # Build corpus split maps and forbidden source hashes
    fam_by_path: dict[Path, tuple[str, str]] = {}
    train_sources: list[tuple[str, str]] = []
    train_hashes: dict[str, str] = {}
    val_hashes: dict[str, str] = {}
    test_hashes: dict[str, str] = {}

    for fam in manifest.families:
        fp = (root / "corpus" / fam.path).resolve()
        fam_by_path[fp] = (fam.family_id, fam.split)
        if fp.is_file():
            src = fp.read_text(encoding="utf-8")
            h = compute_text_sha256(src)
            if fam.split == "train":
                train_sources.append((f"train:{fam.family_id}", src))
                train_hashes[h] = fam.family_id
            elif fam.split == "val":
                val_hashes[h] = fam.family_id
            elif fam.split == "test":
                test_hashes[h] = fam.family_id

    exemplar_sources: list[tuple[str, str]] = []
    example_hashes: dict[str, str] = {}
    examples_dir = (root / "examples").resolve()
    for ex_file in sorted(examples_dir.glob("*.rp")):
        src = ex_file.read_text(encoding="utf-8")
        example_hashes[compute_text_sha256(src)] = ex_file.name
    for fname, _ in EXEMPLAR_SPECS:
        p = examples_dir / fname
        if p.is_file():
            exemplar_sources.append((f"example:{fname}", p.read_text(encoding="utf-8")))

    fixtures_dir = (root / "benchmarks" / "v1" / "fixtures").resolve()
    dev_fixtures_dir = (root / "benchmarks" / "v1" / "dev_fixtures").resolve()

    smoke_starter_paths: set[Path] = set()
    full_starter_paths: set[Path] = set()
    smoke_starter_hashes: set[str] = set()
    full_starter_hashes: set[str] = set()
    fixture_paths_to_check: list[Path] = []

    def _check_suite_tasks(
        suite_name: str,
        suite_obj: BenchmarkSuite,
        allowed_corpus_split: str,
        allowed_fixture_dir: Path,
        own_paths: set[Path],
        own_hashes: set[str],
    ) -> list[tuple[BenchmarkSuite, Any, Path, Path, str]]:
        edit_items: list[tuple[BenchmarkSuite, Any, Path, Path, str]] = []
        for task in suite_obj.tasks:
            if task.category == "generation":
                continue
            assert task.starter_path is not None
            sp = (root / task.starter_path).resolve()
            bd = (root / task.base_dir).resolve()
            if not sp.is_relative_to(root):
                errors.append(f"[{suite_name}] {task.id}: starter_path escaped repo: {sp}")
                continue
            if not sp.is_file():
                errors.append(f"[{suite_name}] {task.id}: missing starter_path {task.starter_path}")
                continue
            if not bd.is_dir():
                errors.append(f"[{suite_name}] {task.id}: missing base_dir {task.base_dir}")
                continue

            raw_bytes = sp.read_bytes()
            if b"\r\n" in raw_bytes or raw_bytes.startswith(b"\xef\xbb\xbf"):
                errors.append(
                    f"[{suite_name}] {task.id}: starter {task.starter_path} "
                    "must be LF UTF-8 without BOM"
                )
            src = raw_bytes.decode("utf-8")
            if parse_includes(src):
                errors.append(
                    f"[{suite_name}] {task.id}: starter {task.starter_path} must have 0 `include`s"
                )

            h = compute_text_sha256(src)
            own_paths.add(sp)
            own_hashes.add(h)

            if h in train_hashes:
                errors.append(
                    f"[{suite_name}] {task.id}: starter matches train family {train_hashes[h]!r}"
                )
            if h in example_hashes:
                errors.append(
                    f"[{suite_name}] {task.id}: starter matches example {example_hashes[h]!r}"
                )
            if suite_name == "full" and h in val_hashes:
                errors.append(
                    f"[{suite_name}] {task.id}: full starter matches val family {val_hashes[h]!r}"
                )
            if suite_name == "smoke" and h in test_hashes:
                errors.append(
                    f"[{suite_name}] {task.id}: smoke starter matches "
                    f"test family {test_hashes[h]!r}"
                )

            if sp in fam_by_path:
                fid, split = fam_by_path[sp]
                if split != allowed_corpus_split:
                    errors.append(
                        f"[{suite_name}] {task.id}: corpus starter {fid!r} has split={split!r}, "
                        f"expected {allowed_corpus_split!r}"
                    )
            elif sp.is_relative_to(allowed_fixture_dir):
                fixture_paths_to_check.append(sp)
            else:
                errors.append(
                    f"[{suite_name}] {task.id}: starter {task.starter_path} is neither a "
                    f"{allowed_corpus_split}-split corpus archetype nor in {allowed_fixture_dir}"
                )

            has_target = any(a.role == "target" for a in task.assertions)
            has_pres = any(a.role == "preservation" for a in task.assertions)
            if not has_target:
                errors.append(f"[{suite_name}] {task.id}: edit task missing target assertion")
            if not has_pres:
                errors.append(f"[{suite_name}] {task.id}: edit task missing preservation assertion")

            edit_items.append((suite_obj, task, sp, bd, src))
        return edit_items

    smoke_edits = _check_suite_tasks(
        "smoke", smoke, "val", dev_fixtures_dir, smoke_starter_paths, smoke_starter_hashes
    )
    full_edits = _check_suite_tasks(
        "full", full, "test", fixtures_dir, full_starter_paths, full_starter_hashes
    )

    overlap_paths = sorted(str(p) for p in (smoke_starter_paths & full_starter_paths))
    if overlap_paths:
        errors.append(f"starter path overlap between smoke and full: {overlap_paths}")
    overlap_hashes = smoke_starter_hashes & full_starter_hashes
    if overlap_hashes:
        errors.append("starter content hash overlap between smoke.json and tasks.json")

    dedup_fixtures = sorted(set(fixture_paths_to_check))
    if dedup_fixtures:
        _check_fixture_similarity(
            dedup_fixtures,
            train_sources=train_sources,
            exemplar_sources=exemplar_sources,
            errors=errors,
        )

    all_edits = smoke_edits + full_edits
    if all_edits and (check_renders or check_unchanged_starters_fail):
        with CliWorker(cli_binary, repo_root=root) as cli:
            if check_renders:
                with ViewerWorker(viewer_binary, repo_root=root) as viewer:
                    backend = BatchVerificationBackend(cli, viewer)
                    for suite_obj, task, _sp, bd, src in all_edits:
                        verif = backend.verify(
                            src,
                            base_dir=bd,
                            seed=task.seed,
                            budget=DEFAULT_BUDGET,
                            contact_sheet_size=512,
                        )
                        if not verif.ok or verif.stats is None:
                            errors.append(
                                f"[{suite_obj.suite}] {task.id}: starter failed verification "
                                f"({verif.status}): {'; '.join(verif.diagnostics)}"
                            )
                            continue
                        if verif.stats.get("geometry", {}).get("surface_count", 0) != 0:
                            errors.append(
                                f"[{suite_obj.suite}] {task.id}: starter has non-zero surface_count"
                            )
                        if check_unchanged_starters_fail:
                            cache = prewarm_starter_silhouettes(
                                task,
                                starter_source=src,
                                starter_stats=verif.stats,
                                base_dir=bd,
                                viewer=viewer,
                                budget=DEFAULT_BUDGET,
                            )
                            outcomes = evaluate_assertions(
                                task,
                                candidate_source=src,
                                candidate_stats=verif.stats,
                                base_dir=bd,
                                cli=cli,
                                viewer=viewer,
                                budget=DEFAULT_BUDGET,
                                starter_source=src,
                                starter_stats=verif.stats,
                                starter_cache=cache,
                            )
                            if all(o.passed for o in outcomes):
                                errors.append(
                                    f"[{suite_obj.suite}] {task.id}: unchanged starter "
                                    "unexpectedly passed all assertions!"
                                )
            else:
                for suite_obj, task, _sp, bd, src in all_edits:
                    chk = cli.check(source=src, base_dir=bd)
                    if not chk.ok or "warning RP03" in chk.stderr:
                        errors.append(
                            f"[{suite_obj.suite}] {task.id}: starter check failed/warned: "
                            f"{chk.stderr}"
                        )
                        continue
                    st_resp = cli.stats(
                        source=src,
                        base_dir=bd,
                        args=["--seed", str(task.seed)],
                        budget=DEFAULT_BUDGET,
                    )
                    if not st_resp.ok or "warning RP03" in st_resp.stderr:
                        errors.append(
                            f"[{suite_obj.suite}] {task.id}: starter stats failed/warned: "
                            f"{st_resp.stderr}"
                        )
                        continue
                    st_json = st_resp.json_stdout()
                    if check_unchanged_starters_fail:
                        # Skip silhouette assertions when viewer is disabled
                        outcomes = [
                            o
                            for o in evaluate_assertions(
                                task,
                                candidate_source=src,
                                candidate_stats=st_json,
                                base_dir=bd,
                                cli=cli,
                                viewer=None,
                                budget=DEFAULT_BUDGET,
                                starter_source=src,
                                starter_stats=st_json,
                            )
                            if o.kind != "silhouette_width_ratio_vs_starter"
                        ]
                        if outcomes and all(o.passed for o in outcomes):
                            warnings.append(
                                f"[{suite_obj.suite}] {task.id}: non-viewer assertions passed on "
                                "unchanged starter (verify viewer assertion fails)"
                            )

    return BenchmarkValidationReport(
        ok=len(errors) == 0,
        smoke_count=len(smoke.tasks),
        full_count=len(full.tasks),
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


__all__ = [
    "BenchmarkValidationReport",
    "validate_benchmark_suites",
]
