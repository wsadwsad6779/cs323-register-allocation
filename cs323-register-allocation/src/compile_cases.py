"""C -> LLVM IR -> llc -> object/asm/MIR -> link, with capability probing.

Every capability (flag, pass name, stats support) is *probed on this machine*
and stored as evidence. Nothing is assumed from documentation alone.
"""

from __future__ import annotations

import json
import re
import shutil
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import toolchain as tc

# Candidate pass names used with the MIR *dump* mechanism.
# Note: ``-stop-before=<name>`` on this LLVM build returns **LLVM IR**, not MIR,
# because the stop-* IR pass names shadow the machine pass names. What does
# produce real MIR is ``-print-before=<pass>`` / ``-print-after=<pass>``
# (verified in doctor and recorded in toolchain_probe.json).
PRE_RA_PRINT_PASS = {
    "greedy": "greedy",
    "fast": "regallocfast",
    "basic": "regallocbasic",
    "pbqp": "regallocpbqp",
}
POST_RA_PRINT_PASS = dict(PRE_RA_PRINT_PASS)
STOP_BEFORE_CANDIDATES = [
    "greedy",
    "regalloc",
    "regallocfast",
    "virtregrewriter",
    "prologepilog",
    "machine-scheduler",
]

REGALLOC_CANDIDATES = ["greedy", "fast"]


@dataclass
class LlcCaps:
    path: str
    version: str = ""
    regalloc_values: List[str] = field(default_factory=list)
    regalloc_flag_style: str = ""
    supports_stats_flag: bool = False
    stats_flag_name: str = ""
    supports_save_stats: bool = False
    stop_before: Dict[str, bool] = field(default_factory=dict)
    supports_time_passes: bool = False
    supports_filetype_obj: bool = False
    supports_print_mir: bool = False
    print_mir_pass: Dict[str, str] = field(default_factory=dict)
    stats_probe_output: str = ""
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        d = dict(self.__dict__)
        return d


def _help_text(exe: str, hidden: bool) -> str:
    res = tc.run([exe, "--help-hidden" if hidden else "--help"], timeout=120)
    return (res.stdout or "") + "\n" + (res.stderr or "")


def probe_llc(llc_path: str, workdir: Path) -> LlcCaps:
    caps = LlcCaps(path=llc_path)
    ver = tc.run([llc_path, "--version"], timeout=60)
    caps.version = (ver.stdout or ver.stderr).strip()

    help_text = _help_text(llc_path, hidden=False) + "\n" + _help_text(llc_path, hidden=True)

    # ---- which register allocators are selectable -------------------------
    for cand in REGALLOC_CANDIDATES:
        probe = tc.run([llc_path, f"-regalloc={cand}", "--version"], timeout=60)
        if probe.ok:
            caps.regalloc_values.append(cand)
    if "-regalloc=" in help_text or "--regalloc" in help_text:
        caps.regalloc_flag_style = "-regalloc=<name>"

    # ---- statistics support ----------------------------------------------
    workdir.mkdir(parents=True, exist_ok=True)
    tiny_ll = workdir / "_probe_stats.ll"
    tiny_ll.write_text(
        "define i64 @kernel(ptr %p, i64 %n) {\n"
        "entry:\n"
        "  %v = load i64, ptr %p, align 8\n"
        "  ret i64 %v\n"
        "}\n",
        encoding="utf-8",
    )
    stats_res = tc.run(
        [llc_path, "-O=2", "-regalloc=greedy", "-stats", "-filetype=obj",
         str(tiny_ll), "-o", str(workdir / "_probe_stats.o")],
        timeout=120,
    )
    combined = (stats_res.stdout or "") + (stats_res.stderr or "")
    caps.stats_probe_output = combined.strip()[:4000]
    lowered = combined.lower()
    if stats_res.ok and ("numspills" in lowered or "numspill" in lowered or "statistics" in lowered):
        caps.supports_stats_flag = True
        caps.stats_flag_name = "-stats"
    elif "statistics are disabled" in lowered or "stats are disabled" in lowered:
        caps.notes.append(
            "llc -stats is compiled out in this build (Statistics are disabled); "
            "stats_available=false for all cases."
        )
    elif not stats_res.ok:
        caps.notes.append(f"-stats probe failed rc={stats_res.returncode}: {lowered.strip()[:200]}")

    save_path = workdir / "_probe_stats.json"
    save_res = tc.run(
        [llc_path, "-O=2", "-regalloc=greedy", "--save-stats",
         "-filetype=obj", str(tiny_ll), "-o", str(workdir / "_probe_stats2.o")],
        timeout=120,
    )
    if save_res.ok and save_path.exists():
        caps.supports_save_stats = True
        if not caps.supports_stats_flag:
            caps.supports_stats_flag = True
            caps.stats_flag_name = "--save-stats"
    else:
        # --save-stats writes next to the output when no path given
        alt = workdir / "_probe_stats2.json"
        if save_res.ok and alt.exists():
            caps.supports_save_stats = True
        else:
            caps.notes.append(
                "--save-stats unavailable or produced no file "
                f"(rc={save_res.returncode}); tried {save_path.name} and {alt.name}"
            )

    # ---- machine-IR dump capability --------------------------------------
    # llc has three candidate mechanisms; probe each and record which produce MIR.
    def _is_mir(text: str) -> bool:
        return "Machine code for function" in text or (
            "body:" in text and "bb." in text and "---" in text)

    for cand in STOP_BEFORE_CANDIDATES:
        flags = (f"-stop-before={cand}", f"-stop-after={cand}")
        ok = False
        for flag in flags:
            res = tc.run([llc_path, "-O=2", flag, "-o", "-", str(tiny_ll)], timeout=120)
            if res.ok and _is_mir(res.stdout):
                ok = True
                break
        caps.stop_before[cand] = ok

    # print-before / print-after emit MIR to stderr for every probed pass.
    caps.print_mir_pass: Dict[str, str] = {}
    for allocator, pass_name in (("greedy", "greedy"),
                                  ("fast", "regallocfast"),
                                  ("basic", "regallocbasic"),
                                  ("pbqp", "regallocpbqp")):
        res = tc.run(
            [llc_path, "-O=2", f"-regalloc={allocator}", f"-print-before={pass_name}",
             "-filetype=obj", "-o", str(workdir / "_probe_print.o"), str(tiny_ll)],
            timeout=120,
        )
        if res.ok and "Machine code for function" in ((res.stdout or "") + (res.stderr or "")):
            caps.print_mir_pass[allocator] = pass_name
    caps.supports_print_mir = bool(caps.print_mir_pass)
    if caps.supports_print_mir:
        caps.notes.append(
            "MIR obtained via -print-before/-print-after (stop-before returns IR "
            f"on this build); passes={caps.print_mir_pass}"
        )
    else:
        caps.notes.append(
            "no MIR dump mechanism available: -print-before/after produced no "
            "machine code; pressure evidence will be unverified"
        )

    # ---- other flags ------------------------------------------------------
    tp = tc.run([llc_path, "-O=2", "--time-passes", "-filetype=obj", str(tiny_ll),
                 "-o", str(workdir / "_probe_tp.o")], timeout=120)
    caps.supports_time_passes = tp.ok and ("total" in (tp.stdout + tp.stderr).lower())

    obj = tc.run([llc_path, "-O=2", "-filetype=obj", str(tiny_ll),
                  "-o", str(workdir / "_probe_obj.o")], timeout=120)
    caps.supports_filetype_obj = obj.ok and (workdir / "_probe_obj.o").exists()
    return caps


@dataclass
class CompileArtifacts:
    case_id: str
    allocator: str
    workdir: Path
    ll_path: Path
    obj_path: Path
    asm_path: Path
    mir_path: Optional[Path] = None
    stats_path: Optional[Path] = None
    log_path: Optional[Path] = None
    llc_wall_ms: List[float] = field(default_factory=list)
    object_file_bytes: Optional[int] = None
    text_section_bytes: Optional[int] = None
    status: str = "pending"
    error: str = ""


def compile_to_ir(clang: str, src: Path, out_ll: Path, config: Dict[str, Any],
                  log_path: Optional[Path] = None) -> tc.ProcResult:
    flags = [config["ir_generation"]["clang_opt"], "-S", "-emit-llvm"]
    triple = config["ir_generation"].get("llvm_target_triple")
    if triple:
        flags.append(f"--target={triple}")
    flags += list(config["ir_generation"].get("extra_flags", []))
    res = tc.run([clang, *flags, str(src), "-o", str(out_ll)], timeout=180)
    if log_path:
        tc.write_text(log_path, _log_text(res))
    return res


def target_flags(config: Dict[str, Any]) -> List[str]:
    """Fixed target selection, applied identically to every allocator.

    Pinning ``-mtriple``/``-mcpu`` removes the host CPU as a free variable, so the
    numbers do not silently depend on which machine ran the experiment. A
    ``_target_override`` key (set by the register-file ablation) replaces the
    target for that run only, so ablation rows never masquerade as main-matrix
    rows.
    """
    tgt = config.get("_target_override") or config.get("target", {})
    if not tgt.get("pin_target", False):
        return []
    flags = [f"-mtriple={tgt['triple']}", f"-mcpu={tgt['cpu']}"]
    if tgt.get("features"):
        flags.append(f"-mattr={tgt['features']}")
    return flags


def run_llc(llc: str, ll_path: Path, out_path: Path, allocator: str,
            config: Dict[str, Any], filetype: str = "obj",
            extra_args: Sequence[str] = ()) -> tc.ProcResult:
    args = [llc, f"-O={config['codegen']['llc_opt']}", f"-regalloc={allocator}",
            *target_flags(config), f"-filetype={filetype}", *extra_args,
            str(ll_path), "-o", str(out_path)]
    return tc.run(args, timeout=300)


def link(clang: str, objs: Sequence[Path], out_exe: Path,
         log_path: Optional[Path] = None, timeout: float = 180.0) -> tc.ProcResult:
    # No -flto anywhere: kernel and harness stay in separate translation units.
    res = tc.run([clang, "-O2", *[str(o) for o in objs], "-o", str(out_exe)], timeout=timeout)
    if log_path:
        tc.write_text(log_path, _log_text(res))
    return res


def _log_text(res: tc.ProcResult) -> str:
    return (
        f"$ {' '.join(res.argv)}\n"
        f"returncode={res.returncode} timed_out={res.timed_out} wall_ms={res.wall_ms:.3f}\n"
        f"--- stdout ---\n{res.stdout}\n--- stderr ---\n{res.stderr}\n"
    )


def emit_stats(llc: str, ll_path: Path, allocator: str, config: Dict[str, Any],
               caps: LlcCaps, out_obj: Path, stats_json: Path,
               workdir: Path) -> Dict[str, Any]:
    """Run one stats-producing compilation and return evidence about it."""
    evidence: Dict[str, Any] = {
        "stats_available": False,
        "stats_source": "",
        "stats_stdout_path": None,
        "stats_raw_path": None,
        "raw_stdout": "",
        "error": "",
        # Verbatim capability probe, so a reader can confirm the reason without
        # re-running anything: this is what llc --help and llc -stats did.
        "capability_probe": {
            "supports_stats_flag": caps.supports_stats_flag,
            "stats_flag_name": caps.stats_flag_name,
            "supports_save_stats": caps.supports_save_stats,
            "probe_output_head": (caps.stats_probe_output or "")[:400],
            "notes": caps.notes,
        },
    }
    base = [llc, f"-O={config['codegen']['llc_opt']}", f"-regalloc={allocator}",
            *target_flags(config), "-filetype=obj"]

    if caps.supports_stats_flag and caps.stats_flag_name == "-stats":
        res = tc.run([*base, "-stats", str(ll_path), "-o", str(out_obj)], timeout=300)
        out_txt = workdir / f"stats_{allocator}.txt"
        tc.write_text(out_txt, _log_text(res))
        evidence["stats_stdout_path"] = str(out_txt)
        evidence["raw_stdout"] = (res.stdout or "") + (res.stderr or "")
        # Do not guess from substrings: ask the parser whether it recognised any
        # counter. llc prints descriptions ("Number of spills inserted"), never
        # the STATISTIC identifier ("NumSpills"), so a substring test on the
        # identifier silently fails on a working build.
        from . import stats_parser as _sp
        parsed_probe = _sp.parse_stats_text(evidence["raw_stdout"])
        if res.ok and parsed_probe.present:
            evidence["stats_available"] = True
            evidence["stats_source"] = "-stats (text, description-matched)"
            evidence["parsed_counters"] = parsed_probe.present
        else:
            evidence["error"] = (
                f"-stats produced no recognisable counters "
                f"(rc={res.returncode}, parsed={parsed_probe.present}); "
                f"head={evidence['raw_stdout'].strip()[:300]}"
            )
        return evidence

    if caps.supports_save_stats:
        res = tc.run([*base, "--save-stats", str(ll_path), "-o", str(out_obj)], timeout=300)
        produced = stats_json
        if not produced.exists():
            alt = out_obj.with_suffix(".json")
            if alt.exists():
                produced = alt
        out_txt = workdir / f"stats_{allocator}.txt"
        tc.write_text(out_txt, _log_text(res))
        evidence["stats_stdout_path"] = str(out_txt)
        evidence["raw_stdout"] = (res.stdout or "") + (res.stderr or "")
        if res.ok and produced.exists():
            evidence["stats_available"] = True
            evidence["stats_source"] = f"--save-stats ({produced.name})"
            evidence["stats_raw_path"] = str(produced)
        else:
            evidence["error"] = (
                f"--save-stats produced no file (rc={res.returncode}); "
                f"head={evidence['raw_stdout'].strip()[:300]}"
            )
        return evidence

    evidence["error"] = (
        "no LLVM statistics facility available: -stats requires an asserts-enabled "
        "LLVM build and --save-stats is not provided by this release. "
        "Remedy: scripts/install_assert_llvm.sh (no code change needed). "
        "Evidence: toolchain_probe.json -> llc_caps.stats_probe_output"
    )
    evidence["remedy"] = "scripts/install_assert_llvm.sh"
    return evidence


def emit_mir(llc: str, ll_path: Path, allocator: str, config: Dict[str, Any],
             caps: LlcCaps, out_dir: Path) -> Dict[str, Any]:
    """Export pre-RA and post-RA machine IR for one allocator.

    Uses ``-print-before=<pre RA pass>`` and ``-print-after=<post RA pass>``,
    which are the mechanisms that were actually verified to produce MIR on this
    toolchain. Returns paths plus the probe evidence.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    pre_pass = PRE_RA_PRINT_PASS.get(allocator, allocator)
    post_pass = POST_RA_PRINT_PASS.get(allocator, allocator)
    if not caps.supports_print_mir:
        return {"pre_ra": None, "post_ra": None, "pre_pass": None, "post_pass": None,
                "available": False, "error": "toolchain produced no machine IR dumps"}

    def _cmd(flag: str) -> List[str]:
        return [llc, f"-O={config['codegen']['llc_opt']}", f"-regalloc={allocator}",
                *target_flags(config), flag, "-filetype=obj",
                "-o", str(out_dir / f"_mir_{allocator}.o"), str(ll_path)]

    result: Dict[str, Any] = {"pre_ra": None, "post_ra": None,
                              "pre_pass": pre_pass, "post_pass": post_pass,
                              "available": False, "error": "", "runs": []}

    pre = tc.run(_cmd(f"-print-before={pre_pass}"), timeout=300)
    tc.write_text(out_dir / f"{allocator}_pre_ra.dump", (pre.stdout or "") + (pre.stderr or ""))
    result["runs"].append(pre.as_dict())
    if pre.ok and "Machine code for function" in (pre.stdout + pre.stderr):
        result["pre_ra"] = str(out_dir / f"{allocator}_pre_ra.mir")
        tc.write_text(Path(result["pre_ra"]), _strip_dump_framing(pre.stdout + pre.stderr))
    else:
        result["error"] += f"pre-RA dump failed rc={pre.returncode}; "

    post = tc.run(_cmd(f"-print-after={post_pass}"), timeout=300)
    tc.write_text(out_dir / f"{allocator}_post_ra.dump", (post.stdout or "") + (post.stderr or ""))
    result["runs"].append(post.as_dict())
    if post.ok and "Machine code for function" in (post.stdout + post.stderr):
        result["post_ra"] = str(out_dir / f"{allocator}_post_ra.mir")
        tc.write_text(Path(result["post_ra"]), _strip_dump_framing(post.stdout + post.stderr))
    else:
        result["error"] += f"post-RA dump failed rc={post.returncode}; "

    result["available"] = bool(result["pre_ra"])
    if not result["error"]:
        result["error"] = ""
    return result


def _strip_dump_framing(text: str) -> str:
    """Drop llc's "# *** IR Dump ... ***" banner but keep the machine code."""
    lines = text.splitlines()
    return "\n".join(l for l in lines if not l.startswith("# ***")) + "\n"


def measure_pass_times(llc: str, ll_path: Path, allocator: str,
                       config: Dict[str, Any], out_dir: Path,
                       repeats: int = 5) -> Dict[str, Any]:
    """Time the register-allocation pass itself with ``llc --time-passes``.

    This is the only measurement that isolates RA cost: process start-up, IR
    parsing and the other ~250 passes are reported separately, so the allocator
    can be compared without the ~24 ms process overhead that dominates raw
    ``llc_wall_ms``.

    Export all available samples and publish a per-build median when all
    requested readings are available. The main run takes its repeat count
    from ``codegen.llc_timing_trials``. A reported 0.0 ms is below the timer's
    0.1 ms resolution.
    """
    from . import stats_parser as sp

    out_dir.mkdir(parents=True, exist_ok=True)
    ra_samples: List[float] = []
    totals: List[float] = []
    percents: List[float] = []
    passes_seen: Dict[str, float] = {}
    errors: List[str] = []

    attempts = max(1, repeats)
    for i in range(attempts):
        res = tc.run([llc, f"-O={config['codegen']['llc_opt']}",
                      f"-regalloc={allocator}", *target_flags(config),
                      "--time-passes", "-filetype=obj",
                      "-o", str(out_dir / f"_tp_{allocator}_{i}.o"), str(ll_path)],
                     timeout=300)
        text = (res.stdout or "") + (res.stderr or "")
        tc.write_text(out_dir / f"time_passes_{allocator}_{i}.txt", text)
        if not res.ok:
            errors.append(f"run {i}: rc={res.returncode} {(res.stderr or '')[:200]}")
            continue
        parsed = sp.parse_time_passes(text)
        if not parsed["available"]:
            errors.append(f"run {i}: no timing table in output")
            continue
        val = parsed["ra_seconds"].get(allocator)
        if val is None:
            errors.append(f"run {i}: '{allocator}' pass not found in timing table")
            continue
        ra_samples.append(val)
        if parsed["total_seconds"] is not None:
            totals.append(parsed["total_seconds"])
        pct = parsed["ra_percent_of_total"].get(allocator)
        if pct is not None:
            percents.append(pct)
        for name, sec in parsed["passes"].items():
            passes_seen[name] = max(passes_seen.get(name, 0.0), sec)

    samples_ms = [round(s * 1000.0, 4) for s in ra_samples]
    if len(ra_samples) != attempts:
        return {"available": False, "ra_pass_ms": None, "samples_ms": samples_ms,
                "total_llc_ms": None, "percent_of_total": None,
                "source": "llc --time-passes", "error": "; ".join(errors)[:600]}

    return {
        "available": True,
        "ra_pass_ms": round(statistics.median(ra_samples) * 1000.0, 4),
        "samples_ms": samples_ms,
        "total_llc_ms": round(max(totals) * 1000.0, 4) if totals else None,
        "percent_of_total": round(max(percents), 2) if percents else None,
        "timer_resolution_ms": 0.1,
        "source": "llc --time-passes (RA pass wall time only)",
        "raw_pass_table_ms": {k: round(v * 1000.0, 4)
                              for k, v in sorted(passes_seen.items(),
                                                 key=lambda kv: -kv[1])[:10]},
        "aggregation": f"median of {attempts} RA pass wall-time readings per build",
        "error": "",
    }


def analyze_post_ra_spills(mir_path: Optional[Path]) -> Dict[str, Any]:
    """Count allocator-generated spill traffic from post-RA MIR (before PEI).

    Signal used: ``%stack.N`` frame indices with ``(store ...)`` / ``(load ...)``
    annotations, i.e. accesses the register allocator itself introduced, not
    ABI/prologue/array accesses. Slots are counted as distinct ``%stack.N``
    indices. ``verified`` is True only when the MIR was parsed and the function
    contains no prologue markers (guaranteeing PEI has not run yet, so the stack
    traffic cannot be ABI-generated).
    """
    from . import pressure_check as pc
    if mir_path is None or not Path(mir_path).exists():
        return {"verified": False, "spill_stores": None, "spill_loads": None,
                "spill_slots": None, "source": "post-RA MIR", "error": "no post-RA MIR"}
    text = Path(mir_path).read_text(encoding="utf-8", errors="replace")
    funcs = pc.parse_mir(text)
    if not funcs:
        return {"verified": False, "spill_stores": None, "spill_loads": None,
                "spill_slots": None, "source": "post-RA MIR", "error": "MIR did not parse"}
    func = next((f for f in funcs if f.name == "kernel"), funcs[0])
    lines = [l for block in func.blocks.values() for l in block]
    if any(("PUSH64" in l or "POP64" in l or "frame-setup" in l) for l in lines):
        return {"verified": False, "spill_stores": None, "spill_loads": None,
                "spill_slots": None, "source": "post-RA MIR",
                "error": "prologue present: dump is after PEI, cannot attribute stack traffic"}
    stores = sum(1 for l in lines if "%stack." in l and "(store" in l)
    loads = sum(1 for l in lines if "%stack." in l and "(load" in l)
    slots = len({m.group(1) for l in lines for m in
                 [re.search(r"%stack\.(\d+)", l)] if m})
    if stores + loads == 0:
        return {"verified": True, "spill_stores": 0, "spill_loads": 0, "spill_slots": 0,
                "source": "post-RA MIR", "error": ""}
    return {"verified": True, "spill_stores": stores, "spill_loads": loads,
            "spill_slots": slots, "source": "post-RA MIR (pre-PEI)", "error": ""}


def build_case_binaries(
    clang: str,
    llc: str,
    caps: LlcCaps,
    ll_path: Path,
    allocator: str,
    out_dir: Path,
    config: Dict[str, Any],
    harness_obj: Path,
    stats_json: Optional[Path] = None,
    want_mir: bool = True,
    want_stats: bool = True,
    trials: int = 3,
) -> CompileArtifacts:
    """Build obj + asm (+ MIR/stats) and link the benchmark for one allocator."""
    out_dir.mkdir(parents=True, exist_ok=True)
    obj = out_dir / f"{allocator}.o"
    asm = out_dir / f"{allocator}.s"
    art = CompileArtifacts(
        case_id=ll_path.stem, allocator=allocator, workdir=out_dir,
        ll_path=ll_path, obj_path=obj, asm_path=asm,
        log_path=out_dir / f"llc_{allocator}.log",
    )
    logs: List[str] = []

    # Repeated timed llc invocations (wall clock of the whole llc process).
    for i in range(max(1, trials)):
        res = run_llc(llc, ll_path, obj, allocator, config)
        art.llc_wall_ms.append(round(res.wall_ms, 4))
        logs.append(_log_text(res))
        if not res.ok:
            art.status = "failed"
            art.error = (res.stderr or res.stdout).strip()[:1000]
            tc.write_text(art.log_path, "\n".join(logs))
            return art
    if obj.exists():
        art.object_file_bytes = obj.stat().st_size
    art.text_section_bytes = tc.text_section_bytes(_size_tool_path(), obj)

    # Assembly for human review.
    res_asm = run_llc(llc, ll_path, asm.with_suffix(".s"), allocator, config, filetype="asm")
    logs.append(_log_text(res_asm))
    if not res_asm.ok:
        art.error = "asm emission failed: " + (res_asm.stderr or "")[:400]

    if want_stats and stats_json is not None:
        ev = emit_stats(llc, ll_path, allocator, config, caps, obj, stats_json, out_dir)
        art.stats_path = Path(ev["stats_raw_path"]) if ev["stats_raw_path"] else (
            Path(ev["stats_stdout_path"]) if ev["stats_stdout_path"] else None
        )
        art.__dict__["stats_evidence"] = ev

    if want_stats:
        pass_time = measure_pass_times(
            llc, ll_path, allocator, config, out_dir,
            repeats=int(config.get("codegen", {}).get("llc_timing_trials", 5)))
        art.__dict__["pass_time_evidence"] = pass_time

    if want_mir:
        mir_info = emit_mir(llc, ll_path, allocator, config, caps, out_dir)
        art.mir_path = Path(mir_info["pre_ra"]) if mir_info.get("pre_ra") else None
        art.__dict__["mir_info"] = mir_info
        art.__dict__["post_ra_mir"] = mir_info.get("post_ra")
        spill_ev = analyze_post_ra_spills(
            Path(mir_info["post_ra"]) if mir_info.get("post_ra") else None)
        art.__dict__["mir_spill_evidence"] = spill_ev

    exe = out_dir / "bench"
    link_res = link(clang, [obj, harness_obj], exe)
    logs.append(_log_text(link_res))
    if not link_res.ok:
        art.status = "failed"
        art.error = (art.error + " | " if art.error else "") + "link failed: " + (
            link_res.stderr or ""
        )[:600]
    else:
        art.status = "ok"
        art.__dict__["exe"] = str(exe)

    tc.write_text(art.log_path, "\n".join(logs))
    return art


_SIZE_TOOL_CACHE: Dict[str, Optional[str]] = {"path": None, "set": False}


def _size_tool_path() -> Optional[str]:
    if not _SIZE_TOOL_CACHE["set"]:
        _SIZE_TOOL_CACHE["path"] = tc.find_tool("llvm-size") or shutil.which("size")
        _SIZE_TOOL_CACHE["set"] = True
    return _SIZE_TOOL_CACHE["path"]


def build_harness_object(clang: str, harness_src: Path, out_dir: Path,
                         config: Dict[str, Any], macro: Optional[str] = None
                         ) -> Dict[str, Any]:
    """Compile bench_harness.c once (outside the kernel TU, no LTO)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    name = "bench_harness" + ("_ref" if macro else "") + ".o"
    obj = out_dir / name
    args = [clang, "-O2", "-std=c11"]
    if macro:
        args.append(f"-D{macro}")
    args += ["-c", str(harness_src), "-o", str(obj)]
    res = tc.run(args, timeout=180)
    tc.write_text(out_dir / (name + ".log"), _log_text(res))
    return {"ok": res.ok, "path": str(obj) if res.ok else None,
            "argv": res.argv, "error": (res.stderr or "")[:800]}
