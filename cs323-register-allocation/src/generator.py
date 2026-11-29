"""Deterministic C kernel generator for the register-pressure experiment.

Research-integrity notes
------------------------
* ``target_pressure`` is a *generator parameter* (number of simultaneously live
  accumulators we ask for). It is **not** a measured machine-level pressure.
  Only ``pressure_check.py`` may produce ``measured_pressure``.
* All arithmetic is unsigned ``uint64_t`` (well defined modulo 2**64), all
  shifts are compile-time constants in 1..63, no division, no out-of-bounds
  access, no uninitialised reads -> no undefined behaviour.
* Inputs are read from memory at run time so nothing is constant folded.
* No ``volatile`` is used, so we do not fake memory traffic into "pressure".
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

FAMILIES = ("arithmetic", "branch")
LEVELS = ("low", "medium", "high")

# Odd 64-bit constants (mix multipliers / adders).
_CONSTS = [
    "0x9E3779B97F4A7C15ull", "0xBF58476D1CE4E5B9ull", "0x94D049BB133111EBull",
    "0xD6E8FEB86659FD93ull", "0xA0761D6478BD642Full", "0xE7037ED1A0B428DBull",
    "0x8EBC6AF09C88C6E3ull", "0x589965CC75374CC3ull", "0x1D8E4E27C47D124Full",
    "0xEB44ACCAB455D165ull", "0xC2B2AE3D27D4EB4Full", "0x165667B19E3779F9ull",
    "0x27D4EB2F165667C5ull", "0x85EBCA77C2B2AE63ull", "0x9E3779B185EBCA87ull",
    "0xC2B2AE3D27D4EB4Full", "0x165667B19E3779F9ull", "0xFF51AFD7ED558CCDull",
    "0xC4CEB9FE1A85EC53ull", "0x2545F4914F6CDD1Dull", "0x9E3779B97F4A7C15ull",
    "0xBF58476D1CE4E5B9ull", "0x94D049BB133111EBull", "0xD6E8FEB86659FD93ull",
    "0xA0761D6478BD642Full", "0xE7037ED1A0B428DBull", "0x8EBC6AF09C88C6E3ull",
    "0x589965CC75374CC3ull", "0x1D8E4E27C47D124Full", "0xEB44ACCAB455D165ull",
]

_ROTATIONS = [7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61, 3]

# NOTE: this header is *not* run through str.format(), because the C body would
# need brace escaping; placeholders are substituted with str.replace instead.
_HEADER = """/* CS323 register-allocation experiment — GENERATED FILE, do not edit.
 * family=@FAMILY@ level=@LEVEL@ target_pressure=@K@ seed=@SEED@
 * All arithmetic is unsigned 64-bit (mod 2**64); no UB; inputs come from memory.
 */
#include <stdint.h>
#include <stddef.h>

#if defined(__clang__) || defined(__GNUC__)
#define CS323_NOINLINE __attribute__((noinline))
#else
#define CS323_NOINLINE
#endif

static inline uint64_t cs323_rotl(uint64_t v, unsigned s)
{
    return (v << s) | (v >> (64u - s));
}

"""


def _render_header(family: str, level: str, k: int, seed: int) -> str:
    return (_HEADER
            .replace("@FAMILY@", family)
            .replace("@LEVEL@", level)
            .replace("@K@", str(k))
            .replace("@SEED@", str(seed)))


@dataclass(frozen=True)
class KernelSpec:
    case_id: str
    family: str
    level: str
    target_pressure: int
    seed: int
    source_text: str
    params: Dict[str, Any] = field(default_factory=dict)

    @property
    def source_sha256(self) -> str:
        return hashlib.sha256(self.source_text.encode("utf-8")).hexdigest()

    def manifest_row(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "family": self.family,
            "level": self.level,
            "target_pressure": self.target_pressure,
            "seed": self.seed,
            "source_sha256": self.source_sha256,
            "params_json": json.dumps(self.params, sort_keys=True),
        }


def make_case_id(family: str, level: str, seed: int) -> str:
    return f"{family}_{level}_s{seed}"


def _derived(k: int, seed: int, family: str) -> List[Dict[str, Any]]:
    """Deterministic per-accumulator constants and wiring from (seed, family, index).

    The seed changes *both* the constants and the dependency wiring, so seeds are
    genuine structural replicates rather than the same kernel with different
    magic numbers. ``dep`` selects which accumulator each update folds in; it is
    drawn from a seed-derived permutation restricted to *other* accumulators, so
    every value stays live across the loop back edge while the dependency graph
    (and therefore the latency chain) differs between seeds.
    """
    out = []
    for j in range(k):
        h = hashlib.sha256(f"{family}:{seed}:{j}".encode()).digest()
        c_mul = _CONSTS[(h[0] + j) % len(_CONSTS)]
        c_add = _CONSTS[(h[1] + 3 * j) % len(_CONSTS)]
        rot = _ROTATIONS[(h[2] + j) % len(_ROTATIONS)]
        init = _CONSTS[(h[3] + 5 * j) % len(_CONSTS)]
        init_idx = (h[4] + j) % 8
        if k > 1:
            # Spread the dependency over the whole ring so the chain length varies.
            offset = 1 + ((h[5] + j * 7) % (k - 1))
            dep = (j + offset) % k
        else:
            dep = j
        out.append({"mul": c_mul, "add": c_add, "rot": rot, "init": init,
                    "init_idx": init_idx, "dep": dep})
    return out


def _emit_arithmetic(k: int, seed: int, level: str) -> str:
    d = _derived(k, seed, "arithmetic")
    lines: List[str] = []
    lines.append(f'#define CS323_K {k}')
    lines.append(f'#define CS323_SEED {seed}u')
    lines.append("")
    lines.append("/* Loop body: every accumulator is live across the whole iteration and")
    lines.append(" * carried across the back edge, so K simultaneously live values exist")
    lines.append(" * at the loop header regardless of the target's register count. */")
    lines.append("CS323_NOINLINE uint64_t kernel(const uint64_t *input, size_t n)")
    lines.append("{")
    lines.append("    if (n < 8u) {")
    lines.append("        uint64_t e = 0;")
    lines.append("        for (size_t i = 0; i < n; ++i) e = cs323_rotl(e + input[i], 5);")
    lines.append("        return e;")
    lines.append("    }")
    for j, c in enumerate(d):
        lines.append(f"    uint64_t a{j} = input[{c['init_idx']}] ^ {c['init']};")
    lines.append("")
    lines.append("    for (size_t i = 8; i < n; ++i) {")
    lines.append("        const uint64_t x = input[i];")
    lines.append("        const uint64_t y = cs323_rotl(x + (uint64_t)i, 13) ^ 0x5DEECE66Dull;")
    for j, c in enumerate(d):
        src = f"a{j}"
        prev = f"a{c['dep']}" if k > 1 else f"a{j}"
        lines.append(
            f"        {src} = cs323_rotl({src} ^ y, {c['rot']}) * {c['mul']} + {prev} + {c['add']};"
        )
    lines.append("    }")
    lines.append("")
    lines.append("    /* Fold: every accumulator still contributes, so none is dead. */")
    lines.append("    uint64_t h = 0x243F6A8885A308D3ull ^ (uint64_t)n;")
    for j in range(k):
        lines.append(f"    h = (h ^ a{j}) * 0x100000001B3ull;")
        lines.append(f"    h = cs323_rotl(h, {_ROTATIONS[j % len(_ROTATIONS)]});")
    lines.append("    return h;")
    lines.append("}")
    return _render_header("arithmetic", level, k, seed) + "\n".join(lines) + "\n"


def _emit_branch(k: int, seed: int, level: str) -> str:
    d = _derived(k, seed, "branch")
    lines: List[str] = []
    lines.append(f'#define CS323_K {k}')
    lines.append(f'#define CS323_SEED {seed}u')
    lines.append("")
    lines.append("/* Every accumulator is updated on both sides of data-dependent branches,")
    lines.append(" * so the values stay live across control flow (no early merge/DCE). */")
    lines.append("CS323_NOINLINE uint64_t kernel(const uint64_t *input, size_t n)")
    lines.append("{")
    lines.append("    if (n < 8u) {")
    lines.append("        uint64_t e = 0;")
    lines.append("        for (size_t i = 0; i < n; ++i) e = cs323_rotl(e + input[i], 5);")
    lines.append("        return e;")
    lines.append("    }")
    for j, c in enumerate(d):
        lines.append(f"    uint64_t a{j} = input[{c['init_idx']}] + {c['init']};")
    lines.append("")
    lines.append("    for (size_t i = 8; i < n; ++i) {")
    lines.append("        const uint64_t x = input[i];")
    lines.append("        const uint64_t y = cs323_rotl(x ^ (uint64_t)i, 17);")
    lines.append("        if ((x & 1u) != 0u) {")
    for j, c in enumerate(d):
        prev = f"a{c['dep']}" if k > 1 else f"a{j}"
        lines.append(
            f"            a{j} = cs323_rotl(a{j} + y, {c['rot']}) ^ {c['mul']} ^ {prev};"
        )
    lines.append("        } else {")
    for j, c in enumerate(d):
        prev = f"a{(c['dep'] + 1) % k}" if k > 1 else f"a{j}"
        lines.append(
            f"            a{j} = (a{j} * {c['add']}) + y + {prev};"
        )
    lines.append("        }")
    lines.append("        if ((y & 0x8000000000000000ull) != 0ull) {")
    for j in range(0, k, 2):
        lines.append(f"            a{j} ^= y >> 3;")
    lines.append("        } else {")
    for j in range(1, k, 2):
        lines.append(f"            a{j} += y >> 5;")
    lines.append("        }")
    lines.append("    }")
    lines.append("")
    lines.append("    uint64_t h = 0x13198A2E03707344ull ^ (uint64_t)n;")
    for j in range(k):
        lines.append(f"    h ^= a{j};")
        lines.append(f"    h = cs323_rotl(h, {_ROTATIONS[j % len(_ROTATIONS)]});")
    lines.append("    return h;")
    lines.append("}")
    return _render_header("branch", level, k, seed) + "\n".join(lines) + "\n"


def generate(family: str, level: str, target_pressure: int, seed: int) -> KernelSpec:
    if family not in FAMILIES:
        raise ValueError(f"unknown family {family!r}")
    if level not in LEVELS:
        raise ValueError(f"unknown level {level!r}")
    if target_pressure < 1:
        raise ValueError("target_pressure must be >= 1")
    if seed < 0:
        raise ValueError("seed must be >= 0")
    if target_pressure > len(_CONSTS):
        raise ValueError(f"target_pressure above supported maximum {len(_CONSTS)}")

    if family == "arithmetic":
        text = _emit_arithmetic(target_pressure, seed, level)
    else:
        text = _emit_branch(target_pressure, seed, level)

    params = {
        "family": family,
        "level": level,
        "seed": seed,
        "target_pressure": target_pressure,
        "accumulators": target_pressure,
        "dependency_wiring": "seed-derived ring offset per accumulator",
        "generator_version": 1,
        "loads_per_iteration": 1,
        "note": "target_pressure is a generator parameter, not a measured value",
    }
    return KernelSpec(
        case_id=make_case_id(family, level, seed),
        family=family,
        level=level,
        target_pressure=target_pressure,
        seed=seed,
        source_text=text,
        params=params,
    )


def build_matrix(
    families: List[str],
    levels: List[str],
    level_pressure: Dict[str, int],
    seeds: List[int],
) -> List[KernelSpec]:
    specs: List[KernelSpec] = []
    for fam in families:
        for lvl in levels:
            for s in seeds:
                specs.append(generate(fam, lvl, int(level_pressure[lvl]), int(s)))
    return specs


MINIMAL_KERNEL = """/* Minimal hand-written kernel used by the smoke test / examples.
 * Same ABI as generated kernels; 6 independent live accumulators.
 */
#include <stdint.h>
#include <stddef.h>

#if defined(__clang__) || defined(__GNUC__)
#define CS323_NOINLINE __attribute__((noinline))
#else
#define CS323_NOINLINE
#endif

CS323_NOINLINE uint64_t kernel(const uint64_t *input, size_t n)
{
    if (n < 6u) return 0;
    uint64_t a0 = input[0] ^ 0x1111111111111111ull;
    uint64_t a1 = input[1] ^ 0x2222222222222222ull;
    uint64_t a2 = input[2] ^ 0x3333333333333333ull;
    uint64_t a3 = input[3] ^ 0x4444444444444444ull;
    uint64_t a4 = input[4] ^ 0x5555555555555555ull;
    uint64_t a5 = input[5] ^ 0x6666666666666666ull;
    for (size_t i = 6; i < n; ++i) {
        const uint64_t x = input[i];
        a0 = (a0 ^ x) * 0x9E3779B97F4A7C15ull + a1;
        a1 = (a1 ^ x) * 0xBF58476D1CE4E5B9ull + a2;
        a2 = (a2 ^ x) * 0x94D049BB133111EBull + a3;
        a3 = (a3 ^ x) * 0xD6E8FEB86659FD93ull + a4;
        a4 = (a4 ^ x) * 0xA0761D6478BD642Full + a5;
        a5 = (a5 ^ x) * 0xE7037ED1A0B428DBull + a0;
    }
    return a0 ^ a1 ^ (a2 << 1) ^ (a3 << 2) ^ (a4 << 3) ^ (a5 << 4);
}
"""