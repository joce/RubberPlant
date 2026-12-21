"""Deterministic parameter-box probe generation (all-min, all-max, midpoint, LHS)."""

from __future__ import annotations

import hashlib
import random
from collections.abc import Mapping
from dataclasses import dataclass

from .schema import FamilyEntry, TunableParamSpec


@dataclass(frozen=True, slots=True)
class BoxProbe:
    """One named parameter assignment inside a family's `[min, max]^d` hyperbox."""

    name: str
    values: dict[str, float]


def _family_probe_seed(family_id: str) -> int:
    digest = hashlib.sha256(family_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def generate_param_box_probes(
    entity_id: str,
    tunable_params: Mapping[str, TunableParamSpec],
    *,
    latin_samples: int = 5,
) -> list[BoxProbe]:
    """Generate deterministic boundary, midpoint, and Latin-hypercube probes in `[min, max]`."""
    if latin_samples < 0:
        raise ValueError(f"latin_samples must be >= 0, got {latin_samples}")

    param_names = sorted(tunable_params)
    probes: list[BoxProbe] = [
        BoxProbe(
            name="all_min",
            values={k: tunable_params[k].from_unit(0.0) for k in param_names},
        ),
        BoxProbe(
            name="all_max",
            values={k: tunable_params[k].from_unit(1.0) for k in param_names},
        ),
        BoxProbe(
            name="midpoint",
            values={k: tunable_params[k].from_unit(0.5) for k in param_names},
        ),
    ]

    if latin_samples == 0:
        return probes

    rng = random.Random(_family_probe_seed(entity_id))
    strata_by_param: dict[str, list[int]] = {}
    for name in param_names:
        strata = list(range(latin_samples))
        rng.shuffle(strata)
        strata_by_param[name] = strata

    for i in range(latin_samples):
        values: dict[str, float] = {}
        for name in param_names:
            stratum = strata_by_param[name][i]
            u = (stratum + rng.uniform(0.15, 0.85)) / latin_samples
            values[name] = tunable_params[name].from_unit(u)
        probes.append(BoxProbe(name=f"latin_{i}", values=values))

    return probes


def generate_box_probes(family: FamilyEntry, *, latin_samples: int = 5) -> list[BoxProbe]:
    """Generate deterministic boundary, midpoint, and Latin-hypercube probes in `[min, max]`."""
    return generate_param_box_probes(
        family.family_id,
        family.tunable_params,
        latin_samples=latin_samples,
    )


__all__ = [
    "BoxProbe",
    "generate_box_probes",
    "generate_param_box_probes",
]
