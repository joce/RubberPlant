"""Zero-leakage, split-lock, and starter-integrity validation for `benchmarks/v{1,2}/`."""

from __future__ import annotations

import difflib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ..agent.prompts import EXEMPLAR_SPECS_V2
from ..agent.verify import BatchVerificationBackend
from ..bridge import DEFAULT_BUDGET, CliWorker, ViewerWorker, find_repo_root
from ..corpus.let_params import parse_includes
from ..corpus.schema import CATEGORIES, load_manifest, load_split_lock, split_lock_filename
from ..corpus.similarity import find_banned_token_hits, normalize_rules_tokens
from ..corpus.synth_corpus import load_species_plan, load_synth_manifest
from .assertions import evaluate_assertions, prewarm_starter_silhouettes
from .schema import (
    BenchmarkSuite,
    StartersLock,
    compute_text_sha256,
    load_benchmark_suite,
    load_gen_unseen_subjects,
    load_starters_lock,
)

_SIMILARITY_WARN_THRESHOLD = 0.72
_IDIOMS_DIR = (
    Path(__file__).resolve().parent.parent / "agent" / "prompts" / "idioms"
)


@dataclass(frozen=True, slots=True)
class BenchmarkValidationReport:
    """Result of validating `smoke.json`, `tasks.json`, and (v2) `gen_unseen.json`."""

    ok: bool
    smoke_count: int
    full_count: int
    gen_unseen_count: int = 0
    errors: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "smoke_count": self.smoke_count,
            "full_count": self.full_count,
            "gen_unseen_count": self.gen_unseen_count,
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
    reference_sources: list[tuple[str, str]],
    errors: list[str],
) -> None:
    refs: list[tuple[str, tuple[str, ...], set[tuple[str, str, str]]]] = []
    for label, src in reference_sources:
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


def _load_prompt_idioms() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not _IDIOMS_DIR.is_dir():
        return out
    seen: set[str] = set()
    for origin, fname, _ in EXEMPLAR_SPECS_V2:
        if origin != "idioms":
            continue
        p = _IDIOMS_DIR / fname
        if p.is_file():
            out.append((f"idiom:{fname}", p.read_text(encoding="utf-8")))
            seen.add(fname)
    for p in sorted(_IDIOMS_DIR.glob("*.rp")):
        if p.name not in seen:
            out.append((f"idiom:{p.name}", p.read_text(encoding="utf-8")))
    return out


def validate_benchmark_suites(
    repo_root: Path | None = None,
    *,
    suite_dir: Path | None = None,
    version: Literal[1, 2] | None = None,
    smoke_path: Path | None = None,
    tasks_path: Path | None = None,
    gen_unseen_path: Path | None = None,
    gen_unseen_subjects_path: Path | None = None,
    check_renders: bool = True,
    check_unchanged_starters_fail: bool = True,
    cli_binary: str | Path | None = None,
    viewer_binary: str | Path | None = None,
) -> BenchmarkValidationReport:
    """Validate zero-leakage, starter locks (v2), clean compilation, and starter non-pass."""
    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()

    if suite_dir is not None:
        eff_dir = Path(suite_dir).resolve()
    elif version is not None:
        eff_dir = (root / "benchmarks" / f"v{version}").resolve()
    elif smoke_path is None and tasks_path is None:
        v2_dir = root / "benchmarks" / "v2"
        eff_dir = v2_dir.resolve() if (v2_dir / "tasks.json").is_file() else (
            root / "benchmarks" / "v1"
        ).resolve()
    else:
        eff_dir = (
            Path(tasks_path).resolve().parent
            if tasks_path is not None
            else Path(smoke_path).resolve().parent  # type: ignore[arg-type]
        )

    eff_smoke = (eff_dir / "smoke.json") if smoke_path is None else Path(smoke_path).resolve()
    eff_tasks = (eff_dir / "tasks.json") if tasks_path is None else Path(tasks_path).resolve()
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
        split_lock = load_split_lock(lock_path)
        errors.extend(manifest.check_split_lock(split_lock))

    smoke: BenchmarkSuite = load_benchmark_suite(eff_smoke)
    full: BenchmarkSuite = load_benchmark_suite(eff_tasks)

    if smoke.version != full.version:
        errors.append(
            f"suite version mismatch: smoke.json has version={smoke.version}, "
            f"tasks.json has version={full.version}"
        )
    eff_version = version if version is not None else full.version
    if smoke.version != eff_version:
        errors.append(f"smoke.json version={smoke.version} != expected {eff_version}")
    if full.version != eff_version:
        errors.append(f"tasks.json version={full.version} != expected {eff_version}")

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
    fam_split_by_id: dict[str, str] = {}
    train_sources: list[tuple[str, str]] = []
    val_sources: list[tuple[str, str]] = []
    test_sources: list[tuple[str, str]] = []
    train_hashes: dict[str, str] = {}
    val_hashes: dict[str, str] = {}
    test_hashes: dict[str, str] = {}

    for fam in manifest.families:
        fp = (root / "corpus" / fam.path).resolve()
        fam_by_path[fp] = (fam.family_id, fam.split)
        fam_split_by_id[fam.family_id] = fam.split
        if fp.is_file():
            src = fp.read_text(encoding="utf-8")
            h = compute_text_sha256(src)
            if fam.split == "train":
                train_sources.append((f"train:{fam.family_id}", src))
                train_hashes[h] = fam.family_id
            elif fam.split == "val":
                val_sources.append((f"val:{fam.family_id}", src))
                val_hashes[h] = fam.family_id
            elif fam.split == "test":
                test_sources.append((f"test:{fam.family_id}", src))
                test_hashes[h] = fam.family_id

    exemplar_sources: list[tuple[str, str]] = []
    example_hashes: dict[str, str] = {}
    examples_dir = (root / "examples").resolve()
    for ex_file in sorted(examples_dir.glob("*.rp")):
        src = ex_file.read_text(encoding="utf-8")
        example_hashes[compute_text_sha256(src)] = ex_file.name
        exemplar_sources.append((f"example:{ex_file.name}", src))
    idiom_files: list[Path] = []
    for label, src in _load_prompt_idioms():
        exemplar_sources.append((label, src))
        example_hashes[compute_text_sha256(src)] = label
        idiom_name = label.split(":", 1)[1]
        ip = _IDIOMS_DIR / idiom_name
        if ip.is_file():
            idiom_files.append(ip)

    fixtures_dir = (eff_dir / "fixtures").resolve()
    dev_fixtures_dir = (eff_dir / "dev_fixtures").resolve()

    smoke_starter_paths: set[Path] = set()
    full_starter_paths: set[Path] = set()
    smoke_starter_hashes: set[str] = set()
    full_starter_hashes: set[str] = set()
    full_fixtures_to_check: list[Path] = []
    smoke_fixtures_to_check: list[Path] = []
    locked_starters_to_compile: list[tuple[str, Path, Path, str]] = []

    def _rel_label(path: Path) -> str:
        return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)

    # v2 frozen starter lockfile check
    starters_lock: StartersLock | None = None
    starters_root = (eff_dir / "starters").resolve()
    starters_full_dir = (starters_root / "full").resolve()
    starters_smoke_dir = (starters_root / "smoke").resolve()
    if eff_version >= 2:
        if not eff_dir.is_relative_to(root):
            errors.append(
                f"v2 benchmark suite_dir must live inside repo root {root}, got {eff_dir}"
            )
        starters_lock_path = eff_dir / "starters.lock.json"
        if not starters_lock_path.is_file():
            errors.append(f"missing v2 starter lockfile: {starters_lock_path}")
        else:
            try:
                starters_lock = load_starters_lock(starters_lock_path)
            except (OSError, ValueError) as exc:
                errors.append(f"invalid starters.lock.json: {exc}")
            else:
                if starters_lock.corpus_split_version != manifest.split_version:
                    errors.append(
                        f"starters.lock.json corpus_split_version="
                        f"{starters_lock.corpus_split_version} != manifest "
                        f"{manifest.split_version}"
                    )
                disk_starters: set[str] = set()
                if starters_root.is_dir():
                    allowed_dirs = {starters_full_dir, starters_smoke_dir}
                    for entry_p in sorted(starters_root.rglob("*")):
                        if entry_p.is_symlink():
                            errors.append(
                                f"symlink forbidden inside v2 starters/: {_rel_label(entry_p)}"
                            )
                            continue
                        if entry_p.is_dir():
                            if entry_p.resolve() not in allowed_dirs:
                                errors.append(
                                    f"unexpected subdirectory inside v2 starters/: "
                                    f"{_rel_label(entry_p)}"
                                )
                            continue
                        resolved_p = entry_p.resolve()
                        if (
                            resolved_p.parent not in allowed_dirs
                            or resolved_p.suffix != ".rp"
                        ):
                            errors.append(
                                f"unexpected file inside v2 starters/: {_rel_label(entry_p)}"
                            )
                            continue
                        if resolved_p.is_relative_to(root):
                            disk_starters.add(resolved_p.relative_to(root).as_posix())
                lock_keys = set(starters_lock.starters.keys())
                missing_on_disk = sorted(lock_keys - disk_starters)
                untracked_on_disk = sorted(disk_starters - lock_keys)
                if missing_on_disk:
                    errors.append(
                        f"starters.lock.json entries missing on disk: {missing_on_disk}"
                    )
                if untracked_on_disk:
                    errors.append(
                        f"starter files on disk missing from starters.lock.json: "
                        f"{untracked_on_disk}"
                    )
                for rel_key, entry in sorted(starters_lock.starters.items()):
                    raw_sp = root / rel_key
                    if raw_sp.is_symlink():
                        errors.append(f"locked starter {rel_key} must not be a symlink")
                        continue
                    sp = raw_sp.resolve()
                    if not sp.is_relative_to(root) or not sp.is_file():
                        continue
                    in_full = sp.parent == starters_full_dir
                    in_smoke = sp.parent == starters_smoke_dir
                    if in_full and entry.origin not in ("corpus_test", "hero_fixture"):
                        errors.append(
                            f"locked starter {rel_key} in starters/full has invalid "
                            f"origin={entry.origin!r}"
                        )
                    elif in_smoke and entry.origin not in ("corpus_val", "dev_hero_fixture"):
                        errors.append(
                            f"locked starter {rel_key} in starters/smoke has invalid "
                            f"origin={entry.origin!r}"
                        )
                    elif not in_full and not in_smoke:
                        errors.append(
                            f"locked starter {rel_key} must live directly under "
                            "starters/full or starters/smoke"
                        )
                    raw_b = sp.read_bytes()
                    if b"\r" in raw_b or raw_b.startswith(b"\xef\xbb\xbf"):
                        errors.append(
                            f"locked starter {rel_key} must be LF UTF-8 without BOM"
                        )
                    try:
                        src = raw_b.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        errors.append(f"locked starter {rel_key} is not valid UTF-8: {exc}")
                        continue
                    if parse_includes(src):
                        errors.append(f"locked starter {rel_key} must have 0 `include`s")
                    actual_sha = compute_text_sha256(src)
                    if actual_sha != entry.sha256:
                        errors.append(
                            f"locked starter {rel_key} sha256 mismatch: "
                            f"disk={actual_sha[:12]} != lock={entry.sha256[:12]}"
                        )
                    if actual_sha in train_hashes:
                        errors.append(
                            f"locked starter {rel_key} matches train family "
                            f"{train_hashes[actual_sha]!r}"
                        )
                    if actual_sha in example_hashes:
                        errors.append(
                            f"locked starter {rel_key} matches example/idiom "
                            f"{example_hashes[actual_sha]!r}"
                        )
                    if in_full:
                        full_starter_paths.add(sp)
                        full_starter_hashes.add(actual_sha)
                        if actual_sha in val_hashes:
                            errors.append(
                                f"locked full starter {rel_key} matches val family "
                                f"{val_hashes[actual_sha]!r}"
                            )
                        if entry.origin == "hero_fixture":
                            full_fixtures_to_check.append(sp)
                    elif in_smoke:
                        smoke_starter_paths.add(sp)
                        smoke_starter_hashes.add(actual_sha)
                        if actual_sha in test_hashes:
                            errors.append(
                                f"locked smoke starter {rel_key} matches test family "
                                f"{test_hashes[actual_sha]!r}"
                            )
                        if entry.origin == "dev_hero_fixture":
                            smoke_fixtures_to_check.append(sp)
                    if entry.origin == "corpus_test":
                        if fam_split_by_id.get(entry.source_family_id or "") != "test":
                            errors.append(
                                f"locked starter {rel_key} claims corpus_test "
                                f"{entry.source_family_id!r} which is not in test split"
                            )
                    elif (
                        entry.origin == "corpus_val"
                        and fam_split_by_id.get(entry.source_family_id or "") != "val"
                    ):
                        errors.append(
                            f"locked starter {rel_key} claims corpus_val "
                            f"{entry.source_family_id!r} which is not in val split"
                        )
                    locked_starters_to_compile.append((rel_key, sp, sp.parent, src))

    def _check_suite_tasks(
        suite_name: str,
        suite_obj: BenchmarkSuite,
        allowed_corpus_split: str,
        allowed_fixture_dir: Path,
        allowed_v2_dir: Path,
        allowed_v2_origins: tuple[str, str],
        own_paths: set[Path],
        own_hashes: set[str],
        fixture_bucket: list[Path],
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
            if b"\r" in raw_bytes or raw_bytes.startswith(b"\xef\xbb\xbf"):
                errors.append(
                    f"[{suite_name}] {task.id}: starter {task.starter_path} "
                    "must be LF UTF-8 without BOM"
                )
            try:
                src = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                errors.append(
                    f"[{suite_name}] {task.id}: starter {task.starter_path} invalid UTF-8: {exc}"
                )
                continue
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
                    f"[{suite_name}] {task.id}: starter matches example/idiom "
                    f"{example_hashes[h]!r}"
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

            if eff_version >= 2:
                if not sp.is_relative_to(allowed_v2_dir):
                    errors.append(
                        f"[{suite_name}] {task.id}: v2 starter {task.starter_path} must live "
                        f"inside {_rel_label(allowed_v2_dir)}"
                    )
                if not bd.is_relative_to(allowed_v2_dir):
                    errors.append(
                        f"[{suite_name}] {task.id}: v2 base_dir {task.base_dir} must live "
                        f"inside {_rel_label(allowed_v2_dir)}"
                    )
                rel_key = _rel_label(sp)
                if starters_lock is not None:
                    lock_entry = starters_lock.starters.get(rel_key)
                    if lock_entry is None:
                        errors.append(
                            f"[{suite_name}] {task.id}: starter {rel_key} missing from "
                            "starters.lock.json"
                        )
                    elif lock_entry.origin not in allowed_v2_origins:
                        errors.append(
                            f"[{suite_name}] {task.id}: starter {rel_key} has "
                            f"origin={lock_entry.origin!r}, expected {allowed_v2_origins}"
                        )
                    elif lock_entry.origin in ("hero_fixture", "dev_hero_fixture"):
                        fixture_bucket.append(sp)
            else:
                if sp in fam_by_path:
                    fid, split = fam_by_path[sp]
                    if split != allowed_corpus_split:
                        errors.append(
                            f"[{suite_name}] {task.id}: corpus starter {fid!r} has "
                            f"split={split!r}, expected {allowed_corpus_split!r}"
                        )
                elif sp.is_relative_to(allowed_fixture_dir):
                    fixture_bucket.append(sp)
                else:
                    errors.append(
                        f"[{suite_name}] {task.id}: starter {task.starter_path} is neither a "
                        f"{allowed_corpus_split}-split corpus archetype nor in "
                        f"{allowed_fixture_dir}"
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
        "smoke",
        smoke,
        "val",
        dev_fixtures_dir,
        starters_smoke_dir,
        ("corpus_val", "dev_hero_fixture"),
        smoke_starter_paths,
        smoke_starter_hashes,
        smoke_fixtures_to_check,
    )
    full_edits = _check_suite_tasks(
        "full",
        full,
        "test",
        fixtures_dir,
        starters_full_dir,
        ("corpus_test", "hero_fixture"),
        full_starter_paths,
        full_starter_hashes,
        full_fixtures_to_check,
    )

    overlap_paths = sorted(str(p) for p in (smoke_starter_paths & full_starter_paths))
    if overlap_paths:
        errors.append(f"starter path overlap between smoke and full: {overlap_paths}")
    overlap_hashes = smoke_starter_hashes & full_starter_hashes
    if overlap_hashes:
        errors.append("starter content hash overlap between smoke.json and tasks.json")

    dedup_full_fixtures = sorted(set(full_fixtures_to_check))
    dedup_smoke_fixtures = sorted(set(smoke_fixtures_to_check))
    full_fixture_sources = [
        (f"full_fixture:{p.name}", p.read_text(encoding="utf-8")) for p in dedup_full_fixtures
    ]
    smoke_fixture_sources = [
        (f"smoke_fixture:{p.name}", p.read_text(encoding="utf-8")) for p in dedup_smoke_fixtures
    ]

    if dedup_full_fixtures:
        refs = (
            [*train_sources, *val_sources, *exemplar_sources, *smoke_fixture_sources]
            if eff_version >= 2
            else [*train_sources, *exemplar_sources]
        )
        _check_fixture_similarity(dedup_full_fixtures, reference_sources=refs, errors=errors)

    if dedup_smoke_fixtures:
        refs = (
            [*train_sources, *test_sources, *exemplar_sources, *full_fixture_sources]
            if eff_version >= 2
            else [*train_sources, *exemplar_sources]
        )
        _check_fixture_similarity(dedup_smoke_fixtures, reference_sources=refs, errors=errors)

    if eff_version >= 2 and idiom_files:
        idiom_refs = [
            *val_sources,
            *test_sources,
            *full_fixture_sources,
            *smoke_fixture_sources,
        ]
        _check_fixture_similarity(idiom_files, reference_sources=idiom_refs, errors=errors)

    all_edits = smoke_edits + full_edits
    referenced_starter_paths = {sp for _, _, sp, _, _ in all_edits}
    unreferenced_locked = [
        item for item in locked_starters_to_compile if item[1] not in referenced_starter_paths
    ]
    if (all_edits or unreferenced_locked) and (check_renders or check_unchanged_starters_fail):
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
                    for rel_key, _sp, bd, src in unreferenced_locked:
                        verif = backend.verify(
                            src,
                            base_dir=bd,
                            seed=0,
                            budget=DEFAULT_BUDGET,
                            contact_sheet_size=512,
                        )
                        if not verif.ok or verif.stats is None:
                            errors.append(
                                f"[lock] {rel_key}: unreferenced locked starter failed "
                                f"verification ({verif.status}): {'; '.join(verif.diagnostics)}"
                            )
                            continue
                        if verif.stats.get("geometry", {}).get("surface_count", 0) != 0:
                            errors.append(
                                f"[lock] {rel_key}: unreferenced locked starter has non-zero "
                                "surface_count"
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
                    if st_json.get("geometry", {}).get("surface_count", 0) != 0:
                        errors.append(
                            f"[{suite_obj.suite}] {task.id}: starter has non-zero surface_count"
                        )
                    if check_unchanged_starters_fail:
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
                for rel_key, _sp, bd, src in unreferenced_locked:
                    chk = cli.check(source=src, base_dir=bd)
                    if not chk.ok or "warning RP03" in chk.stderr:
                        errors.append(
                            f"[lock] {rel_key}: unreferenced locked starter check failed/warned: "
                            f"{chk.stderr}"
                        )
                        continue
                    st_resp = cli.stats(
                        source=src,
                        base_dir=bd,
                        args=["--seed", "0"],
                        budget=DEFAULT_BUDGET,
                    )
                    if not st_resp.ok or "warning RP03" in st_resp.stderr:
                        errors.append(
                            f"[lock] {rel_key}: unreferenced locked starter stats failed/warned: "
                            f"{st_resp.stderr}"
                        )
                        continue
                    st_json = st_resp.json_stdout()
                    if st_json.get("geometry", {}).get("surface_count", 0) != 0:
                        errors.append(
                            f"[lock] {rel_key}: unreferenced locked starter has non-zero "
                            "surface_count"
                        )

    gen_unseen_count = 0
    if eff_version >= 2:
        eff_gen_unseen = (
            (eff_dir / "gen_unseen.json")
            if gen_unseen_path is None
            else Path(gen_unseen_path).resolve()
        )
        eff_gen_subjects = (
            (eff_dir / "gen_unseen_subjects.json")
            if gen_unseen_subjects_path is None
            else Path(gen_unseen_subjects_path).resolve()
        )
        gen_unseen_suite: BenchmarkSuite | None = None
        if not eff_gen_unseen.is_file():
            errors.append(f"missing v2 unseen generation suite: {eff_gen_unseen}")
        else:
            try:
                gen_unseen_suite = load_benchmark_suite(eff_gen_unseen)
            except (OSError, ValueError) as exc:
                errors.append(f"invalid gen_unseen.json: {exc}")
            else:
                gen_unseen_count = len(gen_unseen_suite.tasks)
                if gen_unseen_suite.version != eff_version:
                    errors.append(
                        f"gen_unseen.json version={gen_unseen_suite.version} != expected "
                        f"{eff_version}"
                    )
                if gen_unseen_suite.suite != "custom":
                    errors.append(
                        f"gen_unseen.json must declare suite='custom', got "
                        f"{gen_unseen_suite.suite!r}"
                    )
                if len(gen_unseen_suite.tasks) != 15:
                    errors.append(
                        f"gen_unseen.json must contain 15 generation tasks, got "
                        f"{len(gen_unseen_suite.tasks)}"
                    )
                non_gen = [t.id for t in gen_unseen_suite.tasks if t.category != "generation"]
                if non_gen:
                    errors.append(
                        f"gen_unseen.json contains non-generation tasks: {non_gen}"
                    )
                unseen_ids = {t.id for t in gen_unseen_suite.tasks}
                overlap_smoke = sorted(unseen_ids & smoke_ids)
                overlap_full = sorted(unseen_ids & full_ids)
                if overlap_smoke:
                    errors.append(
                        f"gen_unseen.json task IDs overlap smoke.json: {overlap_smoke}"
                    )
                if overlap_full:
                    errors.append(
                        f"gen_unseen.json task IDs overlap tasks.json: {overlap_full}"
                    )
                existing_instr = {
                    t.instruction.strip() for t in (*smoke.tasks, *full.tasks)
                }
                for t in gen_unseen_suite.tasks:
                    if t.instruction.strip() in existing_instr:
                        errors.append(
                            f"gen_unseen.json task {t.id!r} duplicates an instruction from "
                            "smoke.json/tasks.json"
                        )

        if not eff_gen_subjects.is_file():
            errors.append(f"missing v2 unseen generation subjects lockfile: {eff_gen_subjects}")
        else:
            try:
                subjects_lock = load_gen_unseen_subjects(eff_gen_subjects)
            except (OSError, ValueError) as exc:
                errors.append(f"invalid gen_unseen_subjects.json: {exc}")
            else:
                if gen_unseen_suite is not None:
                    suite_task_ids = {t.id for t in gen_unseen_suite.tasks}
                    lock_task_ids = set(subjects_lock.subjects.keys())
                    missing_subj = sorted(suite_task_ids - lock_task_ids)
                    extra_subj = sorted(lock_task_ids - suite_task_ids)
                    if missing_subj:
                        errors.append(
                            f"gen_unseen_subjects.json missing task(s): {missing_subj}"
                        )
                    if extra_subj:
                        errors.append(
                            f"gen_unseen_subjects.json has extra task(s) not in gen_unseen.json: "
                            f"{extra_subj}"
                        )

                covered_cats = {s.category for s in subjects_lock.subjects.values()}
                missing_cats = [c for c in CATEGORIES if c not in covered_cats]
                if missing_cats:
                    errors.append(
                        f"gen_unseen_subjects.json does not cover all 11 categories; missing: "
                        f"{missing_cats}"
                    )

                all_banned: set[str] = set()
                for tid, subj in sorted(subjects_lock.subjects.items()):
                    all_banned.update(subj.banned_tokens)
                    if (
                        subj.origin == "corpus_test_concept"
                        and fam_split_by_id.get(subj.source_family_id or "") != "test"
                    ):
                            errors.append(
                                f"gen_unseen_subjects.json task {tid!r} claims "
                                f"corpus_test_concept {subj.source_family_id!r} which is not in "
                                "corpus test split"
                            )

                # Zero banned_tokens collision with corpus train families
                for fam in manifest.families:
                    if fam.split != "train":
                        continue
                    haystack = f"{fam.family_id} {fam.description} {' '.join(fam.tags)}"
                    hits = find_banned_token_hits(haystack, all_banned)
                    if hits:
                        errors.append(
                            f"corpus train family {fam.family_id!r} collides with "
                            f"gen_unseen banned_tokens: {', '.join(hits)}"
                        )

                # Zero banned_tokens collision with synth_corpus/species_plan.json & manifest.json
                synth_plan_path = root / "synth_corpus" / "species_plan.json"
                if synth_plan_path.is_file():
                    try:
                        splan = load_species_plan(synth_plan_path)
                    except (OSError, ValueError) as exc:
                        errors.append(f"invalid synth_corpus/species_plan.json: {exc}")
                    else:
                        for sp in splan.species:
                            haystack = (
                                f"{sp.species_id} {sp.common_name} {sp.botanical_name} {sp.brief}"
                            )
                            hits = find_banned_token_hits(haystack, all_banned)
                            if hits:
                                errors.append(
                                    f"synth_corpus plan entry {sp.species_id!r} collides with "
                                    f"gen_unseen banned_tokens: {', '.join(hits)}"
                                )

                synth_manifest_path = root / "synth_corpus" / "manifest.json"
                if synth_manifest_path.is_file():
                    try:
                        smanifest = load_synth_manifest(synth_manifest_path)
                    except (OSError, ValueError) as exc:
                        errors.append(f"invalid synth_corpus/manifest.json: {exc}")
                    else:
                        for sp in smanifest.species:
                            haystack = (
                                f"{sp.species_id} {sp.common_name} {sp.botanical_name} "
                                f"{sp.description} {' '.join(sp.tags)}"
                            )
                            hits = find_banned_token_hits(haystack, all_banned)
                            if hits:
                                errors.append(
                                    f"synth_corpus manifest entry {sp.species_id!r} collides with "
                                    f"gen_unseen banned_tokens: {', '.join(hits)}"
                                )

    return BenchmarkValidationReport(
        ok=len(errors) == 0,
        smoke_count=len(smoke.tasks),
        full_count=len(full.tasks),
        gen_unseen_count=gen_unseen_count,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


__all__ = [
    "BenchmarkValidationReport",
    "validate_benchmark_suites",
]
