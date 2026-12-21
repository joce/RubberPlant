"""Schema, CI quality/anti-leakage validator, fragment merger, and gallery for `synth_corpus/`."""

from __future__ import annotations

import difflib
import hashlib
import html
import io
import json
import re
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..bridge import (
    BridgeError,
    CliWorker,
    CliWorkerPool,
    ViewerWorker,
    ViewerWorkerPool,
    find_repo_root,
)
from .let_params import (
    LetDeclaration,
    RpSyntaxScanError,
    has_forbidden_range_tag,
    has_weight_keyword,
    is_valid_rp_let_ident,
    rewrite_let_values,
    scan_prelude,
)
from .probes import generate_param_box_probes
from .schema import (
    CATEGORIES,
    FAMILY_ID_RE,
    MAX_SAFE_SEED,
    MAX_TUNABLE_PARAMS,
    MIN_TUNABLE_PARAMS,
    CategorySlug,
    TunableParamSpec,
    _load_strict_json,
    load_manifest,
)
from .similarity import find_banned_token_hits, normalize_rules_tokens
from .validator import (
    CORPUS_BUDGET,
    _compact_stderr,
    _extract_geometry_metrics,
    _extract_warning_lines,
    _reject_includes,
)

MIN_PLAN_SPECIES = 150
MIN_SYNTH_LINES = 40
MAX_SYNTH_LINES = 160
MIN_PROBE_PASS_RATE = 0.80
HELDOUT_SIMILARITY_MAX = 0.72
PAIRWISE_SIMILARITY_MAX = 0.85

_BATCH_RE = re.compile(r"^batch_[1-9][0-9]*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_CATEGORY_ORDER = {cat: idx for idx, cat in enumerate(CATEGORIES)}
_SILHOUETTE_CAMERAS = ("35,25,fit", "0,0,fit", "0,90,fit")

# Additional non-gen_unseen held-out subject tokens covering `corpus/` val families,
# `shrub_flowering_azalea` (test #11), `benchmarks/v2/starters/` hero fixtures, and
# all `tasks.json` (15) + `smoke.json` (3) generation subjects (BP.5 §4.2).
HELD_OUT_BANNED_TOKENS: frozenset[str] = frozenset(
    {
        # corpus/ val families & test #11 & hero fixtures
        "alder",
        "alnus",
        "larch",
        "larix",
        "baobab",
        "adansonia",
        "maidenhair",
        "adiantum",
        "lupine",
        "lupinus",
        "currant",
        "ribes",
        "sedge",
        "carex",
        "dragon_tree",
        "dracaena",
        "dahlia",
        "prostrate_juniper",
        "juniper",
        "juniperus",
        "jasmine",
        "trachelospermum",
        "jasminum",
        "azalea",
        "rhododendron",
        "beech",
        "fagus",
        "grape",
        "grapevine",
        "vitis",
        "parthenocissus",
        "scots",
        "sylvestris",
        "viburnum",
        "asplenium",
        # tasks.json & smoke.json generation subjects
        "acacia",
        "vachellia",
        "sword_fern",
        "nephrolepis",
        "cascade_bonsai",
        "kengai",
        "sabal",
        "palmetto",
        "fan_palm_crown",
        "bamboo",
        "phyllostachys",
        "bambusa",
        "saguaro",
        "carnegiea",
        "tulip",
        "tulips",
        "tulipa",
        "taproot_system",
        "deep_taproot",
        "topiary",
        "clipped_dome",
        "orchid",
        "orchids",
        "phalaenopsis",
        "windswept_pine",
        "coastal_pine",
        "birch",
        "birches",
        "betula",
        "mediterranean_cypress",
        "cupressus",
        "tussock_grass",
        "bellflower",
        "bell_flower",
        "campanula",
    }
)


def _check_batch_name(value: str) -> str:
    s = value.strip()
    if _BATCH_RE.fullmatch(s) is None:
        raise ValueError(f"invalid batch name {value!r}: expected pattern {_BATCH_RE.pattern}")
    return s


def _check_tag_list(values: list[str], *, field_name: str) -> list[str]:
    if not values:
        raise ValueError(f"{field_name} must be non-empty")
    seen: set[str] = set()
    out: list[str] = []
    for item in values:
        if _TAG_RE.fullmatch(item) is None:
            raise ValueError(
                f"invalid entry {item!r} in {field_name}: expected lowercase token "
                f"matching {_TAG_RE.pattern}"
            )
        if item in seen:
            raise ValueError(f"duplicate entry {item!r} in {field_name}")
        seen.add(item)
        out.append(item)
    return out


class SpeciesPlanEntry(BaseModel):
    """One planned `train`-only species slot in `synth_corpus/species_plan.json`."""

    model_config = ConfigDict(extra="forbid")

    species_id: str
    category: CategorySlug
    batch: str
    common_name: str
    botanical_name: str
    target_features: list[str]
    brief: str

    @field_validator("species_id")
    @classmethod
    def _check_species_id(cls, value: str) -> str:
        if FAMILY_ID_RE.fullmatch(value) is None:
            raise ValueError(
                f"invalid species_id {value!r}: expected lowercase snake_case matching "
                f"{FAMILY_ID_RE.pattern}"
            )
        return value

    @field_validator("batch")
    @classmethod
    def _check_batch(cls, value: str) -> str:
        return _check_batch_name(value)

    @field_validator("common_name", "botanical_name")
    @classmethod
    def _check_name(cls, value: str, info: Any) -> str:
        s = value.strip()
        if not s:
            raise ValueError(f"{info.field_name} must be non-empty")
        if len(s) > 120:
            raise ValueError(f"{info.field_name} exceeds 120 chars ({len(s)})")
        return s

    @field_validator("brief")
    @classmethod
    def _check_brief(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("brief must be non-empty")
        if len(s) > 360:
            raise ValueError(f"brief exceeds 360 chars ({len(s)})")
        return s

    @field_validator("target_features")
    @classmethod
    def _check_features(cls, values: list[str]) -> list[str]:
        return _check_tag_list(values, field_name="target_features")


class SpeciesPlan(BaseModel):
    """Root schema for `synth_corpus/species_plan.json`."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    target_count: int
    batches: dict[str, int]
    species: list[SpeciesPlanEntry]

    @field_validator("target_count", mode="before")
    @classmethod
    def _check_target_count(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"target_count must be an integer >= 1, got {value!r}")
        return value

    @field_validator("batches", mode="before")
    @classmethod
    def _check_batches_raw(cls, value: Any) -> dict[str, int]:
        if not isinstance(value, dict) or not value:
            raise ValueError("batches must be a non-empty mapping of batch_name -> count")
        out: dict[str, int] = {}
        for bname, bcount in value.items():
            if not isinstance(bname, str):
                raise ValueError(f"batch name must be a string, got {type(bname).__name__}")
            _check_batch_name(bname)
            if isinstance(bcount, bool) or not isinstance(bcount, int) or bcount < 1:
                raise ValueError(f"batch {bname!r} count must be an integer >= 1, got {bcount!r}")
            out[bname] = bcount
        return out

    @model_validator(mode="after")
    def _check_plan_consistency(self) -> SpeciesPlan:
        seen: set[str] = set()
        actual_batches: Counter[str] = Counter()
        for entry in self.species:
            if entry.species_id in seen:
                raise ValueError(f"duplicate species_id {entry.species_id!r} in species_plan")
            seen.add(entry.species_id)
            actual_batches[entry.batch] += 1
        if len(self.species) != self.target_count:
            raise ValueError(
                f"target_count ({self.target_count}) != len(species) ({len(self.species)})"
            )
        for bname, bcount in self.batches.items():
            _check_batch_name(bname)
            if isinstance(bcount, bool) or not isinstance(bcount, int) or bcount < 1:
                raise ValueError(f"batch {bname!r} count must be an integer >= 1, got {bcount!r}")
        if dict(actual_batches) != self.batches:
            raise ValueError(
                f"batches summary {self.batches} does not match actual counts "
                f"{dict(actual_batches)}"
            )
        return self


class SynthSpeciesEntry(BaseModel):
    """Metadata, provenance, and tunable parameter box for one `synth_corpus/` species."""

    model_config = ConfigDict(extra="forbid")

    species_id: str
    category: CategorySlug
    split: Literal["train"] = "train"
    batch: str
    path: str
    sha256: str
    common_name: str
    botanical_name: str
    description: str
    tags: list[str]
    default_seed: int = 0
    stochastic: bool
    features: list[str]
    author_method: str = "antigravity_gemini_helium"
    tunable_params: dict[str, TunableParamSpec]

    @field_validator("species_id")
    @classmethod
    def _check_species_id(cls, value: str) -> str:
        if FAMILY_ID_RE.fullmatch(value) is None:
            raise ValueError(
                f"invalid species_id {value!r}: expected lowercase snake_case matching "
                f"{FAMILY_ID_RE.pattern}"
            )
        return value

    @field_validator("batch")
    @classmethod
    def _check_batch(cls, value: str) -> str:
        return _check_batch_name(value)

    @field_validator("sha256")
    @classmethod
    def _check_sha256(cls, value: str) -> str:
        s = value.strip()
        if _SHA256_RE.fullmatch(s) is None:
            raise ValueError(f"sha256 must be 64 lowercase hex characters, got {value!r}")
        return s

    @field_validator("common_name", "botanical_name", "author_method")
    @classmethod
    def _check_short_str(cls, value: str, info: Any) -> str:
        s = value.strip()
        if not s:
            raise ValueError(f"{info.field_name} must be non-empty")
        if len(s) > 120:
            raise ValueError(f"{info.field_name} exceeds 120 chars ({len(s)})")
        return s

    @field_validator("description")
    @classmethod
    def _check_description(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("description must be non-empty")
        if len(s) > 240:
            raise ValueError(f"description exceeds 240 chars ({len(s)})")
        return s

    @field_validator("tags", "features")
    @classmethod
    def _check_lists(cls, values: list[str], info: Any) -> list[str]:
        return _check_tag_list(values, field_name=str(info.field_name))

    @field_validator("stochastic", mode="before")
    @classmethod
    def _check_stochastic(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError(f"stochastic must be a boolean, got {type(value).__name__}")
        return value

    @field_validator("default_seed", mode="before")
    @classmethod
    def _check_default_seed(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"default_seed must be an int, got {type(value).__name__}")
        if abs(value) > MAX_SAFE_SEED:
            raise ValueError(f"default_seed exceeds |seed| <= {MAX_SAFE_SEED}: {value}")
        return value

    @field_validator("tunable_params")
    @classmethod
    def _check_tunable_params(
        cls, params: dict[str, TunableParamSpec]
    ) -> dict[str, TunableParamSpec]:
        count = len(params)
        if not (MIN_TUNABLE_PARAMS <= count <= MAX_TUNABLE_PARAMS):
            raise ValueError(
                f"expected {MIN_TUNABLE_PARAMS}..{MAX_TUNABLE_PARAMS} tunable_params, got {count}"
            )
        for key in params:
            if not is_valid_rp_let_ident(key):
                raise ValueError(
                    f"tunable_params key {key!r} is not a valid non-reserved `.rp` `let` identifier"
                )
        return params

    @model_validator(mode="after")
    def _check_canonical_path(self) -> SynthSpeciesEntry:
        expected = f"archetypes/{self.species_id}.rp"
        if self.path != expected:
            raise ValueError(f"path must be {expected!r}, got {self.path!r}")
        return self


class SynthCorpusManifest(BaseModel):
    """Root schema for `synth_corpus/manifest.json` (`train`-only species)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    species: list[SynthSpeciesEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_unique_ids(self) -> SynthCorpusManifest:
        seen: set[str] = set()
        for entry in self.species:
            if entry.species_id in seen:
                raise ValueError(f"duplicate species_id {entry.species_id!r}")
            seen.add(entry.species_id)
        return self


def load_species_plan(path: Path) -> SpeciesPlan:
    """Load and strictly validate `synth_corpus/species_plan.json`."""
    return SpeciesPlan.model_validate(_load_strict_json(path))


def load_synth_manifest(path: Path) -> SynthCorpusManifest:
    """Load and strictly validate `synth_corpus/manifest.json` or a batch fragment."""
    return SynthCorpusManifest.model_validate(_load_strict_json(path))


@dataclass(frozen=True, slots=True)
class SynthSpeciesValidationResult:
    """Validation outcome for one landed `synth_corpus/` species."""

    species_id: str
    category: str
    batch: str
    path: str
    ok: bool
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    line_count: int | None = None
    primitive_count: int | None = None
    height: float | None = None
    crown_width: float | None = None
    aspect_ratio: float | None = None
    probes_run: int = 0
    probes_passed: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "species_id": self.species_id,
            "category": self.category,
            "batch": self.batch,
            "path": self.path,
            "ok": self.ok,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "line_count": self.line_count,
            "primitive_count": self.primitive_count,
            "height": self.height,
            "crown_width": self.crown_width,
            "aspect_ratio": self.aspect_ratio,
            "probes_run": self.probes_run,
            "probes_passed": self.probes_passed,
        }


@dataclass(frozen=True, slots=True)
class SynthValidationReport:
    """Aggregate report for `rp-ai synth-corpus-validate`."""

    manifest_path: str
    plan_path: str | None
    synth_dir: str
    fragment: bool
    ok: bool
    plan_count: int = 0
    global_errors: tuple[str, ...] = ()
    species: tuple[SynthSpeciesValidationResult, ...] = field(default_factory=tuple)
    elapsed_s: float = 0.0

    @property
    def passed_count(self) -> int:
        return sum(1 for sp in self.species if sp.ok)

    @property
    def failed_count(self) -> int:
        return sum(1 for sp in self.species if not sp.ok)

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_path": self.manifest_path,
            "plan_path": self.plan_path,
            "synth_dir": self.synth_dir,
            "fragment": self.fragment,
            "ok": self.ok,
            "plan_count": self.plan_count,
            "total": len(self.species),
            "passed": self.passed_count,
            "failed": self.failed_count,
            "elapsed_s": round(self.elapsed_s, 3),
            "global_errors": list(self.global_errors),
            "species": [sp.to_dict() for sp in self.species],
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


def _compute_text_sha256(text: str) -> str:
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _collect_banned_tokens(repo_root: Path, global_errors: list[str]) -> set[str]:
    from ..bench.schema import load_gen_unseen_subjects

    banned = set(HELD_OUT_BANNED_TOKENS)
    subjects_path = repo_root / "benchmarks" / "v2" / "gen_unseen_subjects.json"
    if not subjects_path.is_file():
        global_errors.append(f"missing gen_unseen subjects blocklist: {subjects_path}")
        return banned
    try:
        lock = load_gen_unseen_subjects(subjects_path)
    except (OSError, ValueError) as exc:
        global_errors.append(f"invalid gen_unseen_subjects.json: {exc}")
        return banned
    for subj in lock.subjects.values():
        banned.update(subj.banned_tokens)
    return banned


def _collect_heldout_sources(
    repo_root: Path,
    global_errors: list[str],
) -> tuple[
    set[str],
    list[tuple[str, str, tuple[str, ...], set[tuple[str, str, str]]]],
]:
    """Return `(all_corpus_family_ids, heldout_sources)` for anti-leakage similarity checks."""
    corpus_ids: set[str] = set()
    refs: list[tuple[str, str, tuple[str, ...], set[tuple[str, str, str]]]] = []
    seen_labels: set[str] = set()

    def _add_ref(label: str, path: Path) -> None:
        if label in seen_labels or not path.is_file():
            return
        seen_labels.add(label)
        src = path.read_text(encoding="utf-8")
        toks = normalize_rules_tokens(src)
        refs.append((label, _compute_text_sha256(src), toks, _trigram_set(toks)))

    corpus_manifest_path = repo_root / "corpus" / "manifest.json"
    if not corpus_manifest_path.is_file():
        global_errors.append(
            f"missing corpus/manifest.json for anti-leakage checks: {corpus_manifest_path}"
        )
    else:
        try:
            manifest = load_manifest(corpus_manifest_path)
        except (OSError, ValueError) as exc:
            global_errors.append(f"invalid corpus/manifest.json: {exc}")
        else:
            for fam in manifest.families:
                corpus_ids.add(fam.family_id)
                if fam.split in ("val", "test"):
                    _add_ref(
                        f"{fam.split}:{fam.family_id}",
                        (repo_root / "corpus" / fam.path).resolve(),
                    )

    starters_root = repo_root / "benchmarks" / "v2" / "starters"
    for split_sub in ("full", "smoke"):
        sub_dir = starters_root / split_sub
        if sub_dir.is_dir():
            for rp_file in sorted(sub_dir.glob("*.rp")):
                _add_ref(f"v2_{split_sub}_starter:{rp_file.name}", rp_file.resolve())

    if not refs:
        global_errors.append(
            "no held-out val/test/starter references found for anti-leakage verification"
        )

    return corpus_ids, refs


def _check_synth_filesystem_1to1(manifest: SynthCorpusManifest, synth_dir: Path) -> list[str]:
    errors: list[str] = []
    synth_root = synth_dir.resolve()
    archetypes_dir = synth_dir / "archetypes"
    expected_paths = {sp.path for sp in manifest.species}
    if archetypes_dir.is_symlink():
        return [f"symlink forbidden for synth_corpus/archetypes/: {archetypes_dir}"]
    if not archetypes_dir.is_dir():
        if expected_paths:
            return [f"missing archetypes directory: {archetypes_dir}"]
        return []

    actual_paths: set[str] = set()
    for entry_p in sorted(archetypes_dir.rglob("*")):
        if entry_p.is_symlink():
            errors.append(
                f"symlink forbidden under synth_corpus/archetypes/: "
                f"{entry_p.relative_to(synth_dir).as_posix()}"
            )
            continue
        if entry_p.is_dir():
            errors.append(
                f"unexpected subdirectory under synth_corpus/archetypes/: "
                f"{entry_p.relative_to(synth_dir).as_posix()}"
            )
            continue
        resolved_p = entry_p.resolve()
        if not resolved_p.is_relative_to(synth_root):
            errors.append(
                f"archetype path escapes synth_corpus/: "
                f"{entry_p.relative_to(synth_dir).as_posix()}"
            )
            continue
        rel_posix = entry_p.relative_to(synth_dir).as_posix()
        if entry_p.parent != archetypes_dir or entry_p.suffix != ".rp":
            errors.append(f"unexpected non-.rp file under synth_corpus/archetypes/: {rel_posix}")
            continue
        actual_paths.add(rel_posix)

    for missing in sorted(expected_paths - actual_paths):
        errors.append(f"manifest entry missing archetype file: {missing}")
    for extra in sorted(actual_paths - expected_paths):
        errors.append(f"orphan archetype file not listed in manifest: {extra}")

    return errors


def _validate_single_species(
    worker: CliWorker,
    entry: SynthSpeciesEntry,
    *,
    synth_dir: Path,
    latin_samples: int,
    banned_tokens: set[str],
    corpus_ids: set[str],
    plan_by_id: dict[str, SpeciesPlanEntry] | None,
    heldout_refs: Sequence[tuple[str, str, tuple[str, ...], set[tuple[str, str, str]]]],
) -> tuple[
    SynthSpeciesValidationResult,
    tuple[str, str, tuple[str, ...], set[tuple[str, str, str]]] | None,
]:
    errors: list[str] = []
    warnings: list[str] = []

    if entry.species_id in corpus_ids:
        errors.append(f"species_id {entry.species_id!r} collides with locked corpus/ family_id")

    if plan_by_id is not None:
        planned = plan_by_id.get(entry.species_id)
        if planned is None:
            errors.append(f"species_id {entry.species_id!r} is not listed in species_plan.json")
        else:
            if planned.category != entry.category:
                errors.append(
                    f"category {entry.category!r} disagrees with species_plan "
                    f"{planned.category!r}"
                )
            if planned.batch != entry.batch:
                errors.append(
                    f"batch {entry.batch!r} disagrees with species_plan {planned.batch!r}"
                )

    meta_text = (
        f"{entry.species_id} {entry.common_name} {entry.botanical_name} "
        f"{entry.description} {' '.join(entry.tags)}"
    )
    banned_hits = find_banned_token_hits(meta_text, banned_tokens)
    if banned_hits:
        errors.append(f"species metadata hits held-out banned token(s): {', '.join(banned_hits)}")

    synth_root = synth_dir.resolve()
    arch_dir = synth_dir / "archetypes"
    raw_rp_path = synth_dir / entry.path
    if arch_dir.is_symlink() or raw_rp_path.is_symlink():
        return (
            SynthSpeciesValidationResult(
                species_id=entry.species_id,
                category=entry.category,
                batch=entry.batch,
                path=entry.path,
                ok=False,
                errors=(*errors, f"archetype path must not traverse a symlink: {raw_rp_path}"),
            ),
            None,
        )
    rp_path = raw_rp_path.resolve()
    if not rp_path.is_relative_to(synth_root):
        return (
            SynthSpeciesValidationResult(
                species_id=entry.species_id,
                category=entry.category,
                batch=entry.batch,
                path=entry.path,
                ok=False,
                errors=(*errors, f"archetype path escaped synth_corpus/: {entry.path}"),
            ),
            None,
        )
    if not rp_path.is_file():
        return (
            SynthSpeciesValidationResult(
                species_id=entry.species_id,
                category=entry.category,
                batch=entry.batch,
                path=entry.path,
                ok=False,
                errors=(*errors, f"missing .rp file: {rp_path}"),
            ),
            None,
        )

    raw_bytes = rp_path.read_bytes()
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        errors.append("file contains UTF-8 BOM; must be plain UTF-8")
    try:
        source = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        return (
            SynthSpeciesValidationResult(
                species_id=entry.species_id,
                category=entry.category,
                batch=entry.batch,
                path=entry.path,
                ok=False,
                errors=(*errors, f"invalid UTF-8 encoding: {exc}"),
            ),
            None,
        )

    if "\r" in source:
        errors.append("file contains CR/CRLF line endings; LF (`\\n`) is required")

    line_count = len(source.splitlines())
    if not (MIN_SYNTH_LINES <= line_count <= MAX_SYNTH_LINES):
        errors.append(
            f"line count {line_count} outside [{MIN_SYNTH_LINES}, {MAX_SYNTH_LINES}]"
        )

    actual_sha = _compute_text_sha256(source)
    if actual_sha != entry.sha256:
        errors.append(
            f"sha256 mismatch: disk={actual_sha[:12]} != manifest={entry.sha256[:12]}"
        )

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
        for param_name, spec in entry.tunable_params.items():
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
        if has_weight != entry.stochastic:
            errors.append(
                f"`stochastic` metadata is {entry.stochastic}, but `weight` keyword present="
                f"{has_weight}"
            )
    except RpSyntaxScanError as exc:
        errors.append(f"comment scan error: {exc}")

    # Anti-leakage check against all held-out val/test/fixture sources
    cand_sig: tuple[str, str, tuple[str, ...], set[tuple[str, str, str]]] | None = None
    try:
        cand_toks = normalize_rules_tokens(source)
        cand_grams = _trigram_set(cand_toks)
        cand_sig = (entry.species_id, actual_sha, cand_toks, cand_grams)
    except RpSyntaxScanError as exc:
        errors.append(f"similarity scan error: {exc}")
        cand_toks = ()
        cand_grams = set()

    for label, ref_sha, ref_toks, ref_grams in heldout_refs:
        if actual_sha == ref_sha:
            errors.append(f"exact SHA-256 leakage match with held-out {label}")
            continue
        if cand_sig is None:
            continue
        jac = _jaccard(cand_grams, ref_grams)
        sm = difflib.SequenceMatcher(None, cand_toks, ref_toks, autojunk=False)
        if jac < HELDOUT_SIMILARITY_MAX and sm.quick_ratio() < HELDOUT_SIMILARITY_MAX:
            continue
        seq = sm.ratio()
        if max(jac, seq) >= HELDOUT_SIMILARITY_MAX:
            errors.append(
                f"too structurally similar to held-out {label} "
                f"(jaccard={jac:.3f}, seq={seq:.3f} >= {HELDOUT_SIMILARITY_MAX})"
            )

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
            args=["--seed", str(entry.default_seed)],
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
            elif not any(
                isinstance(f, dict) and isinstance(f.get("count"), int) and f["count"] > 0
                for f in firings
            ):
                errors.append("no production rule fired at default_seed")

            prim_count, height, crown_width, aspect_ratio, geom_err = _extract_geometry_metrics(
                stats_json, require_default_bounds=True
            )
            if geom_err is not None:
                errors.append(geom_err)
            else:
                geom_obj = stats_json.get("geometry")
                if isinstance(geom_obj, dict) and geom_obj.get("surface_count", 0) != 0:
                    errors.append("synth_corpus archetypes must have surface_count == 0")

        can_probe = check_resp.ok and all(
            (k in lets and lets[k].is_numeric_literal) for k in entry.tunable_params
        )
        if can_probe:
            probes = generate_param_box_probes(
                entry.species_id, entry.tunable_params, latin_samples=latin_samples
            )
            probe_failures: list[str] = []
            for probe in probes:
                probes_run += 1
                mutated = rewrite_let_values(source, probe.values)
                p_resp = worker.stats(
                    source=mutated,
                    base_dir=rp_path.parent,
                    args=["--seed", str(entry.default_seed)],
                    budget=CORPUS_BUDGET,
                )
                p_warns = _extract_warning_lines(p_resp.stderr)
                if not p_resp.ok:
                    probe_failures.append(
                        f"probe `{probe.name}` failed: {_compact_stderr(p_resp.stderr)}"
                    )
                    continue
                if p_warns:
                    probe_failures.append(
                        f"probe `{probe.name}` warned: {' | '.join(p_warns)}"
                    )
                    continue
                p_stats = p_resp.json_stdout()
                _, _, _, _, p_geom_err = _extract_geometry_metrics(
                    p_stats, require_default_bounds=False
                )
                if p_geom_err is not None:
                    probe_failures.append(f"probe `{probe.name}` invalid geometry: {p_geom_err}")
                    continue
                probes_passed += 1

            pass_rate = probes_passed / probes_run if probes_run else 0.0
            if pass_rate < MIN_PROBE_PASS_RATE:
                errors.append(
                    f"probe pass rate {probes_passed}/{probes_run} ({pass_rate:.0%}) < "
                    f"{MIN_PROBE_PASS_RATE:.0%}: {'; '.join(probe_failures[:3])}"
                )
            elif probe_failures:
                warnings.extend(probe_failures)
    except BridgeError as exc:
        errors.append(f"worker bridge error: {exc}")

    return (
        SynthSpeciesValidationResult(
            species_id=entry.species_id,
            category=entry.category,
            batch=entry.batch,
            path=entry.path,
            ok=len(errors) == 0,
            errors=tuple(errors),
            warnings=tuple(warnings),
            line_count=line_count,
            primitive_count=prim_count,
            height=height,
            crown_width=crown_width,
            aspect_ratio=aspect_ratio,
            probes_run=probes_run,
            probes_passed=probes_passed,
        ),
        cand_sig,
    )


def validate_synth_corpus(
    manifest_path: Path | None = None,
    *,
    plan_path: Path | None = None,
    synth_dir: Path | None = None,
    fragment: bool = False,
    category: str | None = None,
    batch: str | None = None,
    species_ids: Sequence[str] | None = None,
    latin_samples: int = 5,
    max_workers: int | None = None,
    cli_binary: str | Path | None = None,
    repo_root: Path | None = None,
) -> SynthValidationReport:
    """Validate `synth_corpus/species_plan.json`, `manifest.json`, `.rp` quality, and leakage."""
    t0 = time.monotonic()
    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
    eff_manifest = (
        (root / "synth_corpus" / "manifest.json").resolve()
        if manifest_path is None
        else Path(manifest_path).resolve()
    )
    eff_synth_dir = (
        Path(synth_dir).resolve()
        if synth_dir is not None
        else ((root / "synth_corpus").resolve() if fragment else eff_manifest.parent)
    )
    eff_plan = (
        (eff_synth_dir / "species_plan.json").resolve()
        if plan_path is None
        else Path(plan_path).resolve()
    )

    if latin_samples < 0:
        return SynthValidationReport(
            manifest_path=str(eff_manifest),
            plan_path=str(eff_plan),
            synth_dir=str(eff_synth_dir),
            fragment=fragment,
            ok=False,
            global_errors=(f"latin_samples must be >= 0, got {latin_samples}",),
            elapsed_s=time.monotonic() - t0,
        )
    if max_workers is not None and max_workers < 1:
        return SynthValidationReport(
            manifest_path=str(eff_manifest),
            plan_path=str(eff_plan),
            synth_dir=str(eff_synth_dir),
            fragment=fragment,
            ok=False,
            global_errors=(f"max_workers must be >= 1, got {max_workers}",),
            elapsed_s=time.monotonic() - t0,
        )

    global_errors: list[str] = []
    banned_tokens = _collect_banned_tokens(root, global_errors)
    corpus_ids, heldout_refs = _collect_heldout_sources(root, global_errors)

    # 1. Validate species_plan.json
    plan_count = 0
    plan_by_id: dict[str, SpeciesPlanEntry] | None = None
    if eff_plan.is_file():
        try:
            plan = load_species_plan(eff_plan)
        except (OSError, ValueError) as exc:
            global_errors.append(f"species_plan.json schema error: {exc}")
        else:
            plan_count = len(plan.species)
            plan_by_id = {sp.species_id: sp for sp in plan.species}
            if plan_count < MIN_PLAN_SPECIES:
                global_errors.append(
                    f"species_plan.json has {plan_count} species; expected >= {MIN_PLAN_SPECIES}"
                )
            plan_cats = {sp.category for sp in plan.species}
            missing_cats = [cat for cat in CATEGORIES if cat not in plan_cats]
            if missing_cats:
                global_errors.append(
                    f"species_plan.json missing categories: {', '.join(missing_cats)}"
                )
            for sp in plan.species:
                if sp.species_id in corpus_ids:
                    global_errors.append(
                        f"species_plan.json entry {sp.species_id!r} collides with corpus/ family_id"
                    )
                haystack = f"{sp.species_id} {sp.common_name} {sp.botanical_name} {sp.brief}"
                hits = find_banned_token_hits(haystack, banned_tokens)
                if hits:
                    global_errors.append(
                        f"species_plan.json entry {sp.species_id!r} hits held-out banned token(s): "
                        f"{', '.join(hits)}"
                    )
    elif not fragment or plan_path is not None:
        global_errors.append(f"missing species_plan.json: {eff_plan}")

    # 2. Load manifest
    if not eff_manifest.is_file():
        global_errors.append(f"manifest file not found: {eff_manifest}")
        return SynthValidationReport(
            manifest_path=str(eff_manifest),
            plan_path=str(eff_plan) if eff_plan.is_file() else None,
            synth_dir=str(eff_synth_dir),
            fragment=fragment,
            ok=False,
            plan_count=plan_count,
            global_errors=tuple(global_errors),
            elapsed_s=time.monotonic() - t0,
        )

    try:
        manifest = load_synth_manifest(eff_manifest)
    except (OSError, ValueError) as exc:
        global_errors.append(f"synth_corpus manifest schema error: {exc}")
        return SynthValidationReport(
            manifest_path=str(eff_manifest),
            plan_path=str(eff_plan) if eff_plan.is_file() else None,
            synth_dir=str(eff_synth_dir),
            fragment=fragment,
            ok=False,
            plan_count=plan_count,
            global_errors=tuple(global_errors),
            elapsed_s=time.monotonic() - t0,
        )

    has_filter = category is not None or batch is not None or bool(species_ids)
    if not fragment and not has_filter:
        global_errors.extend(_check_synth_filesystem_1to1(manifest, eff_synth_dir))

    selected = list(manifest.species)
    if category is not None:
        selected = [sp for sp in selected if sp.category == category]
    if batch is not None:
        selected = [sp for sp in selected if sp.batch == batch]
    if species_ids:
        wanted = set(species_ids)
        found = {sp.species_id for sp in selected}
        for missing_id in sorted(wanted - found):
            global_errors.append(f"requested species_id not found in manifest: {missing_id!r}")
        selected = [sp for sp in selected if sp.species_id in wanted]

    if not selected:
        if has_filter:
            global_errors.append("no matching synth_corpus species to validate")
        return SynthValidationReport(
            manifest_path=str(eff_manifest),
            plan_path=str(eff_plan) if eff_plan.is_file() else None,
            synth_dir=str(eff_synth_dir),
            fragment=fragment,
            ok=len(global_errors) == 0,
            plan_count=plan_count,
            global_errors=tuple(global_errors),
            species=(),
            elapsed_s=time.monotonic() - t0,
        )

    with CliWorkerPool(
        max_workers=max_workers,
        binary=cli_binary,
        default_budget=CORPUS_BUDGET,
        repo_root=root,
    ) as pool:
        paired = pool.map(
            lambda w, sp: _validate_single_species(
                w,
                sp,
                synth_dir=eff_synth_dir,
                latin_samples=latin_samples,
                banned_tokens=banned_tokens,
                corpus_ids=corpus_ids,
                plan_by_id=plan_by_id,
                heldout_refs=heldout_refs,
            ),
            selected,
        )

    results = [item[0] for item in paired]
    sig_items = [item[1] for item in paired if item[1] is not None]

    # 3. Pairwise deduplication inside synth_corpus (fragment + filtered peer sweeps)
    extra_peers: list[tuple[str, str, tuple[str, ...], set[tuple[str, str, str]]]] = []
    seen_peer_ids: set[str] = {sp.species_id for sp in selected}
    synth_root = eff_synth_dir.resolve()
    arch_dir_is_symlink = (eff_synth_dir / "archetypes").is_symlink()

    def _collect_peer(peer_entry: SynthSpeciesEntry) -> None:
        if peer_entry.species_id in seen_peer_ids or arch_dir_is_symlink:
            return
        raw_p = eff_synth_dir / peer_entry.path
        if raw_p.is_symlink():
            return
        resolved_p = raw_p.resolve()
        if not resolved_p.is_relative_to(synth_root) or not resolved_p.is_file():
            return
        try:
            psrc = resolved_p.read_text(encoding="utf-8")
            ptoks = normalize_rules_tokens(psrc)
        except (OSError, UnicodeDecodeError, RpSyntaxScanError):
            return
        seen_peer_ids.add(peer_entry.species_id)
        extra_peers.append(
            (peer_entry.species_id, _compute_text_sha256(psrc), ptoks, _trigram_set(ptoks))
        )

    if fragment:
        base_manifest_path = eff_synth_dir / "manifest.json"
        if base_manifest_path.is_file() and base_manifest_path.resolve() != eff_manifest:
            try:
                base_manifest = load_synth_manifest(base_manifest_path)
            except (OSError, ValueError):
                base_manifest = None
            if base_manifest is not None:
                for bsp in base_manifest.species:
                    _collect_peer(bsp)

    if has_filter:
        for osp in manifest.species:
            _collect_peer(osp)

    pair_errors_by_id: dict[str, list[str]] = {}
    n_sig = len(sig_items)
    for i in range(n_sig):
        lid, lsha, ltoks, lgrams = sig_items[i]
        for j in range(i + 1, n_sig):
            rid, rsha, rtoks, rgrams = sig_items[j]
            if lsha == rsha:
                msg = f"exact SHA-256 duplicate of synth_corpus species {rid!r}"
                pair_errors_by_id.setdefault(lid, []).append(msg)
                pair_errors_by_id.setdefault(rid, []).append(
                    f"exact SHA-256 duplicate of synth_corpus species {lid!r}"
                )
                continue
            jac = _jaccard(lgrams, rgrams)
            sm = difflib.SequenceMatcher(None, ltoks, rtoks, autojunk=False)
            if jac < PAIRWISE_SIMILARITY_MAX and sm.quick_ratio() < PAIRWISE_SIMILARITY_MAX:
                continue
            seq = sm.ratio()
            if max(jac, seq) >= PAIRWISE_SIMILARITY_MAX:
                pair_errors_by_id.setdefault(lid, []).append(
                    f"near-duplicate of synth_corpus species {rid!r} "
                    f"(jaccard={jac:.3f}, seq={seq:.3f} >= {PAIRWISE_SIMILARITY_MAX})"
                )
                pair_errors_by_id.setdefault(rid, []).append(
                    f"near-duplicate of synth_corpus species {lid!r} "
                    f"(jaccard={jac:.3f}, seq={seq:.3f} >= {PAIRWISE_SIMILARITY_MAX})"
                )

        for rid, rsha, rtoks, rgrams in extra_peers:
            if lsha == rsha:
                pair_errors_by_id.setdefault(lid, []).append(
                    f"exact SHA-256 duplicate of existing synth_corpus species {rid!r}"
                )
                continue
            jac = _jaccard(lgrams, rgrams)
            sm = difflib.SequenceMatcher(None, ltoks, rtoks, autojunk=False)
            if jac < PAIRWISE_SIMILARITY_MAX and sm.quick_ratio() < PAIRWISE_SIMILARITY_MAX:
                continue
            seq = sm.ratio()
            if max(jac, seq) >= PAIRWISE_SIMILARITY_MAX:
                pair_errors_by_id.setdefault(lid, []).append(
                    f"near-duplicate of existing synth_corpus species {rid!r} "
                    f"(jaccard={jac:.3f}, seq={seq:.3f} >= {PAIRWISE_SIMILARITY_MAX})"
                )

    final_results: list[SynthSpeciesValidationResult] = []
    for res in results:
        extra_errs = pair_errors_by_id.get(res.species_id)
        if extra_errs:
            merged_errs = (*res.errors, *extra_errs)
            final_results.append(
                SynthSpeciesValidationResult(
                    species_id=res.species_id,
                    category=res.category,
                    batch=res.batch,
                    path=res.path,
                    ok=False,
                    errors=merged_errs,
                    warnings=res.warnings,
                    line_count=res.line_count,
                    primitive_count=res.primitive_count,
                    height=res.height,
                    crown_width=res.crown_width,
                    aspect_ratio=res.aspect_ratio,
                    probes_run=res.probes_run,
                    probes_passed=res.probes_passed,
                )
            )
        else:
            final_results.append(res)

    ok = len(global_errors) == 0 and all(r.ok for r in final_results)
    return SynthValidationReport(
        manifest_path=str(eff_manifest),
        plan_path=str(eff_plan) if eff_plan.is_file() else None,
        synth_dir=str(eff_synth_dir),
        fragment=fragment,
        ok=ok,
        plan_count=plan_count,
        global_errors=tuple(global_errors),
        species=tuple(final_results),
        elapsed_s=time.monotonic() - t0,
    )


def merge_synth_fragments(
    fragment_paths: Sequence[Path],
    output_path: Path,
    *,
    append_to: Path | None = None,
    replace: bool = False,
) -> SynthCorpusManifest:
    """Merge batch/category fragments into a canonically sorted `synth_corpus/manifest.json`."""
    if not fragment_paths:
        raise ValueError("at least one fragment manifest path is required")

    by_id: dict[str, SynthSpeciesEntry] = {}
    origin_by_id: dict[str, Path] = {}

    if append_to is not None:
        base_path = Path(append_to).resolve()
        if not base_path.is_file():
            raise FileNotFoundError(f"append_to manifest not found: {base_path}")
        base_manifest = load_synth_manifest(base_path)
        for sp in base_manifest.species:
            by_id[sp.species_id] = sp
            origin_by_id[sp.species_id] = base_path

    for raw_path in fragment_paths:
        frag_path = Path(raw_path).resolve()
        frag = load_synth_manifest(frag_path)
        for sp in frag.species:
            if sp.species_id in by_id and not replace:
                raise ValueError(
                    f"duplicate species_id {sp.species_id!r} in {frag_path} "
                    f"(already defined in {origin_by_id[sp.species_id]})"
                )
            by_id[sp.species_id] = sp
            origin_by_id[sp.species_id] = frag_path

    ordered = sorted(
        by_id.values(),
        key=lambda s: (_CATEGORY_ORDER[s.category], s.batch, s.species_id),
    )
    merged = SynthCorpusManifest(schema_version=1, species=ordered)
    out_resolved = Path(output_path).resolve()
    out_resolved.parent.mkdir(parents=True, exist_ok=True)
    text = (
        json.dumps(
            merged.model_dump(mode="json"),
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    )
    out_resolved.write_text(text, encoding="utf-8", newline="\n")
    return merged


@dataclass(frozen=True, slots=True)
class SynthRenderResult:
    """Render outcome for one `synth_corpus/` species contact sheet."""

    species_id: str
    category: str
    batch: str
    common_name: str
    botanical_name: str
    ok: bool
    image_path: str | None = None
    foreground_pixels: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "species_id": self.species_id,
            "category": self.category,
            "batch": self.batch,
            "common_name": self.common_name,
            "botanical_name": self.botanical_name,
            "ok": self.ok,
            "image_path": self.image_path,
            "foreground_pixels": self.foreground_pixels,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class SynthGalleryReport:
    """Aggregate report returned by `render_synth_corpus_gallery`."""

    out_dir: str
    ok: bool
    species: tuple[SynthRenderResult, ...] = field(default_factory=tuple)
    category_sheets: tuple[str, ...] = field(default_factory=tuple)
    batch_sheets: tuple[str, ...] = field(default_factory=tuple)
    html_gallery: str | None = None
    elapsed_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "out_dir": self.out_dir,
            "ok": self.ok,
            "total": len(self.species),
            "passed": sum(1 for s in self.species if s.ok),
            "failed": sum(1 for s in self.species if not s.ok),
            "category_sheets": list(self.category_sheets),
            "batch_sheets": list(self.batch_sheets),
            "html_gallery": self.html_gallery,
            "elapsed_s": round(self.elapsed_s, 3),
            "species": [s.to_dict() for s in self.species],
        }


def _count_fg(png_bytes: bytes) -> int:
    with Image.open(io.BytesIO(png_bytes)) as img:
        gray = img.convert("L") if img.mode != "L" else img
        arr = np.asarray(gray)
    return int(np.count_nonzero(arr > 0))


def _render_one_species(
    worker: ViewerWorker,
    entry: SynthSpeciesEntry,
    *,
    synth_dir: Path,
    species_dir: Path,
    size: int,
) -> SynthRenderResult:
    synth_root = synth_dir.resolve()
    raw_rp = synth_dir / entry.path
    if (synth_dir / "archetypes").is_symlink() or raw_rp.is_symlink():
        return SynthRenderResult(
            species_id=entry.species_id,
            category=entry.category,
            batch=entry.batch,
            common_name=entry.common_name,
            botanical_name=entry.botanical_name,
            ok=False,
            error=f"archetype path must not traverse a symlink: {raw_rp}",
        )
    rp_path = raw_rp.resolve()
    if not rp_path.is_relative_to(synth_root):
        return SynthRenderResult(
            species_id=entry.species_id,
            category=entry.category,
            batch=entry.batch,
            common_name=entry.common_name,
            botanical_name=entry.botanical_name,
            ok=False,
            error=f"archetype path escaped synth_corpus/: {entry.path}",
        )
    if not rp_path.is_file():
        return SynthRenderResult(
            species_id=entry.species_id,
            category=entry.category,
            batch=entry.batch,
            common_name=entry.common_name,
            botanical_name=entry.botanical_name,
            ok=False,
            error=f"missing .rp file: {rp_path}",
        )

    source = rp_path.read_text(encoding="utf-8")
    out_png = species_dir / f"{entry.species_id}.png"
    try:
        load_resp, sheet_resp = worker.load_and_contact_sheet(
            source=source,
            base_dir=rp_path.parent,
            load_args=["--seed", str(entry.default_seed)],
            budget=CORPUS_BUDGET,
            inline_png=True,
            size=size,
            stats=False,
        )
        if not load_resp.ok:
            return SynthRenderResult(
                species_id=entry.species_id,
                category=entry.category,
                batch=entry.batch,
                common_name=entry.common_name,
                botanical_name=entry.botanical_name,
                ok=False,
                error=f"viewer load failed: {load_resp.stderr.strip()}",
            )
        if sheet_resp is None or not sheet_resp.ok or not sheet_resp.png_bytes:
            err = sheet_resp.stderr.strip() if sheet_resp else "contact-sheet missing response"
            return SynthRenderResult(
                species_id=entry.species_id,
                category=entry.category,
                batch=entry.batch,
                common_name=entry.common_name,
                botanical_name=entry.botanical_name,
                ok=False,
                error=f"contact-sheet failed: {err}",
            )

        out_png.write_bytes(sheet_resp.png_bytes)
        fg_pixels = 0
        sil_size = max(128, size // 2)
        for cam in _SILHOUETTE_CAMERAS:
            sil_resp = worker.silhouette(inline_png=True, size=sil_size, camera=cam)
            if sil_resp.ok and sil_resp.png_bytes:
                fg_pixels = _count_fg(sil_resp.png_bytes)
                if fg_pixels > 0:
                    break

        if fg_pixels <= 0:
            return SynthRenderResult(
                species_id=entry.species_id,
                category=entry.category,
                batch=entry.batch,
                common_name=entry.common_name,
                botanical_name=entry.botanical_name,
                ok=False,
                image_path=str(out_png),
                foreground_pixels=0,
                error="rendered mesh produced 0 foreground silhouette pixels",
            )

        return SynthRenderResult(
            species_id=entry.species_id,
            category=entry.category,
            batch=entry.batch,
            common_name=entry.common_name,
            botanical_name=entry.botanical_name,
            ok=True,
            image_path=str(out_png),
            foreground_pixels=fg_pixels,
        )
    except BridgeError as exc:
        return SynthRenderResult(
            species_id=entry.species_id,
            category=entry.category,
            batch=entry.batch,
            common_name=entry.common_name,
            botanical_name=entry.botanical_name,
            ok=False,
            error=f"viewer bridge error: {exc}",
        )


def _build_grid_sheet(
    title: str,
    items: Sequence[SynthRenderResult],
    out_path: Path,
    *,
    cols: int = 5,
    tile_size: int = 320,
) -> Path | None:
    valid = [item for item in items if item.image_path and Path(item.image_path).is_file()]
    if not valid:
        return None

    rows = max(1, (len(valid) + cols - 1) // cols)
    pad = 12
    header_h = 42
    label_h = 34
    cell_w = tile_size
    cell_h = tile_size + label_h
    canvas_w = pad + cols * (cell_w + pad)
    canvas_h = header_h + pad + rows * (cell_h + pad)

    sheet = Image.new("RGB", (canvas_w, canvas_h), (20, 24, 31))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    draw.text((pad, 14), title, fill=(237, 242, 247), font=font)

    for idx, item in enumerate(valid):
        r, c = divmod(idx, cols)
        x = pad + c * (cell_w + pad)
        y = header_h + pad + r * (cell_h + pad)
        assert item.image_path is not None
        with Image.open(item.image_path) as im:
            resized = im.convert("RGB").resize((cell_w, tile_size), Image.Resampling.LANCZOS)
        sheet.paste(resized, (x, y))
        draw.rectangle([x, y + tile_size, x + cell_w - 1, y + cell_h - 1], fill=(30, 36, 48))
        draw.text(
            (x + 8, y + tile_size + 5),
            item.common_name[:42],
            fill=(240, 244, 248),
            font=font,
        )
        draw.text(
            (x + 8, y + tile_size + 18),
            f"{item.species_id} ({item.botanical_name[:26]})",
            fill=(160, 174, 192),
            font=font,
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG")
    return out_path


def _write_synth_html_gallery(
    entries_by_id: dict[str, SynthSpeciesEntry],
    results: Sequence[SynthRenderResult],
    out_dir: Path,
) -> Path:
    present_cats = [c for c in CATEGORIES if any(r.category == c for r in results)]
    present_batches = sorted({r.batch for r in results})

    cat_buttons = "".join(
        f'<button class="pill" data-filter-cat="{html.escape(c)}">{html.escape(c)}</button>'
        for c in present_cats
    )
    batch_buttons = "".join(
        f'<button class="pill" data-filter-batch="{html.escape(b)}">{html.escape(b)}</button>'
        for b in present_batches
    )

    cards: list[str] = []
    for item in results:
        entry = entries_by_id.get(item.species_id)
        desc = html.escape(entry.description) if entry else ""
        feats = "".join(
            f'<span class="feat">{html.escape(f)}</span>'
            for f in (entry.features if entry else ())
        )
        rel_img = html.escape(f"species/{item.species_id}.png")
        status_cls = "ok" if item.ok else "err"
        search_blob = html.escape(
            f"{item.species_id} {item.common_name} {item.botanical_name} "
            f"{item.category} {item.batch}".lower()
        )
        if item.image_path:
            media_html = (
                f'<img src="{rel_img}" alt="{html.escape(item.common_name)}" loading="lazy">'
            )
        else:
            err_msg = html.escape(item.error or "render failed")
            media_html = f'<div class="render-err">Render failed: {err_msg}</div>'
        err_note = (
            f'<div class="err-note">{html.escape(item.error)}</div>'
            if (not item.ok and item.error and item.image_path)
            else ""
        )
        cards.append(
            f'<div class="card {status_cls}" '
            f'data-cat="{html.escape(item.category)}" '
            f'data-batch="{html.escape(item.batch)}" '
            f'data-search="{search_blob}">'
            f"{media_html}"
            f'<div class="meta"><strong>{html.escape(item.common_name)}</strong>'
            f'<span class="badge">{html.escape(item.batch)}</span></div>'
            f'<div class="sub"><em>{html.escape(item.botanical_name)}</em> &middot; '
            f'<code>{html.escape(item.species_id)}</code></div>'
            f'<div class="feats">{feats}</div>'
            f'<div class="desc">{desc}</div>'
            f"{err_note}"
            "</div>"
        )

    doc = (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>RubberPlant Synthetic Specimen Gallery ({len(results)} Species)</title>\n"
        "<style>\n"
        "body { font-family: system-ui, sans-serif; margin: 24px; background: #10141b; "
        "color: #edf2f7; }\n"
        "h1 { margin: 0 0 12px 0; font-size: 24px; }\n"
        ".controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; "
        "margin-bottom: 18px; }\n"
        "input[type=search] { padding: 7px 12px; border-radius: 6px; border: 1px solid #2d3748; "
        "background: #1a202c; color: #edf2f7; min-width: 240px; }\n"
        ".pill { padding: 5px 10px; border-radius: 999px; border: 1px solid #334155; "
        "background: #1e2430; color: #cbd5e1; cursor: pointer; font-size: 12px; }\n"
        ".pill.active { background: #2b6cb0; border-color: #63b3ed; color: #fff; }\n"
        ".grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(310px, 1fr)); "
        "gap: 16px; }\n"
        ".card { background: #1a202c; border: 1px solid #2d3748; border-radius: 10px; "
        "padding: 10px; transition: border-color 0.15s; }\n"
        ".card:hover { border-color: #63b3ed; }\n"
        ".card.err { border-color: #e53e3e; }\n"
        ".card.hidden { display: none; }\n"
        ".card img { width: 100%; height: auto; border-radius: 6px; display: block; "
        "cursor: zoom-in; }\n"
        ".render-err { padding: 24px 12px; border-radius: 6px; background: #2d161b; "
        "color: #feb2b2; font-size: 12px; }\n"
        ".err-note { margin-top: 6px; font-size: 11px; color: #feb2b2; }\n"
        ".meta { margin-top: 8px; display: flex; justify-content: space-between; "
        "align-items: center; gap: 8px; }\n"
        ".sub { margin-top: 2px; font-size: 12px; color: #94a3b8; }\n"
        ".sub code { color: #90cdf4; font-size: 11px; }\n"
        ".badge { font-size: 11px; padding: 2px 7px; border-radius: 4px; background: #2b6cb0; }\n"
        ".feats { margin-top: 6px; display: flex; flex-wrap: wrap; gap: 4px; }\n"
        ".feat { font-size: 10px; padding: 2px 6px; border-radius: 4px; background: #2d3748; "
        "color: #cbd5e1; }\n"
        ".desc { margin-top: 6px; font-size: 12px; color: #a0aec0; line-height: 1.4; }\n"
        "#lightbox { display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.88); "
        "align-items: center; justify-content: center; z-index: 999; cursor: zoom-out; }\n"
        "#lightbox.open { display: flex; }\n"
        "#lightbox img { max-width: 92vw; max-height: 92vh; border-radius: 8px; }\n"
        "</style>\n</head>\n<body>\n"
        f"<h1>RubberPlant Synthetic Specimen Gallery (<span id=\"shown\">{len(results)}</span> "
        f"/ {len(results)} train species)</h1>\n"
        '<div class="controls">'
        '<input id="q" type="search" placeholder="Filter by species, genus, category...">'
        '<button class="pill active" data-filter-cat="all">All categories</button>'
        f"{cat_buttons}"
        '<button class="pill active" data-filter-batch="all">All batches</button>'
        f"{batch_buttons}"
        "</div>\n"
        f'<div class="grid">{"".join(cards)}</div>\n'
        '<div id="lightbox"><img src="" alt=""></div>\n'
        "<script>\n"
        "let activeCat='all', activeBatch='all';\n"
        "const cards=[...document.querySelectorAll('.card')];\n"
        "const shown=document.getElementById('shown');\n"
        "const q=document.getElementById('q');\n"
        "function apply(){\n"
        "  const term=q.value.trim().toLowerCase();\n"
        "  let n=0;\n"
        "  for(const c of cards){\n"
        "    const ok=(activeCat==='all'||c.dataset.cat===activeCat)&&"
        "(activeBatch==='all'||c.dataset.batch===activeBatch)&&"
        "(!term||c.dataset.search.includes(term));\n"
        "    c.classList.toggle('hidden',!ok);\n"
        "    if(ok)n++;\n"
        "  }\n"
        "  shown.textContent=String(n);\n"
        "}\n"
        "const catBtns=[...document.querySelectorAll('[data-filter-cat]')];\n"
        "catBtns.forEach(b=>b.onclick=()=>{\n"
        "  catBtns.forEach(x=>x.classList.remove('active'));\n"
        "  b.classList.add('active'); activeCat=b.dataset.filterCat; apply();\n"
        "});\n"
        "const batchBtns=[...document.querySelectorAll('[data-filter-batch]')];\n"
        "batchBtns.forEach(b=>b.onclick=()=>{\n"
        "  batchBtns.forEach(x=>x.classList.remove('active'));\n"
        "  b.classList.add('active'); activeBatch=b.dataset.filterBatch; apply();\n"
        "});\n"
        "q.oninput=apply;\n"
        "const lb=document.getElementById('lightbox'), lbi=lb.querySelector('img');\n"
        "cards.forEach(c=>{const im=c.querySelector('img'); if(im) im.onclick=()=>{"
        "lbi.src=im.src; lb.classList.add('open');};});\n"
        "lb.onclick=()=>lb.classList.remove('open');\n"
        "</script>\n</body>\n</html>\n"
    )
    html_path = out_dir / "index.html"
    html_path.write_text(doc, encoding="utf-8", newline="\n")
    return html_path


def render_synth_corpus_gallery(
    manifest_path: Path | None,
    out_dir: Path,
    *,
    synth_dir: Path | None = None,
    fragment: bool = False,
    category: str | None = None,
    batch: str | None = None,
    species_ids: Sequence[str] | None = None,
    size: int = 512,
    max_workers: int = 4,
    montage: bool = True,
    viewer_binary: str | Path | None = None,
    repo_root: Path | None = None,
) -> SynthGalleryReport:
    """Render 2x2 contact sheets, montages, and an HTML gallery for `synth_corpus/`."""
    t0 = time.monotonic()
    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
    eff_manifest = (
        (root / "synth_corpus" / "manifest.json").resolve()
        if manifest_path is None
        else Path(manifest_path).resolve()
    )
    eff_synth_dir = (
        Path(synth_dir).resolve()
        if synth_dir is not None
        else ((root / "synth_corpus").resolve() if fragment else eff_manifest.parent)
    )
    out_resolved = Path(out_dir).resolve()
    species_dir = out_resolved / "species"
    species_dir.mkdir(parents=True, exist_ok=True)

    if size < 64:
        raise ValueError(f"contact-sheet size must be >= 64, got {size}")
    if not 1 <= max_workers <= 8:
        raise ValueError(f"max_workers must be in 1..8, got {max_workers}")

    manifest = load_synth_manifest(eff_manifest)
    selected = list(manifest.species)
    if category is not None:
        selected = [sp for sp in selected if sp.category == category]
    if batch is not None:
        selected = [sp for sp in selected if sp.batch == batch]
    if species_ids:
        wanted = set(species_ids)
        found = {sp.species_id for sp in selected}
        missing = sorted(wanted - found)
        if missing:
            raise ValueError(
                "requested species_id(s) not found in manifest: " + ", ".join(missing)
            )
        selected = [sp for sp in selected if sp.species_id in wanted]

    if not selected:
        raise ValueError("no matching synth_corpus species to render")

    with ViewerWorkerPool(
        max_workers=max_workers,
        binary=viewer_binary,
        default_budget=CORPUS_BUDGET,
        repo_root=root,
    ) as pool:
        results = pool.map(
            lambda w, sp: _render_one_species(
                w,
                sp,
                synth_dir=eff_synth_dir,
                species_dir=species_dir,
                size=size,
            ),
            selected,
        )

    cat_sheets: list[str] = []
    batch_sheets: list[str] = []
    html_gallery: str | None = None

    if montage:
        by_cat: dict[str, list[SynthRenderResult]] = {}
        by_batch: dict[str, list[SynthRenderResult]] = {}
        for res in results:
            by_cat.setdefault(res.category, []).append(res)
            by_batch.setdefault(res.batch, []).append(res)

        for cat in CATEGORIES:
            items = by_cat.get(cat)
            if not items:
                continue
            sheet = _build_grid_sheet(
                f"RubberPlant Synthetic Specimens — {cat} ({len(items)} species)",
                items,
                out_resolved / "categories" / f"{cat}.png",
                cols=5,
                tile_size=320,
            )
            if sheet is not None:
                cat_sheets.append(str(sheet))

        for bname, items in sorted(by_batch.items()):
            sheet = _build_grid_sheet(
                f"RubberPlant Synthetic Specimens — {bname} ({len(items)} species)",
                items,
                out_resolved / "batches" / f"{bname}.png",
                cols=5,
                tile_size=260,
            )
            if sheet is not None:
                batch_sheets.append(str(sheet))

        entries_by_id = {sp.species_id: sp for sp in manifest.species}
        html_gallery = str(_write_synth_html_gallery(entries_by_id, results, out_resolved))

    ok = all(r.ok for r in results)
    return SynthGalleryReport(
        out_dir=str(out_resolved),
        ok=ok,
        species=tuple(results),
        category_sheets=tuple(cat_sheets),
        batch_sheets=tuple(batch_sheets),
        html_gallery=html_gallery,
        elapsed_s=time.monotonic() - t0,
    )


__all__ = [
    "HELDOUT_SIMILARITY_MAX",
    "HELD_OUT_BANNED_TOKENS",
    "MAX_SYNTH_LINES",
    "MIN_PLAN_SPECIES",
    "MIN_PROBE_PASS_RATE",
    "MIN_SYNTH_LINES",
    "PAIRWISE_SIMILARITY_MAX",
    "SpeciesPlan",
    "SpeciesPlanEntry",
    "SynthCorpusManifest",
    "SynthGalleryReport",
    "SynthRenderResult",
    "SynthSpeciesEntry",
    "SynthSpeciesValidationResult",
    "SynthValidationReport",
    "load_species_plan",
    "load_synth_manifest",
    "merge_synth_fragments",
    "render_synth_corpus_gallery",
    "validate_synth_corpus",
]
