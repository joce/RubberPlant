"""Strictly `train`-only source inventory and internal `sft_dev` partitioning (BP.5 §5.1–§5.3).

Loads ONLY:
1. The 45 `train` families from `corpus/splits.v2.lock.json` + `corpus/manifest.json`
   (`origin = "corpus_train"`).
2. All landed `synth_corpus/` species from `synth_corpus/manifest.json`
   (`origin = "synth_corpus"`, asserting `split == "train"`).
3. The curated 3D botanical non-timed ABOP `examples/*.rp` subset
   (`origin = "abop_example"`, preserving `base_dir = "examples"` for `.s` includes).

NEVER loads `corpus/` `val` or `test` families, `benchmarks/v2/` starters, or 2D/abstract/timed
`examples/*.rp` files.
"""

from __future__ import annotations

import random
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ..bridge import find_repo_root
from ..corpus.let_params import RpSyntaxScanError, strip_comments_and_strings
from ..corpus.schema import load_manifest, load_split_lock, split_lock_filename
from ..corpus.synth_corpus import load_synth_manifest

SourceOrigin = Literal["corpus_train", "synth_corpus", "abop_example"]
ALLOWED_SOURCE_ORIGINS: frozenset[str] = frozenset({"corpus_train", "synth_corpus", "abop_example"})

# Explicit denylist for `examples/*.rp` (BP.5 §5.2):
# - 2D/3D abstract fractals and signal/cylinder demos explicitly named in §5.2
# - 2D planar bracketed/leaf examples (`ext_z == 0` or `ext_x == 0`)
# - Timed `at` continuous-time models
# - Files that collide with held-out val/test botanical subjects (e.g., Carex sedge)
# - Files with RP03xx warnings or huge default budgets (e.g. fig5-11b / fig1-37b)
EXCLUDED_ABOP_EXAMPLES: frozenset[str] = frozenset(
    {
        # Explicitly called out in BP.5 §5.2
        "dragon.rp",
        "hilbert-3d.rp",
        "koch-island.rp",
        "sierpinski.rp",
        "lsystem-1-7.rp",
        "fig1-30a.rp",
        "fig1-31a.rp",
        "fig4-11-cylinder.rp",
        # 2D planar plants & leaves (zero Z or X extent)
        "fig1-24a.rp",
        "fig1-24b.rp",
        "fig1-24c.rp",
        "fig1-24d.rp",
        "fig1-24e.rp",
        "fig1-24f.rp",
        "fig1-37b.rp",
        "fig3-9-dibotryoid.rp",
        "fig3-9-dibotryoid-figure.rp",
        "fig3-10-dibotryoid.rp",
        "fig3-10-dibotryoid-figure.rp",
        "fig5-8-rose-leaf.rp",
        "fig5-11b-compound-leaf.rp",
        "fig5-12a-compound-leaf.rp",
        "fig8-5a-elongating-leaf.rp",
        "fig8-5b-decreasing-leaf.rp",
        "organ-petiole-leaf.rp",
        "stochastic.rp",
        # Timed `at` models
        "fig6-3-anabaena.rp",
        "fig6-4-timed-branching.rp",
        "timed-flower-shoot.rp",
        # Held-out subject overlap (`carex` = val grass_tussock_sedge) or single-petal fragments
        "lsystem-4-1-carex.rp",
        "organ-iris-petal.rp",
        "organ-wavy-petal.rp",
    }
)

# Curated botanical metadata for 3D non-timed ABOP examples (filename -> (category, title, desc))
_ABOP_EXAMPLE_METADATA: dict[str, tuple[str, str, str]] = {
    "fig1-25-bush.rp": (
        "shrubs",
        "three-dimensional woody bush",
        "Compact 3D woody bush with multi-order branching stems and small leafy tips.",
    ),
    "fig1-26-plant.rp": (
        "flowers",
        "three-dimensional flowering herbaceous plant",
        "Upright 3D herbaceous plant with branching stems, leaves, and colorful terminal blossoms.",
    ),
    "fig2-6a.rp": (
        "broadleaf",
        "monopodial Honda branching tree (narrow crown)",
        "Monopodial 3D tree with a central leader trunk and regular spiraled lateral branches.",
    ),
    "fig2-6b.rp": (
        "broadleaf",
        "monopodial Honda branching tree (broad crown)",
        "Broad-crowned monopodial 3D tree with wide lateral limb angles and tapering tiers.",
    ),
    "fig2-6c.rp": (
        "broadleaf",
        "monopodial Honda branching tree (tiered boughs)",
        "Tiered monopodial 3D tree with balanced ascending lateral limbs along a straight stem.",
    ),
    "fig2-6d.rp": (
        "broadleaf",
        "monopodial Honda branching tree (steep upright)",
        "Slender upright monopodial 3D tree with steep ascending lateral shoots.",
    ),
    "fig2-7a.rp": (
        "broadleaf",
        "sympodial dichotomous branching tree (balanced)",
        "Sympodial 3D tree built from repeated asymmetric bifurcations that spread evenly in 3D.",
    ),
    "fig2-7b.rp": (
        "broadleaf",
        "sympodial dichotomous branching tree (wide fork)",
        "Spreading sympodial 3D tree with wider branch bifurcation angles.",
    ),
    "fig2-7c.rp": (
        "broadleaf",
        "sympodial dichotomous branching tree (swept limbs)",
        "Open-crowned sympodial 3D tree with swept lateral forks.",
    ),
    "fig2-7d.rp": (
        "broadleaf",
        "sympodial dichotomous branching tree (umbrella form)",
        "Low, broad umbrella-form sympodial 3D tree with strong lateral spread.",
    ),
    "fig2-8a.rp": (
        "broadleaf",
        "ternary branching tree with gentle tropism",
        "3D woody tree with whorled ternary branching, tapering widths, and downward tropism.",
    ),
    "fig2-8b.rp": (
        "broadleaf",
        "dense ternary branching tree with tropism",
        "Full-crowned 3D ternary-branching tree shaped by gravity tropism and gradual width taper.",
    ),
    "fig2-8c.rp": (
        "broadleaf",
        "sweeping ternary branching tree with strong tropism",
        "Tall 3D ternary-branching tree whose slender limbs arch strongly under tropism.",
    ),
    "fig2-8c-figure.rp": (
        "broadleaf",
        "arching ternary tree canopy with tropism",
        "Multi-tier 3D ternary tree with arching branches sculpted by downward tropism.",
    ),
    "fig2-8d.rp": (
        "broadleaf",
        "upward-reaching ternary tree with phototropism",
        "Upright 3D ternary-branching tree whose branches curve upward toward light.",
    ),
    "fig3-2-crocus.rp": (
        "flowers",
        "flowering crocus shoot",
        "Compact 3D crocus shoot with narrow basal leaves and cup-shaped surface petals.",
    ),
    "fig3-5-capsella.rp": (
        "flowers",
        "shepherd's purse flowering herb (Capsella)",
        "Upright flowering raceme with spiral basal leaves, lateral stems, and small blossoms.",
    ),
    "fig3-14-lychnis.rp": (
        "flowers",
        "rose campion flowering stalk (Lychnis)",
        "Branched 3D flowering stalk with opposite foliage and terminal floral heads.",
    ),
    "fig3-17-mycelis.rp": (
        "flowers",
        "wall lettuce inflorescence (Mycelis)",
        "Multi-branching herbaceous inflorescence with sequential lateral flowering sprays.",
    ),
    "mycelis-model3.rp": (
        "flowers",
        "branched flowering panicle herb",
        "Slender herbaceous flowering panicle with alternating lateral floral stalks.",
    ),
    "fig3-19-lilac.rp": (
        "shrubs",
        "flowering lilac inflorescence cluster",
        "3D woody lilac inflorescence bearing dense pyramidal panicles of small surface florets.",
    ),
    "fig4-1-sunflower.rp": (
        "flowers",
        "phyllotactic sunflower floret head",
        "3D sunflower capitulum with golden-angle spiral florets arranged across a dome.",
    ),
    "fig4-4-sunflower.rp": (
        "flowers",
        "domestic sunflower head with ray petals",
        "3D sunflower head combining golden-angle disk florets and a ring of surface ray petals.",
    ),
    "organ-berry-cluster.rp": (
        "fruiting_herbs",
        "fruiting berry cluster stem",
        "Branching 3D shoot carrying clusters of pinched generalized-cylinder berries.",
    ),
    "organ-branching-shoot.rp": (
        "shrubs",
        "tapered generalized-cylinder woody shoot",
        "Smoothly tapered 3D branching woody shoot constructed with generalized cylinders.",
    ),
    "organ-fern-pinna.rp": (
        "ferns",
        "arched compound fern pinna",
        "Curved 3D fern pinna with paired swept generalized-cylinder leaflets along a rachis.",
    ),
    "organ-flower-bud.rp": (
        "flowers",
        "sculpted generalized-cylinder flower bud",
        "3D flower bud on a short stalk with cupped generalized-cylinder sepals and petals.",
    ),
    "organ-grass-tuft.rp": (
        "grasses",
        "V-folded generalized-cylinder grass tuft",
        "Clump of arching 3D grass blades swept with V-folded generalized-cylinder cross-sections.",
    ),
    "organ-seed-pod.rp": (
        "fruiting_herbs",
        "beaded legume seed pod stem",
        "Arching 3D stem bearing pinched beaded generalized-cylinder legume seed pods.",
    ),
    "organ-tulip.rp": (
        "flowers",
        "six-petal cupped tulip blossom",
        "Upright 3D flowering stem topped by six cupped generalized-cylinder petals.",
    ),
    "query-crown-tree.rp": (
        "broadleaf",
        "crown-enveloped pruning tree",
        "3D branching tree pruned into a sculpted crown envelope using `?P` position queries.",
    ),
    "query-root-system.rp": (
        "roots",
        "subterranean environment-aware root system",
        "3D branching underground root network guided by `?P` spatial queries.",
    ),
    "query-weeping-tree.rp": (
        "weeping",
        "ground-aware weeping canopy tree",
        "3D weeping tree whose pendulous curtains halt above ground level via `?P`/`?H` queries.",
    ),
}

_TIMED_AT_RE = re.compile(r"\bat\b")
_TIMED_SETTING_RE = re.compile(r"\btime\s*=")
_THREE_D_OP_RE = re.compile(r"(?:[&^/\\$]|\bStartGC\b|\binclude\b)")

# Category prefix stripper for clean human titles from `corpus/` family_ids
_CATEGORY_PREFIXES = (
    "conifer_",
    "broadleaf_",
    "weeping_",
    "shrub_",
    "palm_",
    "fern_",
    "grass_",
    "flower_",
    "fruit_",
    "root_",
    "bonsai_",
    "desert_",
)


@dataclass(frozen=True, slots=True)
class SourceArchetype:
    """One verified `train`-only `.rp` topology eligible for synthetic dataset generation."""

    family_id: str
    origin: SourceOrigin
    category: str
    title: str
    description: str
    source_path: Path
    base_dir: str
    source_text: str
    default_seed: int = 0
    stochastic: bool = False
    botanical_name: str | None = None
    tags: tuple[str, ...] = ()
    features: tuple[str, ...] = ()
    tunable_params: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def bounds_list(self) -> list[dict[str, Any]]:
        """Serialize `tunable_params` into the `--bounds-json` format for `rubberplant mutate`."""
        out: list[dict[str, Any]] = []
        for name, spec in self.tunable_params.items():
            entry: dict[str, Any] = {
                "name": name,
                "min": float(spec["min"]),
                "max": float(spec["max"]),
                "default": float(spec["default"]),
                "scale": str(spec.get("scale", "linear")),
            }
            if isinstance(spec.get("description"), str) and spec["description"].strip():
                entry["description"] = spec["description"].strip()
            out.append(entry)
        return out


@dataclass(frozen=True, slots=True)
class SourceInventory:
    """Strictly `train`-only source catalog partitioned into disjoint `train` and `sft_dev`."""

    all_sources: tuple[SourceArchetype, ...]
    train_sources: tuple[SourceArchetype, ...]
    dev_sources: tuple[SourceArchetype, ...]
    corpus_train_count: int
    synth_corpus_count: int
    abop_example_count: int
    ablation_45_only: bool


def _read_lf_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def _title_from_family_id(family_id: str) -> str:
    slug = family_id
    for pref in _CATEGORY_PREFIXES:
        if slug.startswith(pref):
            slug = slug[len(pref) :]
            break
    return slug.replace("_", " ").strip() or family_id.replace("_", " ")


def is_eligible_abop_example(filename: str, source: str) -> bool:
    """Return True iff `examples/<filename>` is a 3D botanical non-timed `.rp` example."""
    if filename in EXCLUDED_ABOP_EXAMPLES:
        return False
    if not filename.endswith(".rp"):
        return False
    try:
        stripped = strip_comments_and_strings(source)
    except RpSyntaxScanError:
        return False
    if _TIMED_AT_RE.search(stripped) or _TIMED_SETTING_RE.search(stripped):
        return False
    return _THREE_D_OP_RE.search(stripped) is not None


def load_training_sources(
    repo_root: Path | None = None,
    *,
    ablation_45_only: bool = False,
    seed: int = 42,
) -> SourceInventory:
    """Load strictly `train`-only topologies and split ~5% into disjoint `sft_dev`."""
    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()

    # 1. `corpus_train`: ONLY locked `train` families (splits.v2.lock.json + manifest.json)
    corpus_dir = root / "corpus"
    corpus_manifest_path = corpus_dir / "manifest.json"
    if not corpus_manifest_path.is_file():
        raise FileNotFoundError(f"missing corpus manifest: {corpus_manifest_path}")
    corpus_manifest = load_manifest(corpus_manifest_path)

    split_lock_path = corpus_dir / split_lock_filename(corpus_manifest.split_version)
    if not split_lock_path.is_file():
        raise FileNotFoundError(f"missing corpus split lockfile: {split_lock_path}")
    split_lock = load_split_lock(split_lock_path)
    lock_errors = corpus_manifest.check_split_lock(split_lock)
    if lock_errors:
        raise ValueError(f"corpus split lockfile mismatch: {'; '.join(lock_errors)}")

    heldout_corpus_ids = {
        fid for fid, split_name in split_lock.splits.items() if split_name in ("val", "test")
    }

    corpus_sources: list[SourceArchetype] = []
    for fam in sorted(corpus_manifest.families, key=lambda f: f.family_id):
        locked_split = split_lock.splits.get(fam.family_id)
        if locked_split != "train" or fam.split != "train":
            continue
        rp_path = (corpus_dir / fam.path).resolve()
        if not rp_path.is_file():
            raise FileNotFoundError(f"missing corpus train archetype: {rp_path}")
        src_text = _read_lf_text(rp_path)
        tunable = {
            pname: {
                "name": pname,
                "min": spec.min,
                "max": spec.max,
                "default": spec.default,
                "scale": spec.scale,
                "description": spec.description,
            }
            for pname, spec in fam.tunable_params.items()
        }
        corpus_sources.append(
            SourceArchetype(
                family_id=fam.family_id,
                origin="corpus_train",
                category=fam.category,
                title=_title_from_family_id(fam.family_id),
                description=fam.description,
                source_path=rp_path,
                base_dir="examples",
                source_text=src_text,
                default_seed=fam.default_seed,
                stochastic=fam.stochastic,
                tags=tuple(fam.tags),
                features=tuple(fam.features),
                tunable_params=tunable,
            )
        )

    # 2. `synth_corpus`: all landed train-only species
    synth_sources: list[SourceArchetype] = []
    if not ablation_45_only:
        synth_dir = root / "synth_corpus"
        synth_manifest_path = synth_dir / "manifest.json"
        if synth_manifest_path.is_file():
            synth_manifest = load_synth_manifest(synth_manifest_path)
            for sp in sorted(synth_manifest.species, key=lambda s: s.species_id):
                if sp.split != "train":
                    raise ValueError(
                        f"synth_corpus species {sp.species_id!r} has non-train split {sp.split!r}"
                    )
                if sp.species_id in heldout_corpus_ids:
                    raise ValueError(
                        f"synth_corpus species {sp.species_id!r} collides with held-out corpus ID"
                    )
                rp_path = (synth_dir / sp.path).resolve()
                if not rp_path.is_file():
                    raise FileNotFoundError(f"missing synth_corpus archetype: {rp_path}")
                src_text = _read_lf_text(rp_path)
                tunable = {
                    pname: {
                        "name": pname,
                        "min": spec.min,
                        "max": spec.max,
                        "default": spec.default,
                        "scale": spec.scale,
                        "description": spec.description,
                    }
                    for pname, spec in sp.tunable_params.items()
                }
                synth_sources.append(
                    SourceArchetype(
                        family_id=sp.species_id,
                        origin="synth_corpus",
                        category=sp.category,
                        title=sp.common_name.lower(),
                        description=sp.description,
                        source_path=rp_path,
                        base_dir="examples",
                        source_text=src_text,
                        default_seed=sp.default_seed,
                        stochastic=sp.stochastic,
                        botanical_name=sp.botanical_name,
                        tags=tuple(sp.tags),
                        features=tuple(sp.features),
                        tunable_params=tunable,
                    )
                )

    # 3. `abop_example`: curated 3D botanical non-timed examples/*.rp (base_dir="examples")
    example_sources: list[SourceArchetype] = []
    if not ablation_45_only:
        examples_dir = root / "examples"
        if examples_dir.is_dir():
            for rp_path in sorted(examples_dir.glob("*.rp")):
                src_text = _read_lf_text(rp_path)
                if not is_eligible_abop_example(rp_path.name, src_text):
                    continue
                stem_slug = re.sub(r"[^a-z0-9]+", "_", rp_path.stem.lower()).strip("_")
                fid = f"example_{stem_slug}"
                meta = _ABOP_EXAMPLE_METADATA.get(rp_path.name)
                if meta is not None:
                    cat, title, desc = meta
                else:
                    cat = "broadleaf"
                    title = stem_slug.replace("_", " ")
                    desc = f"3D botanical L-system structure ({title})."
                example_sources.append(
                    SourceArchetype(
                        family_id=fid,
                        origin="abop_example",
                        category=cat,
                        title=title,
                        description=desc,
                        source_path=rp_path.resolve(),
                        base_dir="examples",
                        source_text=src_text,
                        default_seed=0,
                        stochastic=bool(
                            re.search(r"\bweight\b", strip_comments_and_strings(src_text))
                        ),
                        tags=(cat, "abop_example"),
                        features=(),
                        tunable_params={},
                    )
                )

    all_sources = tuple(corpus_sources + synth_sources + example_sources)
    train_sources, dev_sources = partition_train_sft_dev(
        corpus_sources=corpus_sources,
        synth_sources=synth_sources,
        example_sources=example_sources,
        seed=seed,
    )

    return SourceInventory(
        all_sources=all_sources,
        train_sources=train_sources,
        dev_sources=dev_sources,
        corpus_train_count=len(corpus_sources),
        synth_corpus_count=len(synth_sources),
        abop_example_count=len(example_sources),
        ablation_45_only=ablation_45_only,
    )


def _pick_stratified_holdout(
    items: Sequence[SourceArchetype],
    count: int,
    rng: random.Random,
) -> tuple[list[SourceArchetype], list[SourceArchetype]]:
    """Deterministically hold out `count` items, preferring distinct botanical categories."""
    if count <= 0 or len(items) <= 1:
        return list(items), []
    eff_count = min(count, len(items) - 1)
    shuffled = list(items)
    rng.shuffle(shuffled)

    picked: list[SourceArchetype] = []
    picked_ids: set[str] = set()
    used_cats: set[str] = set()

    # Pass 1: one per distinct category for broad morphological coverage in sft_dev
    for item in shuffled:
        if len(picked) >= eff_count:
            break
        if item.category not in used_cats:
            picked.append(item)
            picked_ids.add(item.family_id)
            used_cats.add(item.category)

    # Pass 2: fill remaining holdout slots if eff_count > distinct categories
    for item in shuffled:
        if len(picked) >= eff_count:
            break
        if item.family_id not in picked_ids:
            picked.append(item)
            picked_ids.add(item.family_id)

    train_kept = [it for it in items if it.family_id not in picked_ids]
    dev_held = sorted(picked, key=lambda x: x.family_id)
    return train_kept, dev_held


def partition_train_sft_dev(
    *,
    corpus_sources: Sequence[SourceArchetype],
    synth_sources: Sequence[SourceArchetype],
    example_sources: Sequence[SourceArchetype],
    seed: int = 42,
) -> tuple[tuple[SourceArchetype, ...], tuple[SourceArchetype, ...]]:
    """Hold out ~5–6.5% of `train` topologies into disjoint `sft_dev` (BP.5 §5.3).

    For the full pool (45 corpus_train + ~135-165 synth_corpus + ~30 examples):
    holds out 3 corpus_train families, ~9-10 synth_corpus species, and 1 abop_example,
    guaranteeing ZERO family_id overlap between `train` and `sft_dev`.
    """
    rng = random.Random(seed ^ 0x5F7D0001)

    corpus_dev_n = max(1, round(len(corpus_sources) * 0.065)) if len(corpus_sources) >= 2 else 0
    synth_dev_n = max(1, round(len(synth_sources) * 0.062)) if len(synth_sources) >= 2 else 0
    ex_dev_n = 1 if len(example_sources) >= 10 else 0

    c_train, c_dev = _pick_stratified_holdout(corpus_sources, corpus_dev_n, rng)
    s_train, s_dev = _pick_stratified_holdout(synth_sources, synth_dev_n, rng)
    e_train, e_dev = _pick_stratified_holdout(example_sources, ex_dev_n, rng)

    train_all = tuple(c_train + s_train + e_train)
    dev_all = tuple(c_dev + s_dev + e_dev)

    # Belt-and-suspenders disjointness invariant
    train_ids = {s.family_id for s in train_all}
    dev_ids = {s.family_id for s in dev_all}
    overlap = train_ids & dev_ids
    if overlap:  # pragma: no cover - defensive invariant
        raise AssertionError(f"train/sft_dev topology overlap: {sorted(overlap)}")

    return train_all, dev_all


__all__ = [
    "ALLOWED_SOURCE_ORIGINS",
    "EXCLUDED_ABOP_EXAMPLES",
    "SourceArchetype",
    "SourceInventory",
    "SourceOrigin",
    "is_eligible_abop_example",
    "load_training_sources",
    "partition_train_sft_dev",
]
