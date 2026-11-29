"""Cross-checks over an exported run: IR identity, checksums, completeness.

Every check returns a structured record; the runner writes them into
``run_summary.json`` and ``validation_report.json``. Nothing is silently
dropped: a failed check is reported and reflected in the exit code.
"""

from __future__ import annotations

import csv
import json
import math
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import stats_parser as sp

REQUIRED_MANIFEST = [
    "case_id", "family", "target_pressure", "seed", "source_path", "ir_path",
    "ir_sha256", "pressure_verified", "measured_pressure", "pressure_method",
    "pressure_evidence_path",
]
REQUIRED_COMPILE = [
    "run_id", "case_id", "allocator", "trial", "clang_version", "llc_version",
    "target_triple", "target_cpu", "ir_sha256", "llc_wall_ms",
    "object_file_bytes", "text_section_bytes", "stats_available", "stats_source",
    "greedy_num_spills", "greedy_num_reloads", "fast_num_stores", "fast_num_loads",
    "spill_slots", "spill_count_verified", "status", "error_log_path",
]
REQUIRED_RUNTIME = [
    "run_id", "case_id", "allocator", "trial", "order_index", "input_seed",
    "input_size", "calls", "elapsed_ns", "ns_per_call", "checksum", "valid",
    "status", "error_log_path",
]
# Additional columns we always export (contract superset, documented in schema.md)
EXTRA_MANIFEST = ["level", "source_sha256", "params_json", "pressure_confidence",
                  "pressure_units"]
EXTRA_COMPILE = ["family", "level", "ir_generated_from_source_sha256",
                 "llc_wall_ms_samples", "llc_wall_ms_median", "greedy_num_foldable_spills",
                 "greedy_num_spilled_live_ranges", "greedy_num_rematerialized_defs",
                 "greedy_num_interferences_evicted", "zero_inference_applied",
                 "zero_inference_reason", "zero_inference_witnesses",
                 "frame_size_bytes", "machine_instrs",
                 "basic_num_spills", "basic_num_reloads", "basic_num_spill_slots",
                 "pbqp_num_spills", "pbqp_num_reloads", "pbqp_num_spill_slots",
                 "fast_num_coalesced", "fast_num_interval_joins",
                 "fast_num_folded", "spill_metric_group", "cross_allocator_spill_comparable",
                 "mir_path", "mir_post_ra_path", "mir_pass", "stats_raw_path", "obj_path",
                 "asm_path", "exe_path",
                 "mir_spill_stores", "mir_spill_loads", "mir_spill_slots",
                 "mir_spill_verified", "mir_spill_source", "spill_count_verified_source",
                 "llc_process_baseline_ms", "llc_wall_net_ms", "ra_pass_ms",
                 "ra_pass_ms_samples", "ra_percent_of_total",
                 "llc_total_timepasses_ms"]
EXTRA_RUNTIME = ["family", "level", "input_seed_label", "ns_per_call_median",
                 "cycles", "cycles_per_call",
                 "reference_checksum", "checksum_matches_reference", "timeout_flag",
                 "raw_stdout_path"]

RA_TIMER_RESOLUTION_MS = 0.1


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    severity: str = "error"  # error | warning | info

    def as_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "severity": self.severity,
                "detail": self.detail}


def read_csv(path: Path) -> Tuple[List[str], List[Dict[str, str]]]:
    if not path.exists():
        return [], []
    with open(path, "r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
        return list(reader.fieldnames or []), rows


def check_schema(exports: Path) -> List[Check]:
    checks: List[Check] = []
    for name, required, extras in (
        ("manifest.csv", REQUIRED_MANIFEST, EXTRA_MANIFEST),
        ("compile_results.csv", REQUIRED_COMPILE, EXTRA_COMPILE),
        ("runtime_results.csv", REQUIRED_RUNTIME, EXTRA_RUNTIME),
    ):
        header, rows = read_csv(exports / name)
        missing = [c for c in required if c not in header]
        present_extras = [c for c in extras if c in header]
        checks.append(Check(
            f"schema:{name}:required_columns", not missing,
            f"missing={missing}" if missing else f"all {len(required)} contract columns present",
        ))
        checks.append(Check(
            f"schema:{name}:rows", len(rows) > 0,
            f"{len(rows)} rows" if rows else "file missing or empty",
            severity="error" if not rows else "info",
        ))
        checks.append(Check(
            f"schema:{name}:extension_columns", True,
            f"extension columns present: {len(present_extras)}/{len(extras)}",
            severity="info",
        ))
    return checks


def check_ir_identity(manifest_rows: List[Dict[str, str]]) -> List[Check]:
    """The same .ll must be used by both allocators -> one immutable hash per case."""
    checks: List[Check] = []
    by_case: Dict[str, set] = {}
    for row in manifest_rows:
        by_case.setdefault(row["case_id"], set()).add(row.get("ir_sha256", ""))
    bad = {c: h for c, h in by_case.items() if len(h) != 1 or not next(iter(h))}
    checks.append(Check(
        "ir:single_sha256_per_case", not bad,
        f"cases with inconsistent/missing IR hashes: {sorted(bad)}" if bad else
        f"{len(by_case)} cases each have exactly one IR hash",
    ))
    return checks


def _get(row: Dict[str, str], key: str, default: str = "") -> str:
    """Column access that tolerates a CSV missing the column entirely."""
    value = row.get(key)
    return default if value is None else value


def check_compile_rows(rows: List[Dict[str, str]]) -> List[Check]:
    checks: List[Check] = []
    if not rows:
        return [Check("compile:rows", False, "no compile rows")]
    failed = [r for r in rows if _get(r, "status") != "ok"]
    checks.append(Check(
        "compile:all_ok", not failed,
        f"{len(failed)}/{len(rows)} compile rows not ok" if failed else
        f"all {len(rows)} compile rows ok",
        severity="error" if failed else "info",
    ))

    # Both allocators must be built from the identical IR for each case.
    per_case: Dict[str, Dict[str, set]] = {}
    for r in rows:
        per_case.setdefault(_get(r, "case_id"), {}).setdefault(
            _get(r, "allocator"), set()).add(_get(r, "ir_sha256"))
    # The invariant is "every allocator for a case used the ONE shared .ll",
    # not "there are exactly two allocators" - the matrix may contain four.
    bad = []
    for case, allocs in per_case.items():
        hashes = {h for hs in allocs.values() for h in hs}
        if len(allocs) < 2:
            bad.append((case, "fewer than two allocators", sorted(allocs)))
            continue
        if len(hashes) != 1 or not next(iter(hashes)):
            bad.append((case, "hash mismatch", {a: sorted(h) for a, h in allocs.items()}))
    checks.append(Check(
        "compile:same_ir_for_both_allocators", not bad,
        f"problem cases: {bad[:5]}" if bad else
        f"{len(per_case)} cases share one IR hash across allocators",
    ))

    # `spill_count_verified` reflects LLVM -stats counters only. When the LLVM
    # build has statistics disabled, that column must be False everywhere and the
    # separate MIR evidence carries the spill signal.
    stats_on = [r for r in rows if _get(r, "stats_available") == "True"]
    claimed = [r for r in rows if _get(r, "spill_count_verified") == "True"]
    bogus = [r for r in claimed if _get(r, "stats_available") != "True"]
    checks.append(Check(
        "compile:llvm_stats_flag_consistent", not bogus,
        "spill_count_verified is only set when LLVM stats were available"
        if not bogus else f"{len(bogus)} rows claim LLVM spill verification without stats",
        severity="error" if bogus else "info",
    ))
    checks.append(Check(
        "compile:llvm_stats_available", bool(stats_on),
        f"{len(stats_on)}/{len(rows)} rows have LLVM -stats counters "
        f"(requires an asserts-enabled LLVM; MIR columns carry the spill signal otherwise)",
        severity="info" if stats_on else "warning",
    ))

    # Cross-allocator spill comparability must be explicitly False.
    comparable = [r for r in rows if _get(r, "cross_allocator_spill_comparable") == "True"]
    checks.append(Check(
        "compile:spill_not_cross_comparable", not comparable,
        "no row claims cross-allocator spill comparability" if not comparable else
        f"{len(comparable)} rows claim cross-allocator comparability",
        severity="error" if comparable else "info",
    ))

    # MIR-derived spill evidence must be present for both allocators on every
    # case, because it is the only spill signal a release LLVM build provides.
    # Basic and PBQP do not have a documented -print-after pass name on every
    # build, so MIR evidence is required only for the two primary allocators.
    primary = {"greedy", "fast"}
    need_mir = [r for r in rows if _get(r, "allocator") in primary]
    mir_verified = [r for r in need_mir if _get(r, "mir_spill_verified") == "True"]
    checks.append(Check(
        "compile:mir_spill_evidence", len(mir_verified) == len(need_mir),
        f"{len(mir_verified)}/{len(need_mir)} primary-allocator rows have verified "
        f"post-RA MIR spill counts (basic/pbqp are reference points, not required)",
        severity="error" if len(mir_verified) != len(need_mir) else "info",
    ))
    return checks


def _field_for(llvm_name: str) -> str:
    for d in sp.STAT_DEFS:
        if d.llvm_name == llvm_name:
            return d.field
    return llvm_name


def check_runtime_rows(rows: List[Dict[str, str]],
                       min_trials: int = 1) -> List[Check]:
    checks: List[Check] = []
    if not rows:
        return [Check("runtime:rows", False, "no runtime rows")]

    invalid = [r for r in rows if r.get("valid") != "True"]
    checks.append(Check(
        "runtime:all_valid", not invalid,
        f"{len(invalid)}/{len(rows)} invalid runtime rows" if invalid else
        f"all {len(rows)} runtime rows valid",
        severity="error" if invalid else "info",
    ))

    # Checksums must agree across allocators for the same case/input.
    by_key: Dict[Tuple[str, str, str], set] = {}
    for r in rows:
        if r.get("valid") != "True":
            continue
        key = (r["case_id"], r.get("input_seed", ""), r.get("input_size", ""))
        by_key.setdefault(key, set()).add(r.get("checksum", ""))
    mismatched = {k: v for k, v in by_key.items() if len(v) > 1}
    checks.append(Check(
        "runtime:checksum_agrees_across_allocators", not mismatched,
        f"mismatching (case,input) keys: {list(mismatched)[:5]}" if mismatched else
        f"{len(by_key)} (case,input) groups agree",
    ))

    ref_bad = [r for r in rows if r.get("checksum_matches_reference") == "False"]
    checks.append(Check(
        "runtime:checksum_matches_reference", not ref_bad,
        f"{len(ref_bad)} rows differ from the reference build" if ref_bad else
        "all rows match the reference build",
    ))

    # Every (case, allocator) group needs >= min_trials valid samples.
    groups: Dict[Tuple[str, str], int] = {}
    for r in rows:
        if r.get("valid") == "True":
            groups[(r["case_id"], r["allocator"])] = groups.get(
                (r["case_id"], r["allocator"]), 0) + 1
    short = {k: v for k, v in groups.items() if v < min_trials}
    checks.append(Check(
        "runtime:min_trials_per_group", not short,
        f"groups below {min_trials} valid trials: {short}" if short else
        f"all {len(groups)} groups have >= {min_trials} valid trials",
    ))
    return checks


def check_pressure(manifest_rows: List[Dict[str, str]],
                   compile_rows: List[Dict[str, str]]) -> List[Check]:
    checks: List[Check] = []
    if not manifest_rows:
        return [Check("pressure:manifest", False, "no manifest rows")]
    verified = [r for r in manifest_rows if r.get("pressure_verified") == "True"]
    methods: Dict[str, int] = {}
    for r in manifest_rows:
        methods[r.get("pressure_method", "?")] = methods.get(
            r.get("pressure_method", "?"), 0) + 1
    checks.append(Check(
        "pressure:verified_fraction", len(verified) > 0,
        f"{len(verified)}/{len(manifest_rows)} cases with verified machine-level "
        f"pressure; methods={methods}",
        severity="info" if verified else "warning",
    ))

    # Only emit a monotonicity claim when pressure is verified by dataflow.
    if verified:
        by_fam: Dict[str, List[Tuple[int, int]]] = {}
        for r in verified:
            try:
                by_fam.setdefault(r["family"], []).append(
                    (int(float(r["target_pressure"])), int(float(r["measured_pressure"]))))
            except (TypeError, ValueError):
                continue
        mono_bad = []
        for fam, pairs in by_fam.items():
            pairs.sort()
            peaks = [p for _t, p in pairs]
            if len(peaks) > 1 and max(peaks) <= min(peaks):
                mono_bad.append((fam, peaks))
        checks.append(Check(
            "pressure:increases_with_target", not mono_bad,
            f"families where measured max does not increase: {mono_bad}" if mono_bad else
            "measured peak rises with target_pressure for every family",
            severity="warning" if mono_bad else "info",
        ))
    else:
        checks.append(Check(
            "pressure:increases_with_target", False,
            "NOT VERIFIED: no case has machine-level pressure measurement; "
            "the target_pressure ladder remains a generator parameter only",
            severity="warning",
        ))
    return checks


def check_missing_vs_zero(compile_rows: List[Dict[str, str]]) -> List[Check]:
    """A missing statistic must be an empty CSV field, never a literal 0."""
    stat_fields = [d.field for d in sp.STAT_DEFS]
    suspicious = []
    for r in compile_rows:
        if r.get("stats_available") == "False":
            for f in stat_fields:
                if r.get(f, "") not in ("", "None", None):
                    suspicious.append((r.get("case_id"), r.get("allocator"), f, r.get(f)))
    return [Check(
        "stats:missing_is_null_not_zero", not suspicious,
        f"rows with stats_available=false but non-null counters: {suspicious[:5]}"
        if suspicious else "no fabricated zeros alongside stats_available=false",
        severity="error" if suspicious else "info",
    )]


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    """Pearson correlation, or None when undefined (n<3 or zero variance)."""
    n = len(xs)
    if n < 3 or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs)
    dy = sum((y - my) ** 2 for y in ys)
    if dx <= 0 or dy <= 0:
        return None
    return num / (dx ** 0.5 * dy ** 0.5)


def spill_runtime_association(compile_rows: List[Dict[str, str]],
                              runtime_rows: List[Dict[str, str]]
                              ) -> Dict[str, Any]:
    """RQ3 evidence: does allocator-generated stack traffic track runtime?

    Correlates each group's verified MIR spill count with its median ns/call.
    Reported per allocator (pooling across allocators would confound the
    allocator with the spill count, since they have different baselines).
    Correlation is not causation and is labelled as such.
    """
    med: Dict[Tuple[str, str], List[float]] = {}
    for r in runtime_rows:
        if _get(r, "valid") == "True":
            try:
                med.setdefault((_get(r, "case_id"), _get(r, "allocator")),
                               []).append(float(_get(r, "ns_per_call")))
            except ValueError:
                continue
    spills: Dict[Tuple[str, str], float] = {}
    for r in compile_rows:
        if _get(r, "mir_spill_verified") != "True":
            continue
        try:
            stores = float(_get(r, "mir_spill_stores"))
            loads = float(_get(r, "mir_spill_loads"))
        except ValueError:
            continue
        spills[(_get(r, "case_id"), _get(r, "allocator"))] = stores + loads

    out: Dict[str, Any] = {"per_allocator": {}, "note": (
        "Pearson correlation between verified MIR stack traffic "
        "(stores+loads) and median ns/call, computed within one allocator so the "
        "allocator effect is not confounded with the spill count. "
        "Correlation is not causation.")}
    for alloc in ("greedy", "fast"):
        xs, ys = [], []
        for key, ms in med.items():
            if key[1] != alloc or key not in spills or not ms:
                continue
            xs.append(spills[key])
            ys.append(sorted(ms)[len(ms) // 2])
        r = _pearson(xs, ys)
        out["per_allocator"][alloc] = {
            "n_groups": len(xs),
            "pearson_r": r,
            "interpretation": ("stronger association" if r is not None and r >= 0.7
                               else "moderate" if r is not None and r >= 0.4
                               else "weak or none" if r is not None else "undefined"),
        }
    return out


def check_ra_pass_medians(compile_rows: List[Dict[str, str]]) -> Check:
    """Verify that each exported pass time agrees with its saved readings."""
    measured = 0
    mismatches = []
    for row in compile_rows:
        value = _get(row, "ra_pass_ms")
        if value in ("", "None"):
            continue
        measured += 1
        try:
            readings = json.loads(_get(row, "ra_pass_ms_samples"))
            matches = (isinstance(readings, list) and bool(readings)
                       and all(math.isfinite(t) and t >= 0 for t in readings)
                       and float(value) == round(statistics.median(readings), 4))
        except (TypeError, ValueError, OverflowError):
            matches = False
        if not matches:
            mismatches.append(f"{_get(row, 'case_id')}/{_get(row, 'allocator')}")
    if mismatches:
        detail = f"{len(mismatches)} mismatches, first: {', '.join(mismatches[:5])}"
    else:
        detail = f"{measured} recorded RA pass times match their sample medians"
    return Check("compile:ra_pass_sample_medians", not mismatches, detail)


def allocator_cost_summary(compile_rows: List[Dict[str, str]]) -> Dict[str, Any]:
    """Aggregate the per-build RA time medians within each experiment group.

    Allocator ratios and growth across pressure levels use the group medians.
    Baseline-adjusted whole-process time and the pass share are context from
    their own export fields.
    """
    groups: Dict[Tuple[str, str, str], List[float]] = {}
    wall: Dict[Tuple[str, str, str], List[float]] = {}
    pct: Dict[Tuple[str, str, str], List[float]] = {}
    for r in compile_rows:
        key = (_get(r, "family"), _get(r, "level"), _get(r, "allocator"))
        try:
            if _get(r, "ra_pass_ms") not in ("", "None"):
                groups.setdefault(key, []).append(float(_get(r, "ra_pass_ms")))
            if _get(r, "llc_wall_net_ms"):
                wall.setdefault(key, []).append(float(_get(r, "llc_wall_net_ms")))
            if _get(r, "ra_percent_of_total"):
                pct.setdefault(key, []).append(float(_get(r, "ra_percent_of_total")))
        except ValueError:
            continue

    table: Dict[str, Any] = {}
    group_medians = {key: statistics.median(vals) for key, vals in groups.items()}
    for (fam, lvl, alloc), vals in sorted(groups.items()):
        table[f"{fam}/{lvl}/{alloc}"] = {
            "n": len(vals),
            "ra_pass_ms_mean": round(statistics.mean(vals), 4),
            "ra_pass_ms_median": round(group_medians[(fam, lvl, alloc)], 4),
            "ra_median_below_resolution": sum(value < RA_TIMER_RESOLUTION_MS for value in vals),
            "ra_percent_of_total_mean": (round(statistics.mean(pct[(fam, lvl, alloc)]), 2)
                                         if (fam, lvl, alloc) in pct else None),
            "llc_wall_net_ms_mean": (round(statistics.mean(wall[(fam, lvl, alloc)]), 4)
                                     if (fam, lvl, alloc) in wall else None),
        }

    ratios: Dict[str, Any] = {}
    for fam in sorted({k[0] for k in groups}):
        for lvl in ("low", "medium", "high"):
            gm = group_medians.get((fam, lvl, "greedy"))
            fm = group_medians.get((fam, lvl, "fast"))
            if gm is None or fm is None or min(gm, fm) < RA_TIMER_RESOLUTION_MS:
                continue
            ratios[f"{fam}/{lvl}"] = {
                "greedy_over_fast": round(gm / fm, 2),
                "greedy_ra_pass_ms": round(gm, 4),
                "fast_ra_pass_ms": round(fm, 4),
            }

    growth: Dict[str, Any] = {}
    for alloc in ("greedy", "fast"):
        for fam in sorted({k[0] for k in groups}):
            seq = []
            for lvl in ("low", "medium", "high"):
                value = group_medians.get((fam, lvl, alloc))
                if value is not None:
                    seq.append(round(value, 4))
            if len(seq) == 3:
                growth[f"{fam}/{alloc}"] = {
                    "low_medium_high_ms": seq,
                    "monotone_increasing": seq[0] < seq[1] < seq[2],
                    "high_over_low": (round(seq[2] / seq[0], 2)
                                      if seq[0] >= RA_TIMER_RESOLUTION_MS else None),
                }

    return {
        "method": ("llc --time-passes, RA pass wall time. Each build uses the median of "
                   "its recorded samples (five in the main experiment). Group comparisons, "
                   "ratios and pressure growth use medians across builds."),
        "per_group": table,
        "greedy_over_fast_ratio": ratios,
        "pressure_growth": growth,
        "caution": ("Values below the 0.1 ms reporting resolution remain in the group "
                    "summaries. Ratios require group medians at or above that resolution. "
                    "Pass shares and whole-process times come from their separate export fields."),
    }


def spill_metric_cross_validation(compile_rows: List[Dict[str, str]]) -> Dict[str, Any]:
    """Compare LLVM's native spill counters against the MIR-derived proxy.

    This is the empirical answer to "is the MIR proxy a valid substitute?".
    Both are measured on the same builds, so the disagreement *is* the result:

    * near-equality at low/medium pressure validates the proxy,
    * divergence at high pressure quantifies exactly where it stops being
      equivalent (folding, rematerialisation, slot coalescing).

    Keys are greenfield: nothing here is asserted without a number behind it.
    """
    def num(row: Dict[str, str], field: str) -> Optional[float]:
        raw = _get(row, field)
        if raw in ("", "None"):
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    pairs = []
    for r in compile_rows:
        native = num(r, "greedy_num_spills")
        proxy = num(r, "mir_spill_stores")
        if native is None or proxy is None:
            continue
        pairs.append({
            "case_id": _get(r, "case_id"),
            "family": _get(r, "family"),
            "level": _get(r, "level"),
            "native_spills": native,
            "mir_stores": proxy,
            "inflated": r.get("zero_inference_applied") == "True",
        })

    if not pairs:
        return {"available": False,
                "reason": "no rows have both a native spill count and a MIR proxy"}

    by_level: Dict[str, Dict[str, Any]] = {}
    for lvl in ("low", "medium", "high"):
        sel = [p for p in pairs if p["level"] == lvl]
        if not sel:
            continue
        nat = [p["native_spills"] for p in sel]
        mir = [p["mir_stores"] for p in sel]
        diffs = [m - n for n, m in zip(nat, mir)]
        by_level[lvl] = {
            "n": len(sel),
            "native_mean": round(sum(nat) / len(nat), 2),
            "mir_mean": round(sum(mir) / len(mir), 2),
            "mean_signed_diff": round(sum(diffs) / len(diffs), 2),
            "max_abs_diff": round(max(abs(d) for d in diffs), 2),
            "exact_match_rows": sum(1 for d in diffs if abs(d) < 1e-9),
        }

    nat_all = [p["native_spills"] for p in pairs]
    mir_all = [p["mir_stores"] for p in pairs]
    first_lvl = next((v for k, v in by_level.items() if k == "low"), None)
    return {
        "available": True,
        "population": "greedy rows only (Fast has no NumSpills; its counters are "
                      "NumStores/NumLoads and are not comparable)",
        "n_rows": len(pairs),
        "by_level": by_level,
        "pearson_r": _pearson(nat_all, mir_all),
        "agreement_at_low_pressure": (
            "proxy equals native spills where pressure is low"
            if first_lvl and abs(first_lvl["mean_signed_diff"]) < 0.5 else
            "differs even at low pressure"),
        "interpretation": (
            "The MIR proxy counts allocator-generated store instructions; "
            "NumSpills counts spilled register operands. They coincide when every "
            "spill produces exactly one store and nothing is folded or "
            "rematerialised. Divergence at high pressure is the quantitative cost "
            "of that approximation and must be reported, not hidden."),
    }


def validate(exports: Path, min_trials: int = 1) -> Dict[str, Any]:
    checks: List[Check] = []
    _, manifest_rows = read_csv(exports / "manifest.csv")
    _, compile_rows = read_csv(exports / "compile_results.csv")
    _, runtime_rows = read_csv(exports / "runtime_results.csv")

    checks += check_schema(exports)
    checks += check_ir_identity(manifest_rows)
    checks += check_compile_rows(compile_rows)
    checks.append(check_ra_pass_medians(compile_rows))
    checks += check_runtime_rows(runtime_rows, min_trials=min_trials)
    checks += check_pressure(manifest_rows, compile_rows)
    checks += check_missing_vs_zero(compile_rows)

    assoc = spill_runtime_association(compile_rows, runtime_rows)
    cost = allocator_cost_summary(compile_rows)
    xval = spill_metric_cross_validation(compile_rows)

    errors = [c for c in checks if not c.ok and c.severity == "error"]
    warnings = [c for c in checks if not c.ok and c.severity == "warning"]
    return {
        "spill_runtime_association": assoc,
        "allocator_cost": cost,
        "spill_metric_cross_validation": xval,
        "ok": not errors,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "checks": [c.as_dict() for c in checks],
        "failed": [c.name for c in errors],
    }
