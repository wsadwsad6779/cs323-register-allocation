"""Benchmark execution: interleaved allocator order, raw samples, CSV rows.

Measurement policy implemented here (see docs/metrics_and_limitations.md):
* Each trial is a **separate process invocation** of the benchmark binary so
  trials are independent, and so greedy/fast execution can be *interleaved*
  (ABBA / randomised) instead of running one allocator entirely after the other.
* The process reports its own calibration and per-sample duration measured with
  a monotonic clock; process startup time is never part of a sample.
* Any non-zero exit code, timeout, unparsable output or checksum mismatch makes
  the row ``valid=false`` with ``status=failed``. Rows are never dropped.
* A reference binary built from the *same* kernel object prints the expected
  checksum, so a mismatch means the two allocator binaries disagree, not just
  that both agree with each other.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import toolchain as tc


@dataclass
class Sample:
    trial: int
    order_index: int
    calls: int
    elapsed_ns: int
    ns_per_call: float
    cycles: Optional[int]
    cycles_per_call: Optional[float]
    checksum: Optional[int]
    exit_code: int
    valid: bool
    status: str
    error: str = ""
    error_log_path: str = ""
    raw_stdout_path: str = ""
    timeout: bool = False


def _parse_events(stdout: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    calibration: Dict[str, Any] = {}
    samples: List[Dict[str, Any]] = []
    others: List[Dict[str, Any]] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        ev = obj.get("event")
        if ev == "calibration":
            calibration = obj
        elif ev == "sample":
            samples.append(obj)
        else:
            others.append(obj)
    return calibration, samples, others


def run_trial(
    exe: Path,
    input_seed: int,
    input_size: int,
    warmup_calls: int,
    calls: int,
    trial: int,
    order_index: int,
    target_sample_ns: int,
    log_dir: Path,
    timeout_s: float = 300.0,
    max_calls: int = 200000,
) -> Sample:
    log_dir.mkdir(parents=True, exist_ok=True)
    res = tc.run(
        [str(exe), str(input_seed), str(input_size), str(warmup_calls),
         str(calls), "1", str(target_sample_ns), str(max_calls)],
        timeout=timeout_s,
    )
    raw_path = log_dir / f"trial{trial:02d}_raw.txt"
    err_path = log_dir / f"trial{trial:02d}_err.txt"

    if res.timed_out or res.returncode != 0:
        tc.write_text(raw_path, res.stdout or "")
        tc.write_text(err_path, res.stderr or "")
        return Sample(
            trial=trial, order_index=order_index, calls=0, elapsed_ns=0,
            ns_per_call=float("nan"), checksum=None, exit_code=res.returncode,
            valid=False, status="failed",
            error=(("timeout" if res.timed_out else f"exit={res.returncode}") + ": "
                   + (res.stderr or "").strip()[:500]),
            error_log_path=str(err_path), raw_stdout_path=str(raw_path),
            timeout=res.timed_out,
        )

    tc.write_text(raw_path, res.stdout or "")
    calibration, samples, _others = _parse_events(res.stdout or "")
    if not samples:
        tc.write_text(err_path, res.stderr or "no sample event in output")
        return Sample(
            trial=trial, order_index=order_index, calls=0, elapsed_ns=0,
            ns_per_call=float("nan"), checksum=None, exit_code=res.returncode,
            valid=False, status="failed",
            error="no machine-readable sample event in benchmark output",
            error_log_path=str(err_path), raw_stdout_path=str(raw_path),
        )

    s = samples[0]
    calls_n = int(s.get("calls", 0))
    elapsed = int(s.get("elapsed_ns", 0))
    ns_per_call = float(s.get("ns_per_call", float("nan")))
    cycles = int(s["cycles"]) if "cycles" in s else None
    cycles_per_call = (float(s["cycles_per_call"])
                       if "cycles_per_call" in s else None)
    checksum = int(s["checksum"]) if "checksum" in s else None
    valid = calls_n > 0 and elapsed > 0 and checksum is not None
    status = "ok" if valid else "invalid_sample"
    err = "" if valid else "degenerate sample (zero calls/elapsed)"
    if err:
        tc.write_text(err_path, err)
    return Sample(
        trial=trial, order_index=order_index, calls=calls_n, elapsed_ns=elapsed,
        ns_per_call=ns_per_call, cycles=cycles, cycles_per_call=cycles_per_call,
        checksum=checksum, exit_code=res.returncode,
        valid=valid, status=status, error=err,
        error_log_path=str(err_path) if err else "",
        raw_stdout_path=str(raw_path),
    )


def reference_checksum(
    ref_exe: Path, input_seed: int, input_size: int, log_dir: Path,
    timeout_s: float = 120.0,
) -> Dict[str, Any]:
    """Expected checksum for (input_seed, input_size) from the reference build."""
    res = tc.run([str(ref_exe), str(input_seed), str(input_size)], timeout=timeout_s)
    log_dir.mkdir(parents=True, exist_ok=True)
    tc.write_text(log_dir / "reference_raw.txt", (res.stdout or "") + (res.stderr or ""))
    if not res.ok:
        return {"ok": False, "checksum": None, "error": (res.stderr or "")[:400]}
    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "checksum" in obj:
                return {"ok": True, "checksum": int(obj["checksum"]), "error": ""}
    return {"ok": False, "checksum": None, "error": "no checksum in reference output"}


def interleaved_order(case_ids: Sequence[str], allocators: Sequence[str], trials: int,
                      seed: int = 0xC0FFEE) -> List[Tuple[str, str, int]]:
    """Build a globally interleaved (case, allocator, trial) execution order.

    Per (case, trial) the allocator order is randomised, and trials are shuffled
    so no allocator systematically runs "hotter". Recorded order_index lets a
    reviewer reconstruct the exact sequence.
    """
    rng = random.Random(seed)
    plan: List[Tuple[str, str, int]] = []
    for case_id in case_ids:
        for t in range(trials):
            allocs = list(allocators)
            rng.shuffle(allocs)
            for a in allocs:
                plan.append((case_id, a, t))
    # Keep trials blocked per case (so drift hits both allocators equally) but
    # randomise allocator order inside the block; already done above.
    return plan


def bootstrap_ci(values: Sequence[float], confidence: float = 0.95,
                 resamples: int = 2000, seed: int = 0xB007) -> Dict[str, Any]:
    """Percentile bootstrap CI for the median.

    Deterministic (fixed seed) so the exported interval is reproducible. Used to
    decide whether a greedy/fast difference is distinguishable from measurement
    noise instead of eyeballing a ratio.
    """
    import random

    vals = [float(v) for v in values if v is not None and v == v]
    if len(vals) < 2:
        return {"n": len(vals), "median": _median_of(vals),
                "ci_low": None, "ci_high": None, "confidence": confidence}

    rng = random.Random(seed)
    n = len(vals)
    meds: List[float] = []
    for _ in range(resamples):
        sample = [vals[rng.randrange(n)] for _ in range(n)]
        sample.sort()
        mid = n // 2
        meds.append(sample[mid] if n % 2 else 0.5 * (sample[mid - 1] + sample[mid]))
    meds.sort()
    alpha = (1.0 - confidence) / 2.0
    lo = meds[int(alpha * (len(meds) - 1))]
    hi = meds[int((1.0 - alpha) * (len(meds) - 1))]
    return {"n": n, "median": _median_of(vals), "ci_low": lo, "ci_high": hi,
            "confidence": confidence, "resamples": resamples}


def _median_of(vals: Sequence[float]) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 else 0.5 * (s[mid - 1] + s[mid])


def paired_ratio_test(greedy: Sequence[float], fast: Sequence[float],
                      resamples: int = 2000, seed: int = 0xB007) -> Dict[str, Any]:
    """Bootstrap CI of the median fast/greedy ratio, paired by position.

    A ratio CI that contains 1.0 means the two allocators are not distinguishable
    at this sample size ? the honest conclusion for the small observed deltas.
    """
    import random

    pairs = [(float(g), float(f)) for g, f in zip(greedy, fast)
             if g and f and g == g and f == f and g > 0]
    if len(pairs) < 2:
        return {"n": len(pairs), "ratio": None, "ci_low": None, "ci_high": None,
                "includes_one": None}
    rng = random.Random(seed)
    n = len(pairs)
    ratios: List[float] = []
    for _ in range(resamples):
        gs, fs = [], []
        for _ in range(n):
            g, f = pairs[rng.randrange(n)]
            gs.append(g)
            fs.append(f)
        gm, fm = _median_of(gs), _median_of(fs)
        if gm and fm:
            ratios.append(fm / gm)
    if not ratios:
        return {"n": n, "ratio": None, "ci_low": None, "ci_high": None,
                "includes_one": None}
    ratios.sort()
    point = (_median_of([f for _g, f in pairs]) /
             _median_of([g for g, _f in pairs]))
    return {
        "n": n,
        "ratio": point,
        "ci_low": ratios[int(0.025 * (len(ratios) - 1))],
        "ci_high": ratios[int(0.975 * (len(ratios) - 1))],
        "includes_one": ratios[int(0.025 * (len(ratios) - 1))] <= 1.0 <= ratios[
            int(0.975 * (len(ratios) - 1))],
        "interpretation": ("indistinguishable from noise at this sample size"
                           if ratios[int(0.025 * (len(ratios) - 1))] <= 1.0 <= ratios[
                               int(0.975 * (len(ratios) - 1))]
                           else "difference outside the 95% bootstrap interval"),
    }


def summarize(samples: Sequence[Sample]) -> Dict[str, Any]:
    vals = [s.ns_per_call for s in samples if s.valid]
    if not vals:
        return {"n": 0, "median_ns_per_call": None, "min": None, "max": None}
    vals_sorted = sorted(vals)
    n = len(vals_sorted)
    mid = n // 2
    median = (vals_sorted[mid] if n % 2 else
              0.5 * (vals_sorted[mid - 1] + vals_sorted[mid]))
    return {
        "n": n,
        "median_ns_per_call": median,
        "min": vals_sorted[0],
        "max": vals_sorted[-1],
    }