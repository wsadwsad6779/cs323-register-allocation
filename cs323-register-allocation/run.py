#!/usr/bin/env python3
"""CS323 LLVM register-allocation experiment - unified CLI.

Matrix definition (single source of truth: config/experiment.json):

    families    = arithmetic, branch                       (2)
    levels      = low, medium, high                        (3)
    seeds       = 1..20                                    (20)
    allocators  = greedy, fast, basic, pbqp                (4)
    => cases            = 2 x 3 x 20     = 120
    => compile rows     = 120 x 4        = 480
    => runtime rows     = 480 x 10       = 4800

    python3 run.py --mode doctor    # detect tools, probe llc, no experiment data
    python3 run.py --mode smoke     # 2 cases x 4 allocators, end-to-end (~15 s)
    python3 run.py --mode full      # the 120-case matrix above (~56 min)
    python3 run.py --mode ablation  # register-file ablation, 30 rows (~5 min)
    python3 run.py --mode unit      # python unit tests (101)
    python3 run.py --mode validate  # re-check an existing export directory

Design rules:
  * every number in data/exports comes from a real tool invocation on this machine;
  * anything unmeasurable is an empty field plus an explicit reason, never 0;
  * the ablation uses a different target triple and is never merged into the
    main matrix exports.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import shutil
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Make ``src`` importable as a package even when run from another cwd.
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from src import bench_runner as br
from src import compile_cases as cc
from src import generator as gen
from src import pressure_check as pc
from src import stats_parser as sp
from src import toolchain as tc
from src import validate_results as vr

RAW = tc.RAW_DIR
EXPORTS = tc.EXPORT_DIR
LATEST = EXPORTS / "latest"


# ---------------------------------------------------------------------------
# CSV helpers
# ---------------------------------------------------------------------------
def _csv_value(value: Any) -> str:
    """Serialize a CSV cell. ``None`` becomes an EMPTY field (unknown), never 0."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return ""
        return f"{value:.6f}".rstrip("0").rstrip(".") if value != int(value) else str(int(value))
    if isinstance(value, (list, tuple)):
        return json.dumps(list(value), separators=(",", ":"))
    return str(value)


def write_csv_file(path: Path, header: Sequence[str], rows: Iterable[Dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(header), extrasaction="ignore",
                                lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: _csv_value(row.get(k)) for k in header})
            n += 1
    return n


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------
def _install_hint(tools: Dict[str, tc.ToolInfo]) -> List[str]:
    hints: List[str] = []
    missing = [n for n, t in tools.items() if not t.available]
    if not missing:
        return hints
    if tc.is_wsl() or (Path("/etc/os-release").exists()):
        hints.append(
            "Ubuntu/Debian (needs sudo — ask the user first):\n"
            "  sudo apt-get update\n"
            "  sudo apt-get install -y clang llvm llvm-dev lld"
        )
        hints.append(
            "If you need a newer/matching pair, use the official LLVM apt repo:\n"
            "  wget -qO- https://apt.llvm.org/llvm-snapshot.gpg.key | sudo tee "
            "/etc/apt/trusted.gpg.d/apt.llvm.org.asc\n"
            "  echo 'deb http://apt.llvm.org/resolute/ llvm-toolchain-resolute main' "
            "| sudo tee /etc/apt/sources.list.d/llvm.list\n"
            "  sudo apt-get update && sudo apt-get install -y clang-21 llvm-21"
        )
    if sys.platform == "darwin":
        hints.append("macOS: brew install llvm   (then add $(brew --prefix llvm)/bin to PATH)")
    if os.name == "nt" and not tc.is_wsl():
        hints.append(
            "Windows: run this project inside WSL2 (recommended) — Windows-native "
            "clang/llc is not wired up. From PowerShell:  wsl -d Ubuntu"
        )
    hints.append("Also install a C linker driver (clang ships lld; otherwise gcc/ld).")
    return hints


def cmd_doctor(config: Dict[str, Any], run_dir: Path) -> int:
    run_dir.mkdir(parents=True, exist_ok=True)
    tcfg = config.get("toolchain", {})
    extra = list(tcfg.get("extra_search_dirs") or [])
    report: Dict[str, Any] = {"mode": "doctor", "timestamp_utc": tc.utc_stamp(),
                              "checks": [], "tools": {}, "probes": {}}

    def add(name: str, ok: bool, detail: str, severity: str = "error") -> None:
        report["checks"].append({"name": name, "ok": ok, "detail": detail,
                                 "severity": severity})
        icon = "PASS" if ok else ("WARN" if severity == "warning" else "FAIL")
        print(f"[{icon}] {name}: {detail}")

    print("=" * 78)
    print("CS323 register-allocation experiment — doctor")
    print("=" * 78)
    print(f"host      : {sys.platform}  python {sys.version.split()[0]}")
    print(f"wsl       : {tc.is_wsl()}")
    print(f"cwd       : {Path.cwd()}")
    print(f"run dir   : {run_dir}")
    print("-" * 78)

    tools = {
        "clang": tc.inspect_tool("clang", extra, tcfg.get("clang")),
        "llc": tc.inspect_tool("llc", extra, tcfg.get("llc")),
        "llvm-size": tc.inspect_tool("llvm-size", extra, tcfg.get("llvm_size")),
    }
    report["tools"] = {k: v.as_dict() for k, v in tools.items()}
    for name, info in tools.items():
        print(f"  {name:10s}: {info.path or '(missing)'}")
        if info.version_text:
            for line in info.version_text.strip().splitlines()[:4]:
                print(f"              {line}")
        if info.probe_error:
            print(f"              probe_error: {info.probe_error}")
    print("-" * 78)

    add("tool:clang", tools["clang"].available,
        tools["clang"].path or "clang not found")
    add("tool:llc", tools["llc"].available,
        tools["llc"].path or "llc not found")

    size_tool = tc.find_tool("llvm-size", extra, tcfg.get("llvm_size")) or shutil.which("size")
    add("tool:size", size_tool is not None,
        size_tool or "no llvm-size and no GNU/BSD size: text_section_bytes will be NULL",
        severity="warning")

    if not (tools["clang"].available and tools["llc"].available):
        add("toolchain:main_version_match", False,
            "cannot compare majors: clang and/or llc missing", severity="error")
        hints = _install_hint(tools)
        report["install_hints"] = hints
        print("-" * 78)
        print("MISSING TOOLCHAIN — install instructions for the detected OS:")
        for h in hints:
            print(h)
        tc.write_json(run_dir / "doctor.json", report)
        tc.write_json(run_dir / "environment.json",
                      tc.environment_snapshot(tools, config, config["target"],
                                              {"doctor_run_dir": str(run_dir)}))
        add("doctor:overall", False, "toolchain incomplete; see install_hints in doctor.json")
        print(f"\ndoctor report: {run_dir / 'doctor.json'}")
        return 1

    cmaj, lmaj = tools["clang"].major, tools["llc"].major
    add("toolchain:main_version_match", cmaj is not None and cmaj == lmaj,
        f"clang major={cmaj} llc major={lmaj}")

    # ---- real compile link run of the minimal example ------------------------
    ex_dir = run_dir / "example"
    ex_dir.mkdir(parents=True, exist_ok=True)
    minimal = HERE / "examples" / "minimal_kernel.c"
    tc.write_text(ex_dir / "minimal_kernel.c", minimal.read_text(encoding="utf-8"))
    ll = ex_dir / "minimal_kernel.ll"
    r_ir = cc.compile_to_ir(str(tools["clang"].path), ex_dir / "minimal_kernel.c", ll, config,
                            log_path=ex_dir / "clang.log")
    add("flow:clang_ir", r_ir.ok, f"rc={r_ir.returncode} -> {ll}" if r_ir.ok
        else (r_ir.stderr or r_ir.stdout)[:300])

    caps: Optional[cc.LlcCaps] = None
    if r_ir.ok:
        caps = cc.probe_llc(str(tools["llc"].path), ex_dir / "probe")
        report["probes"]["llc_caps"] = caps.as_dict()
        add("llc:regalloc_greedy", "greedy" in caps.regalloc_values,
            f"selectable allocators: {caps.regalloc_values}")
        add("llc:regalloc_fast", "fast" in caps.regalloc_values,
            f"selectable allocators: {caps.regalloc_values}")
        add("llc:filetype_obj", caps.supports_filetype_obj,
            "llc -filetype=obj works")
        add("llc:stats", caps.supports_stats_flag,
            caps.stats_flag_name or "no stats facility (see doctor.json llc_caps)",
            severity="warning")
        for note in caps.notes:
            add("llc:note", False, note, severity="warning")

        obj_g = ex_dir / "minimal_greedy.o"
        obj_f = ex_dir / "minimal_fast.o"
        rg = cc.run_llc(str(tools["llc"].path), ll, obj_g, "greedy", config)
        rf = cc.run_llc(str(tools["llc"].path), ll, obj_f, "fast", config)
        add("flow:llc_greedy", rg.ok, f"rc={rg.returncode}" if rg.ok
            else (rg.stderr or "")[:300])
        add("flow:llc_fast", rf.ok, f"rc={rf.returncode}" if rf.ok
            else (rf.stderr or "")[:300])

        if rg.ok and rf.ok:
            h_obj = cc.build_harness_object(str(tools["clang"].path),
                                            HERE / "src" / "bench_harness.c",
                                            ex_dir, config)
            add("flow:harness_object", bool(h_obj["ok"]),
                h_obj["path"] or h_obj.get("error", ""))
            exe = ex_dir / "bench"
            if h_obj["ok"]:
                r_link = cc.link(str(tools["clang"].path), [obj_g, Path(h_obj["path"])], exe,
                                 log_path=ex_dir / "link.log")
                add("flow:link", r_link.ok, f"rc={r_link.returncode} -> {exe}"
                    if r_link.ok else (r_link.stderr or "")[:300])
                if r_link.ok:
                    r_run = tc.run([str(exe), "1", "64", "2", "1", "1", "1000000", "1"],
                                   timeout=120)
                    ok_run = r_run.ok and '"event": "sample"' in r_run.stdout
                    add("flow:run", ok_run, (r_run.stdout.strip().replace("\n", " | ")[:300]
                                             if ok_run else (r_run.stderr or "")[:300]))
                    tc.write_text(ex_dir / "run_stdout.txt", r_run.stdout)
                    tc.write_text(ex_dir / "run_stderr.txt", r_run.stderr)

        mir_dir = ex_dir / "mir"
        mir_info = cc.emit_mir(str(tools["llc"].path), ll, "greedy", config, caps, mir_dir)
        report["probes"]["mir"] = mir_info
        add("llc:mir_pre_ra", bool(mir_info.get("pre_ra")),
            f"-print-before={mir_info.get('pre_pass')} -> {mir_info.get('pre_ra')}"
            if mir_info.get("pre_ra") else f"no pre-RA MIR ({mir_info.get('error')})",
            severity="warning")
        add("llc:mir_post_ra", bool(mir_info.get("post_ra")),
            f"-print-after={mir_info.get('post_pass')} -> {mir_info.get('post_ra')}"
            if mir_info.get("post_ra") else f"no post-RA MIR ({mir_info.get('error')})",
            severity="warning")

        if mir_info.get("pre_ra"):
            ana = pc.analyze_mir_file(Path(mir_info["pre_ra"]), prefer_function="kernel")
            report["probes"]["pressure_demo"] = ana
            add("pressure:mir_liveness", bool(ana.get("pressure_verified")),
                f"measured_pressure={ana.get('measured_pressure')} "
                f"method={ana.get('pressure_method')} "
                f"units={ana.get('pressure_units')}")

        if mir_info.get("post_ra"):
            spill_ev = cc.analyze_post_ra_spills(Path(mir_info["post_ra"]))
            report["probes"]["spill_demo"] = spill_ev
            add("spill:post_ra_mir", bool(spill_ev.get("verified")),
                f"stores={spill_ev.get('spill_stores')} "
                f"loads={spill_ev.get('spill_loads')} "
                f"slots={spill_ev.get('spill_slots')} ({spill_ev.get('source')})",
                severity="warning")

        # IR identity between the two allocators
        if obj_g.exists() and obj_f.exists():
            add("flow:shared_ir", ll.exists(),
                f"both allocators consume the same file {ll.name} "
                f"sha256={tc.sha256_file(ll)[:16]}...")

    # ---- stats capability detail -------------------------------------------
    if caps is not None:
        add("llc:time_passes", caps.supports_time_passes,
            "llc --time-passes usable (per-pass wall time, not RA-only)",
            severity="info")

    agg = _doctor_examples(ex_dir, config, tools)
    report["example_aggregates"] = agg
    add("doctor:overall", all(c["ok"] or c["severity"] != "error"
                              for c in report["checks"]),
        "see doctor.json for the full check list")

    tc.write_json(run_dir / "doctor.json", report)
    tc.write_json(run_dir / "environment.json",
                  tc.environment_snapshot(
                      tools, config, config["target"],
                      {"doctor_run_dir": str(run_dir),
                       "llc_caps": caps.as_dict() if caps else None}))
    print(f"\ndoctor report : {run_dir / 'doctor.json'}")
    print(f"environment   : {run_dir / 'environment.json'}")
    print(f"verdict       : {'PASS' if report['checks'] and all(c['ok'] or c['severity'] != 'error' for c in report['checks']) else 'FAIL'}")
    return 0 if all(c["ok"] or c["severity"] != "error" for c in report["checks"]) else 1


def _doctor_examples(ex_dir: Path, config: Dict[str, Any],
                     tools: Dict[str, tc.ToolInfo]) -> Optional[Dict[str, Any]]:
    """Extra verification: UBSan + -Wall -Wextra -pedantic on the generated code."""
    out: Dict[str, Any] = {}
    clang = str(tools["clang"].path)
    g = gen.generate("arithmetic", "high", 24, 1)
    b = gen.generate("branch", "high", 24, 1)
    for name, spec in (("arith_high", g), ("branch_high", b)):
        src = ex_dir / f"{name}.c"
        tc.write_text(src, spec.source_text)
        pedantic = tc.run([clang, "-std=c11", "-Wall", "-Wextra", "-pedantic", "-c",
                           str(src), "-o", str(ex_dir / f"{name}.o")], timeout=120)
        out[f"{name}_warnings_ok"] = pedantic.ok
        out[f"{name}_warnings_stderr"] = (pedantic.stderr or "").strip()[:800]
        ubsan_src = ex_dir / f"{name}_ubsan.c"
        tc.write_text(ubsan_src, spec.source_text)
        main_c = ex_dir / f"{name}_ubsan_main.c"
        tc.write_text(main_c, (
            "#include <stdint.h>\n#include <stddef.h>\n#include <stdlib.h>\n"
            "uint64_t kernel(const uint64_t *, size_t);\n"
            "int main(void){ size_t n=1000; uint64_t *b=malloc(n*sizeof(uint64_t));\n"
            "  if(!b) return 3;\n"
            "  for(size_t i=0;i<n;++i) b[i]=(uint64_t)i*0x9E3779B97F4A7C15ull^(i<<17);\n"
            "  uint64_t r=kernel(b,n); free(b); return r==0xFFFFFFFFFFFFFFFFull?1:0; }\n"
        ))
        ubsan_exe = ex_dir / f"{name}_ubsan"
        r_build = tc.run([clang, "-O1", "-fsanitize=undefined,unsigned-integer-overflow",
                          "-fno-sanitize-recover=all", str(ubsan_src), str(main_c),
                          "-o", str(ubsan_exe)], timeout=180)
        if r_build.ok:
            r_run = tc.run([str(ubsan_exe)], timeout=180)
            out[f"{name}_ubsan_ok"] = r_run.ok
            out[f"{name}_ubsan_output"] = ((r_run.stderr or "") + (r_run.stdout or ""))[:800]
        else:
            out[f"{name}_ubsan_ok"] = None
            out[f"{name}_ubsan_output"] = ("build failed: "
                                           + (r_build.stderr or "")[:400])
    return out


# ---------------------------------------------------------------------------
# Probe environment used by smoke/full
# ---------------------------------------------------------------------------
def discover_environment(config: Dict[str, Any], run_dir: Path) -> Dict[str, Any]:
    tcfg = config.get("toolchain", {})
    extra = list(tcfg.get("extra_search_dirs") or [])
    tools = {
        "clang": tc.inspect_tool("clang", extra, tcfg.get("clang")),
        "llc": tc.inspect_tool("llc", extra, tcfg.get("llc")),
        "llvm-size": tc.inspect_tool("llvm-size", extra, tcfg.get("llvm_size")),
    }
    if not tools["clang"].available or not tools["llc"].available:
        raise SystemExit(
            "FATAL: clang and/or llc not found. Run `python3 run.py --mode doctor` "
            "for install instructions."
        )
    if tools["clang"].major is None or tools["llc"].major is None or \
            tools["clang"].major != tools["llc"].major:
        raise SystemExit(
            f"FATAL: clang/llc major version mismatch "
            f"(clang={tools['clang'].major}, llc={tools['llc'].major}). "
            "Install a matching pair — see doctor output."
        )
    caps = cc.probe_llc(str(tools["llc"].path), run_dir / "probe")

    baseline: Dict[str, Any] = {"available": False, "median_ms": None,
                               "min_ms": None, "max_ms": None, "samples": [],
                               "error": "baseline measurement disabled in config"}
    ccfg = config.get("codegen", {})
    if ccfg.get("measure_process_baseline", True):
        baseline = tc.measure_llc_baseline(
            str(tools["llc"].path), run_dir / "probe",
            int(ccfg.get("baseline_samples", 15)))
        if not baseline.get("available"):
            print(f"WARNING: llc process baseline unavailable: {baseline.get('error')}")
        else:
            print(f"llc baseline  : {baseline['median_ms']:.2f} ms median "
                  f"(min {baseline['min_ms']:.2f}, max {baseline['max_ms']:.2f}, "
                  f"n={len(baseline['samples'])}) ? fixed process cost, subtracted "
                  f"in llc_wall_net_ms")
    return {"tools": tools, "caps": caps, "baseline": baseline}


# ---------------------------------------------------------------------------
# Core experiment pipeline (shared by smoke and full)
# ---------------------------------------------------------------------------
def blank_compile_row(case_id: str, allocator: str, trial: int, family: str,
                      level: str, ir_sha: str, src_sha: str,
                      tools: Dict[str, tc.ToolInfo], config: Dict[str, Any]) -> Dict[str, Any]:
    target = config["target"]
    row: Dict[str, Any] = {
        "run_id": "", "case_id": case_id, "allocator": allocator, "trial": trial,
        "clang_version": (tools["clang"].version_text or "").splitlines()[0]
        if tools["clang"].version_text else "",
        "llc_version": (tools["llc"].version_text or "").splitlines()[0]
        if tools["llc"].version_text else "",
        "target_triple": target["triple"], "target_cpu": target["cpu"],
        "ir_sha256": ir_sha, "ir_generated_from_source_sha256": src_sha,
        "family": family, "level": level,
        "llc_wall_ms": None, "llc_wall_ms_samples": [], "llc_wall_ms_median": None,
        "object_file_bytes": None, "text_section_bytes": None,
        "stats_available": False, "stats_source": "",
        "frame_size_bytes": None, "machine_instrs": None,
        "greedy_num_spills": None, "greedy_num_reloads": None,
        "greedy_num_foldable_spills": None,
        "greedy_num_spilled_live_ranges": None,
        "greedy_num_rematerialized_defs": None,
        "greedy_num_interferences_evicted": None,
        "fast_num_stores": None, "fast_num_loads": None, "fast_num_folded": None,
        "spill_slots": None, "spill_metric_group": "",
        "cross_allocator_spill_comparable": False,
        "spill_count_verified": False, "spill_count_verified_source": "none",
        "zero_inference_applied": False, "zero_inference_reason": "",
        "zero_inference_witnesses": "",
        "llc_process_baseline_ms": None, "llc_wall_net_ms": None,
        "ra_pass_ms": None, "ra_pass_ms_samples": [], "ra_percent_of_total": None,
        "llc_total_timepasses_ms": None,
        "mir_path": "", "mir_pass": "", "stats_raw_path": "",
        "obj_path": "", "asm_path": "", "exe_path": "",
        "status": "pending", "error_log_path": "",
    }
    # Guarantee a column for every counter of every allocator in the matrix, so
    # the CSV shape does not depend on which runs happened to spill.
    for allocator in config["matrix"]["allocators"]:
        for column in sp.allocator_counter_fields(allocator).values():
            row.setdefault(column, None)
    return row


def run_case(
    spec: gen.KernelSpec,
    config: Dict[str, Any],
    env: Dict[str, Any],
    run_id: str,
    run_dir: Path,
    trials: int,
    input_size: int,
    runtime_trials: int,
    measure_runtime: bool = True,
) -> Dict[str, Any]:
    """Build + measure one case. Returns manifest/compile/runtime rows + evidence."""
    clang = str(env["tools"]["clang"].path)
    llc = str(env["tools"]["llc"].path)
    caps: cc.LlcCaps = env["caps"]

    case_dir = run_dir / "cases" / spec.case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    src = case_dir / f"{spec.case_id}.c"
    tc.write_text(src, spec.source_text)
    tc.write_json(case_dir / "manifest.json", spec.manifest_row())

    ll = case_dir / f"{spec.case_id}.ll"
    r_ir = cc.compile_to_ir(clang, src, ll, config, log_path=case_dir / "clang_ir.log")
    if not r_ir.ok:
        return {
            "manifest": _manifest_row(spec, src, ll if ll.exists() else None, None, None),
            "compile": [],
            "runtime": [],
            "fatal": f"clang IR generation failed rc={r_ir.returncode}: "
                     f"{(r_ir.stderr or '')[:600]}",
            "artifacts": {},
        }
    ir_sha = tc.sha256_file(ll)
    tc.write_text(case_dir / "ir.sha256", ir_sha + "  " + ll.name + "\n")

    # ---- harness objects (once per case dir; separate TU from the kernel) ----
    harness = cc.build_harness_object(clang, HERE / "src" / "bench_harness.c",
                                      case_dir / "build", config)
    ref_build = cc.build_harness_object(clang, HERE / "src" / "bench_harness.c",
                                        case_dir / "build", config,
                                        macro="CS323_EMIT_REF")
    fatal = ""
    if not harness["ok"]:
        fatal = f"harness build failed: {harness.get('error')}"
    elif not ref_build["ok"]:
        fatal = f"reference harness build failed: {ref_build.get('error')}"

    manifest_row = _manifest_row(spec, src, ll, ir_sha, None)
    compile_rows: List[Dict[str, Any]] = []
    runtime_rows: List[Dict[str, Any]] = []
    artifacts: Dict[str, Any] = {"ir": str(ll), "ir_sha256": ir_sha}

    if fatal:
        for alloc in config["matrix"]["allocators"]:
            row = blank_compile_row(spec.case_id, alloc, 0, spec.family, spec.level,
                                    ir_sha, spec.source_sha256, env["tools"], config)
            row.update({"run_id": run_id, "status": "failed", "error_log_path": ""})
            compile_rows.append(row)
        return {"manifest": manifest_row, "compile": compile_rows, "runtime": runtime_rows,
                "fatal": fatal, "artifacts": artifacts}

    # ---- per-allocator build ------------------------------------------------
    built: Dict[str, cc.CompileArtifacts] = {}
    stats_evidence: Dict[str, Dict[str, Any]] = {}
    for alloc in config["matrix"]["allocators"]:
        art = cc.build_case_binaries(
            clang, llc, caps, ll, alloc, case_dir / alloc, config,
            harness_obj=Path(harness["path"]),
            stats_json=case_dir / alloc / "stats.json",
            want_mir=True, want_stats=True, trials=trials,
        )
        built[alloc] = art
        stats_evidence[alloc] = art.__dict__.get("stats_evidence", {})
        mir_info = art.__dict__.get("mir_info", {})
        artifacts[f"{alloc}_mir_info"] = mir_info

        row = blank_compile_row(spec.case_id, alloc, 0, spec.family, spec.level,
                                ir_sha, spec.source_sha256, env["tools"], config)
        row.update({
            "run_id": run_id,
            "llc_wall_ms": art.llc_wall_ms[0] if art.llc_wall_ms else None,
            "llc_wall_ms_samples": art.llc_wall_ms,
            "llc_wall_ms_median": _median(art.llc_wall_ms),
            "llc_process_baseline_ms": env["baseline"].get("median_ms"),
            "llc_wall_net_ms": _net_median(art.llc_wall_ms,
                                           env["baseline"].get("median_ms")),
            "object_file_bytes": art.object_file_bytes,
            "text_section_bytes": art.text_section_bytes,
            "obj_path": _rel(art.obj_path, run_dir),
            "asm_path": _rel(art.asm_path, run_dir) if art.asm_path.exists() else "",
            "mir_path": _rel(art.mir_path, run_dir) if art.mir_path else "",
            "mir_post_ra_path": _rel(Path(mir_info["post_ra"]), run_dir)
            if mir_info.get("post_ra") else "",
            "mir_pass": mir_info.get("pre_pass") or "",
            "exe_path": art.__dict__.get("exe", ""),
            "status": art.status,
            "error_log_path": _rel(art.log_path, run_dir) if art.error else "",
        })

        # ---- spill metrics ------------------------------------------------
        # Two independent sources are recorded and never mixed:
        #   (a) LLVM's own -stats counters   -> greedy_num_*/fast_num_*/spill_slots
        #   (b) allocator-generated stack traffic in post-RA MIR (pre-PEI)
        #       -> mir_spill_stores/mir_spill_loads/mir_spill_slots
        # (a) requires an asserts-enabled LLVM; when absent the fields stay EMPTY.
        # (b) works on a release build and is the evidence actually usable here.
        ev = stats_evidence[alloc]
        row["stats_available"] = bool(ev.get("stats_available"))
        row["stats_source"] = ev.get("stats_source") or (ev.get("error") or "")[:300]
        if not row["stats_source"]:
            row["stats_source"] = "LLVM -stats requires an asserts-enabled build; unavailable"
        parsed: Optional[sp.StatsParse] = None
        if ev.get("stats_available"):
            raw_path = ev.get("stats_raw_path")
            if raw_path and Path(raw_path).exists():
                parsed = sp.parse_stats_file(Path(raw_path))
                row["stats_raw_path"] = _rel(Path(raw_path), run_dir)
            else:
                outs = ev.get("stats_stdout_path")
                if outs and Path(outs).exists():
                    parsed = sp.parse_stats_text(Path(outs).read_text(
                        encoding="utf-8", errors="replace"))
                    row["stats_raw_path"] = _rel(Path(outs), run_dir)
            if parsed is not None:
                # Universal counters (code quality) go to their own columns.
                for d in sp.STAT_DEFS:
                    if d.comparable_group == "code_quality":
                        val = parsed.stats.get(d.llvm_name)
                        if val is not None:
                            row[d.field] = (int(val) if isinstance(val, float)
                                            and val.is_integer() else val)
                # Allocator-specific counters go to <allocator>_<counter> columns.
                mapping = sp.allocator_counter_fields(alloc)
                for llvm_name, column in mapping.items():
                    val = parsed.stats.get(llvm_name)
                    if val is None:
                        continue
                    row[column] = (int(val) if isinstance(val, float)
                                   and val.is_integer() else val)

                # llc omits a Statistic line whose value is 0. Fill such counters
                # with a verified zero ONLY when witness counters prove the
                # allocator ran, and record that this was inferred, not printed.
                zero_ev = sp.infer_zeros_from_absence(parsed, alloc)
                if zero_ev["verified_zero"]:
                    mapping = sp.allocator_counter_fields(alloc)
                    for name in zero_ev["counters"]:
                        column = mapping.get(name)
                        if column and row.get(column) is None:
                            row[column] = 0
                    row["zero_inference_applied"] = True
                    row["zero_inference_reason"] = zero_ev["reason"]
                    row["zero_inference_witnesses"] = ",".join(
                        zero_ev.get("witnesses_present") or [])
                else:
                    row["zero_inference_applied"] = False
                    row["zero_inference_reason"] = zero_ev.get("reason", "")

                row["spill_metric_group"] = ",".join(
                    sp.spill_metric_for_allocator(alloc)) or ""
                row["spill_count_verified"] = sp.spill_count_verified(alloc, parsed)
                if parsed.warnings:
                    row["stats_source"] = (row["stats_source"] + " | warnings: "
                                           + "; ".join(parsed.warnings))[:400]
        else:
            for f in sp.NULL_STAT_FIELDS:
                row[f] = None

        pt = art.__dict__.get("pass_time_evidence", {}) or {}
        row["ra_pass_ms"] = pt.get("ra_pass_ms")
        row["ra_pass_ms_samples"] = pt.get("samples_ms") or []
        row["ra_percent_of_total"] = pt.get("percent_of_total")
        row["llc_total_timepasses_ms"] = pt.get("total_llc_ms")
        if not pt.get("available"):
            row["ra_pass_ms"] = None
            if pt.get("error"):
                row["stats_source"] = (row["stats_source"] + " | time-passes: "
                                       + pt["error"][:160])[:500]

        spill_ev = art.__dict__.get("mir_spill_evidence", {}) or {}
        row["mir_spill_stores"] = spill_ev.get("spill_stores")
        row["mir_spill_loads"] = spill_ev.get("spill_loads")
        row["mir_spill_slots"] = spill_ev.get("spill_slots")
        row["mir_spill_verified"] = bool(spill_ev.get("verified"))
        row["mir_spill_source"] = spill_ev.get("source", "")
        if spill_ev.get("error"):
            row["stats_source"] = (row["stats_source"] + " | MIR: " + spill_ev["error"])[:400]
        # `spill_count_verified` is reserved for LLVM's own counters and therefore
        # stays False when only MIR evidence exists. The MIR signal is reported in
        # its own columns with its own `mir_spill_verified` flag so that B/C can
        # never mistake one source for the other.
        row["spill_count_verified_source"] = (
            "llvm_stats" if row["spill_count_verified"] else
            ("mir_post_ra" if spill_ev.get("verified") else "none"))
        row["cross_allocator_spill_comparable"] = False
        compile_rows.append(row)

    # ---- MIR pressure evidence ---------------------------------------------
    mir_evidence: Dict[str, Any] = {}
    for alloc, art in built.items():
        if art.mir_path:
            ana = pc.analyze_mir_file(art.mir_path, prefer_function="kernel")
            mir_evidence[alloc] = ana
    # Pick the case-level evidence from greedy (the default allocator).
    primary = mir_evidence.get("greedy") or next(iter(mir_evidence.values()), None)
    manifest_row.update(_pressure_fields(primary, case_dir, run_dir))

    # ---- runtime ------------------------------------------------------------
    if not measure_runtime:
        return {"manifest": manifest_row, "compile": compile_rows,
                "runtime": runtime_rows, "fatal": "", "artifacts": artifacts}

    ref_exe = case_dir / "build" / "reference"
    ref_link = cc.link(clang, [Path(built[next(iter(built))].obj_path),
                              Path(ref_build["path"])], ref_exe,
                       log_path=case_dir / "build" / "ref_link.log")
    expected: Optional[int] = None
    ref_note = ""
    if ref_link.ok:
        rc = br.reference_checksum(ref_exe, spec.seed, input_size,
                                   case_dir / "runtime" / "reference")
        expected = rc.get("checksum")
        ref_note = rc.get("error", "")
    else:
        ref_note = "reference binary link failed: " + (ref_link.stderr or "")[:300]

    rt_cfg = config["runtime"]
    rt_dir = case_dir / "runtime"
    order = br.interleaved_order([spec.case_id], list(built.keys()), runtime_trials,
                                 seed=0xC0FFEE ^ spec.seed)
    order_counter = 0
    per_exe = {a: Path(built[a].__dict__.get("exe", "")) for a in built}
    for case_id, alloc, trial in order:
        exe = per_exe.get(alloc)
        idx = order_counter
        order_counter += 1
        if exe is None or not exe.exists():
            runtime_rows.append({
                "run_id": run_id, "case_id": case_id, "allocator": alloc,
                "trial": trial, "order_index": idx,
                "input_seed": spec.seed, "input_seed_label": f"kernel_seed_{spec.seed}",
                "input_size": input_size, "calls": None, "elapsed_ns": None,
                "ns_per_call": None, "cycles": None, "cycles_per_call": None,
                "ns_per_call_median": None,
                "checksum": None, "reference_checksum": expected,
                "checksum_matches_reference": False,
                "valid": False, "status": "failed",
                "error_log_path": "", "timeout_flag": False,
                "raw_stdout_path": "", "family": spec.family, "level": spec.level,
            })
            continue
        sample = br.run_trial(
            exe=exe, input_seed=spec.seed, input_size=input_size,
            warmup_calls=rt_cfg["warmup_calls"], calls=1, trial=trial,
            order_index=idx, target_sample_ns=rt_cfg["target_sample_ns"],
            log_dir=rt_dir / alloc, timeout_s=rt_cfg["timeout_s"],
            max_calls=rt_cfg["max_calls"],
        )
        matches = (expected is not None and sample.checksum is not None
                   and sample.checksum == expected)
        runtime_rows.append({
            "run_id": run_id, "case_id": case_id, "allocator": alloc,
            "trial": trial, "order_index": idx,
            "input_seed": spec.seed, "input_seed_label": f"kernel_seed_{spec.seed}",
            "input_size": input_size, "calls": sample.calls,
            "elapsed_ns": sample.elapsed_ns, "ns_per_call": sample.ns_per_call,
            "cycles": sample.cycles, "cycles_per_call": sample.cycles_per_call,
            "ns_per_call_median": None, "checksum": sample.checksum,
            "reference_checksum": expected,
            "checksum_matches_reference": matches,
            "valid": sample.valid and matches,
            "status": sample.status if (sample.valid and matches) else
                      ("checksum_mismatch" if sample.valid else sample.status),
            "error_log_path": _rel(Path(sample.error_log_path), run_dir)
            if sample.error_log_path else "",
            "timeout_flag": sample.timeout,
            "raw_stdout_path": _rel(Path(sample.raw_stdout_path), run_dir)
            if sample.raw_stdout_path else "",
            "family": spec.family, "level": spec.level,
        })
    # Median per (case, allocator) repeated on each row so C can group without extras.
    medians = _group_medians(runtime_rows, "ns_per_call")
    for row in runtime_rows:
        row["ns_per_call_median"] = medians.get((row["case_id"], row["allocator"]))
    artifacts["reference_checksum"] = expected
    artifacts["reference_note"] = ref_note
    artifacts["ref_exe"] = str(ref_exe) if ref_link.ok else ""

    return {"manifest": manifest_row, "compile": compile_rows, "runtime": runtime_rows,
            "fatal": "", "artifacts": artifacts}


def _chart_ready_aggregates(compile_rows: List[Dict[str, Any]],
                            runtime_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pre-aggregated, plot-ready series so C does not re-derive statistics.

    Every entry carries `n` and a spread measure, so a chart cannot accidentally
    present a point estimate as if it were exact. Nothing is computed here that
    is not also derivable from the CSVs - this is a convenience layer.
    """
    import statistics as _st

    def _agg(values: List[float]) -> Dict[str, Any]:
        if not values:
            return {"n": 0, "mean": None, "median": None, "sd": None,
                    "min": None, "max": None}
        return {
            "n": len(values),
            "mean": round(_st.mean(values), 4),
            "median": round(_st.median(values), 4),
            "sd": round(_st.stdev(values), 4) if len(values) > 1 else 0.0,
            "min": round(min(values), 4),
            "max": round(max(values), 4),
        }

    # ---- compile-side series, keyed by (family, level, allocator) -----------
    compile_series: Dict[str, Dict[str, Any]] = {}
    buckets: Dict[Tuple[str, str, str], Dict[str, List[float]]] = {}
    for r in compile_rows:
        key = (r.get("family", ""), r.get("level", ""), r.get("allocator", ""))
        b = buckets.setdefault(key, {})
        alloc = r.get("allocator", "")

        def add(name: str, value: Any) -> None:
            if value in (None, "", "None"):
                return
            try:
                b.setdefault(name, []).append(float(value))
            except (TypeError, ValueError):
                return

        add("ra_pass_ms", r.get("ra_pass_ms"))
        add("text_section_bytes", r.get("text_section_bytes"))
        add("object_file_bytes", r.get("object_file_bytes"))
        add("llc_wall_net_ms", r.get("llc_wall_net_ms"))
        add("frame_size_bytes", r.get("frame_size_bytes"))
        add("machine_instrs", r.get("machine_instrs"))
        add("spill_count", r.get(f"{alloc}_num_spills") or r.get("fast_num_stores"))
        add("reload_count", r.get(f"{alloc}_num_reloads") or r.get("fast_num_loads"))
        add("spill_slots", r.get(f"{alloc}_num_spill_slots") or r.get("spill_slots"))
        add("spilled_live_ranges", r.get(f"{alloc}_num_spilled_live_ranges"))

    for (fam, lvl, alloc), series in sorted(buckets.items()):
        compile_series[f"{fam}/{lvl}/{alloc}"] = {
            name: _agg(vals) for name, vals in sorted(series.items())
        }

    # ---- runtime series, keyed by (case, allocator) -------------------------
    rt: Dict[Tuple[str, str], List[float]] = {}
    meta: Dict[Tuple[str, str], Dict[str, str]] = {}
    for r in runtime_rows:
        # Rows may come straight from a CSV, where booleans are the strings
        # "True"/"False" - so normalise instead of relying on truthiness.
        valid = r.get("valid")
        if isinstance(valid, str):
            valid = valid.strip().lower() == "true"
        if not valid:
            continue
        try:
            value = float(r.get("ns_per_call"))
        except (TypeError, ValueError):
            continue
        key = (r["case_id"], r["allocator"])
        rt.setdefault(key, []).append(value)
        meta.setdefault(key, {"family": r.get("family", ""),
                              "level": r.get("level", "")})

    runtime_series: Dict[str, Dict[str, Any]] = {}
    for (case_id, alloc), vals in sorted(rt.items()):
        ci = br.bootstrap_ci(vals)
        runtime_series[f"{case_id}/{alloc}"] = {
            **_agg(vals),
            "ci95_low": ci["ci_low"],
            "ci95_high": ci["ci_high"],
            **meta[(case_id, alloc)],
        }

    return {
        "generated_for": "member C - plot-ready aggregates",
        "notes": [
            "Every point carries n and sd; do not plot the mean without a spread.",
            "spill_count uses the allocator's native counter; Fast uses "
            "NumStores, which is a DIFFERENT metric from Greedy's NumSpills. "
            "Never put Fast and non-Fast spill counts on one axis without saying so.",
            "frame_size_bytes is allocator-independent and safe to compare directly.",
            "ra_pass_ms is the median allocator-pass wall time per build "
            "(five samples in the main run). Use its group median to compare allocators. "
            "llc_wall_net_ms is a separate baseline-adjusted whole-process time.",
        ],
        "compile_series": compile_series,
        "runtime_series": runtime_series,
    }


def _runtime_statistics(runtime_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Per (case, allocator) median with bootstrap CI, plus a paired ratio test.

    This is what turns "fast/greedy = 1.004" into a defensible statement: if the
    ratio's 95% interval contains 1.0, the difference is not separable from noise
    at this sample size and must not be reported as an effect.
    """
    groups: Dict[Tuple[str, str], List[float]] = {}
    cycles: Dict[Tuple[str, str], List[float]] = {}
    for r in runtime_rows:
        valid = r.get("valid")
        if isinstance(valid, str):
            valid = valid.strip().lower() == "true"
        if not valid:
            continue
        key = (r["case_id"], r["allocator"])
        if isinstance(r.get("ns_per_call"), (int, float)):
            groups.setdefault(key, []).append(float(r["ns_per_call"]))
        if isinstance(r.get("cycles_per_call"), (int, float)):
            cycles.setdefault(key, []).append(float(r["cycles_per_call"]))

    per_group: Dict[str, Any] = {}
    for (case_id, alloc), vals in sorted(groups.items()):
        ci = br.bootstrap_ci(vals)
        cvals = cycles.get((case_id, alloc), [])
        cci = br.bootstrap_ci(cvals) if cvals else None
        per_group[f"{case_id}/{alloc}"] = {
            "n": ci["n"],
            "median_ns_per_call": ci["median"],
            "ci95_low": ci["ci_low"],
            "ci95_high": ci["ci_high"],
            "min": min(vals) if vals else None,
            "max": max(vals) if vals else None,
            "median_cycles_per_call": cci["median"] if cci else None,
            "cycles_ci95_low": cci["ci_low"] if cci else None,
            "cycles_ci95_high": cci["ci_high"] if cci else None,
        }

    comparisons: Dict[str, Any] = {}
    cases = sorted({c for c, _a in groups})
    for case_id in cases:
        g = groups.get((case_id, "greedy"))
        f = groups.get((case_id, "fast"))
        if not g or not f:
            continue
        n = min(len(g), len(f))
        test = br.paired_ratio_test(g[:n], f[:n])
        comparisons[case_id] = {
            "fast_over_greedy_ratio": test["ratio"],
            "ci95_low": test["ci_low"],
            "ci95_high": test["ci_high"],
            "includes_one": test["includes_one"],
            "n_pairs": test["n"],
            "interpretation": test.get("interpretation"),
        }

    significant = [c for c, v in comparisons.items() if v.get("includes_one") is False]
    return {
        "method": ("percentile bootstrap over per-trial ns/call, 2000 resamples, "
                   "fixed seed; paired fast/greedy ratio resampled per case"),
        "per_group": per_group,
        "fast_vs_greedy": comparisons,
        "cases_with_separable_difference": significant,
        "cases_indistinguishable_from_noise": [
            c for c, v in comparisons.items() if v.get("includes_one") is True],
        "caution": ("Ratios whose interval contains 1.0 must be reported as "
                    "'no detectable difference', not as a small speed-up or "
                    "slow-down."),
    }


def _group_medians(rows: List[Dict[str, Any]], field: str) -> Dict[Tuple[str, str], Optional[float]]:
    buckets: Dict[Tuple[str, str], List[float]] = {}
    for r in rows:
        v = r.get(field)
        if r.get("valid") and isinstance(v, (int, float)):
            buckets.setdefault((r["case_id"], r["allocator"]), []).append(float(v))
    return {k: _median(v) for k, v in buckets.items()}


def _net_median(samples: Sequence[float],
                baseline_ms: Optional[float]) -> Optional[float]:
    """Median llc wall time with the measured fixed process cost removed.

    Reported alongside (never instead of) the raw value: a negative result means
    the measurement was dominated by process start-up and is recorded as NULL
    rather than clamped to zero.
    """
    med = _median(list(samples))
    if med is None or baseline_ms is None:
        return None
    net = med - float(baseline_ms)
    return round(net, 4) if net > 0 else None


def _median(vals: Sequence[float]) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 else 0.5 * (s[mid - 1] + s[mid])


def _rel(path: Optional[Path], root: Path) -> str:
    if path is None:
        return ""
    try:
        return str(Path(path).resolve().relative_to(root.resolve()))
    except (ValueError, OSError):
        return str(path)


def _manifest_row(spec: gen.KernelSpec, src: Path, ll: Optional[Path],
                  ir_sha: Optional[str], pressure: Optional[Dict[str, Any]]
                  ) -> Dict[str, Any]:
    row = {
        "case_id": spec.case_id, "family": spec.family, "level": spec.level,
        "target_pressure": spec.target_pressure, "seed": spec.seed,
        "source_path": str(src), "source_sha256": spec.source_sha256,
        "ir_path": str(ll) if ll else "",
        "ir_sha256": ir_sha or "",
        "pressure_verified": False, "measured_pressure": None,
        "pressure_method": pc.LEVEL_NONE, "pressure_evidence_path": "",
        "pressure_confidence": "none",
        "pressure_units": None,
        "params_json": json.dumps(spec.params, sort_keys=True),
    }
    row.update(_pressure_fields(pressure, None, None))
    return row


def _pressure_fields(ev: Optional[Dict[str, Any]], case_dir: Optional[Path],
                     run_dir: Optional[Path]) -> Dict[str, Any]:
    if not ev:
        return {}
    path = ev.get("pressure_evidence_path")
    if path and run_dir is not None:
        try:
            path = _rel(Path(path), run_dir)
        except Exception:
            pass
    return {
        "pressure_verified": bool(ev.get("pressure_verified")),
        "measured_pressure": ev.get("measured_pressure"),
        "pressure_method": ev.get("pressure_method") or pc.LEVEL_NONE,
        "pressure_evidence_path": path or "",
        "pressure_confidence": ev.get("pressure_confidence") or "none",
        "pressure_units": ev.get("pressure_units"),
    }


# ---------------------------------------------------------------------------
# runs: smoke / full
# ---------------------------------------------------------------------------
def _prepare_run_dir(mode: str) -> Tuple[str, Path]:
    run_id = f"{mode}_{tc.run_stamp()}"
    run_dir = RAW / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_id, run_dir


MANIFEST_COLS = vr.REQUIRED_MANIFEST + vr.EXTRA_MANIFEST
COMPILE_COLS = vr.REQUIRED_COMPILE + vr.EXTRA_COMPILE
RUNTIME_COLS = vr.REQUIRED_RUNTIME + vr.EXTRA_RUNTIME


def _export(run_id: str, run_dir: Path, manifest: List[Dict[str, Any]],
            compile_rows: List[Dict[str, Any]], runtime_rows: List[Dict[str, Any]],
            env: Dict[str, Any], extra: Dict[str, Any]) -> Path:
    run_export = EXPORTS / "runs" / run_id
    write_csv_file(run_export / "manifest.csv", MANIFEST_COLS, manifest)
    write_csv_file(run_export / "compile_results.csv", COMPILE_COLS, compile_rows)
    write_csv_file(run_export / "runtime_results.csv", RUNTIME_COLS, runtime_rows)

    # Metadata that describes the run rather than the rows. These are produced
    # LATER (run_summary/validation are written after this function returns), so
    # `finalize_run_export()` copies them into the snapshot once they exist.
    tc.write_text(run_export / "RAW_RUN_DIR.txt", str(run_dir) + "\n")

    # refresh data/exports/latest from the snapshot
    _sync_latest(run_export)
    return run_export


#: Files that belong to a run's immutable snapshot in addition to the three CSVs.
SNAPSHOT_METADATA = (
    "environment.json",
    "toolchain_probe.json",
    "run_summary.json",
    "validation_report.json",
    "chart_data.json",
    "RAW_RUN_DIR.txt",
)


def _sync_latest(run_export: Path) -> None:
    """Replace data/exports/latest with a copy of one run snapshot.

    `latest/` is a convenience mirror; the snapshot under `runs/<run_id>/` is the
    archival record. Copying rather than regenerating keeps the two byte-identical
    so a reader can verify an archived run against what was published.
    """
    if LATEST.exists():
        shutil.rmtree(LATEST)
    LATEST.mkdir(parents=True, exist_ok=True)
    for src in sorted(run_export.iterdir()):
        if src.is_file():
            shutil.copy2(src, LATEST / src.name)


def finalize_run_export(run_export: Path, run_dir: Path) -> List[str]:
    """Copy the late-generated metadata into the snapshot, then refresh latest.

    `run_summary.json`, `validation_report.json` and `chart_data.json` cannot be
    written by `_export()` because they depend on statistics computed after it
    runs. This function completes the snapshot so that `runs/<run_id>/` is a
    self-contained, immutable record rather than three bare CSVs.

    Returns the list of file names that were added.
    """
    added: List[str] = []
    for name in SNAPSHOT_METADATA:
        candidate = run_dir / name
        if candidate.exists() and candidate.is_file():
            shutil.copy2(candidate, run_export / name)
            added.append(name)
    _sync_latest(run_export)
    return added


def execute_run(config: Dict[str, Any], mode: str, smoke: bool = False) -> int:
    run_id, run_dir = _prepare_run_dir(mode)
    print("=" * 78)
    print(f"CS323 register-allocation experiment — {mode.upper()}  (run_id={run_id})")
    print("=" * 78)

    env = discover_environment(config, run_dir)
    tools, caps = env["tools"], env["caps"]
    print(f"clang : {tools['clang'].path}  ({tools['clang'].version})")
    print(f"llc   : {tools['llc'].path}  ({tools['llc'].version})")
    print(f"caps  : regalloc={caps.regalloc_values} stats={caps.supports_stats_flag}"
          f"({caps.stats_flag_name or '-'}) stop-before_ok="
          f"{[k for k, v in caps.stop_before.items() if v]}")
    tc.write_json(run_dir / "toolchain_probe.json", caps.as_dict())

    tc.write_json(run_dir / "environment.json",
                  tc.environment_snapshot(tools, config, config["target"],
                                          {"run_id": run_id, "mode": mode,
                                           "llc_caps": caps.as_dict(),
                                           "llc_process_baseline": env["baseline"],
                                           "llvm_stats_capability": {
                                               "supports_stats_flag": caps.supports_stats_flag,
                                               "stats_flag_name": caps.stats_flag_name,
                                               "supports_save_stats": caps.supports_save_stats,
                                               "probe_output_head": (caps.stats_probe_output or "")[:800],
                                               "notes": caps.notes,
                                               "consequence": (
                                                   "LLVM counter columns stay empty; "
                                                   "MIR stack-traffic columns carry the "
                                                   "spill signal"),
                                               "remedy": "scripts/install_assert_llvm.sh",
                                           }}))

    mcfg = config["matrix"]
    if smoke:
        scfg = config["smoke"]
        specs = [gen.generate(scfg["family"], lvl, int(mcfg["level_pressure"][lvl]),
                              int(scfg["seed"])) for lvl in scfg["levels"]]
        trials = int(scfg.get("trials", 3))
        runtime_trials = int(scfg.get("trials", 3))
        input_size = int(scfg.get("input_size", 512))
    else:
        specs = gen.build_matrix(mcfg["families"], mcfg["levels"],
                                 mcfg["level_pressure"], mcfg["seeds"])
        trials = int(config["codegen"]["llc_timing_trials"])
        runtime_trials = int(config["runtime"]["trials"])
        input_size = int(config["runtime"]["input_size"])

    print(f"cases : {len(specs)}   llc timing trials/case: {trials}   "
          f"runtime trials/case: {runtime_trials}   input_size: {input_size}")
    print("-" * 78)

    manifest: List[Dict[str, Any]] = []
    compile_rows: List[Dict[str, Any]] = []
    runtime_rows: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    evidence: List[Dict[str, Any]] = []

    t_start = time.time()
    for i, spec in enumerate(specs, 1):
        print(f"[{i:2d}/{len(specs)}] {spec.case_id} "
              f"(target_pressure={spec.target_pressure}, seed={spec.seed}) ...",
              end="", flush=True)
        t0 = time.time()
        try:
            res = run_case(spec, config, env, run_id, run_dir, trials,
                           input_size, runtime_trials, measure_runtime=True)
        except Exception as exc:  # keep going: one bad case must not kill the run
            tb = traceback.format_exc()
            tc.write_text(run_dir / "cases" / spec.case_id / "exception.txt", tb)
            failures.append({"case_id": spec.case_id, "error": f"{exc}", "traceback": tb})
            print(f" EXCEPTION: {exc}")
            continue
        manifest.append(res["manifest"])
        compile_rows.extend(res["compile"])
        runtime_rows.extend(res["runtime"])
        evidence.append({"case_id": spec.case_id,
                         "pressure_verified": res["manifest"].get("pressure_verified"),
                         "measured_pressure": res["manifest"].get("measured_pressure"),
                         "method": res["manifest"].get("pressure_method"),
                         "mir": res["manifest"].get("pressure_evidence_path"),
                         "artifacts": res.get("artifacts", {})})
        if res.get("fatal"):
            failures.append({"case_id": spec.case_id, "error": res["fatal"]})
            print(f" FAILED: {res['fatal'][:160]}")
        else:
            ok_rt = sum(1 for r in res["runtime"] if r.get("valid"))
            print(f" ok ({time.time() - t0:.1f}s, {ok_rt}/{len(res['runtime'])} "
                  f"valid runtime samples, pressure={res['manifest'].get('measured_pressure')})")
            for r in res["compile"]:
                if r.get("status") != "ok":
                    failures.append({"case_id": spec.case_id,
                                     "allocator": r.get("allocator"),
                                     "error": f"compile status={r.get('status')}",
                                     "log": r.get("error_log_path", "")})

    elapsed = time.time() - t_start

    # ---- export ------------------------------------------------------------
    run_export = _export(run_id, run_dir, manifest, compile_rows, runtime_rows, env,
                         {"mode": mode, "elapsed_s": elapsed, "failures": failures})

    # ---- validate ----------------------------------------------------------
    report = vr.validate(LATEST, min_trials=1 if smoke else
                         max(1, min(3, runtime_trials)))
    tc.write_json(run_dir / "validation_report.json", report)
    tc.write_json(LATEST / "validation_report.json", report)

    # ---- summary -----------------------------------------------------------
    n_compile_ok = sum(1 for r in compile_rows if r.get("status") == "ok")
    n_runtime = len(runtime_rows)
    n_runtime_valid = sum(1 for r in runtime_rows if r.get("valid"))
    n_verified_pressure = sum(1 for m in manifest if m.get("pressure_verified"))
    n_stats = sum(1 for r in compile_rows if r.get("stats_available"))
    n_spill_verified = sum(1 for r in compile_rows if r.get("spill_count_verified"))
    checksums: Dict[Tuple[str, str], set] = {}
    for r in runtime_rows:
        if r.get("valid"):
            checksums.setdefault((r["case_id"], r["allocator"]), set()).add(r.get("checksum"))
    checksum_groups = {(c, a): sorted(v) for (c, a), v in checksums.items()}

    # ---- statistical comparison (resolves "is this effect or noise?") --------
    stats_block = _runtime_statistics(runtime_rows)

    summary = {
        "run_id": run_id,
        "mode": mode,
        "timestamp_utc": tc.utc_stamp(),
        "elapsed_seconds": round(elapsed, 2),
        "toolchain": {k: v.as_dict() for k, v in tools.items()},
        "llc_caps": caps.as_dict(),
        "counts": {
            "cases": len(specs),
            "manifest_rows": len(manifest),
            "compile_rows": len(compile_rows),
            "compile_ok": n_compile_ok,
            "compile_failed": len(compile_rows) - n_compile_ok,
            "runtime_rows": n_runtime,
            "runtime_valid": n_runtime_valid,
            "runtime_invalid": n_runtime - n_runtime_valid,
            "stats_available_rows": n_stats,
            "spill_count_verified_rows": n_spill_verified,
            "pressure_verified_cases": n_verified_pressure,
        },
        "evidence_levels": {
            "pressure": {
                "verified": n_verified_pressure,
                "of_total": len(manifest),
                "meaning": "machine-level peak live virtual registers from pre-RA MIR "
                           "dataflow" if n_verified_pressure else
                           "NOT VERIFIED — target_pressure remains a generator parameter",
            },
            "spill": {
                "rows_with_stats": n_stats,
                "rows_with_verified_native_counters": n_spill_verified,
                "cross_allocator_comparable": False,
                "why_not_comparable": "Greedy NumSpills/NumReloads (InlineSpiller) and "
                                      "Fast NumStores/NumLoads (RegAllocFast) count "
                                      "different events (see docs/metrics_and_limitations.md)",
            },
            "code_size": {
                "object_file_bytes": "entire .o file (includes headers/relocations)",
                "text_section_bytes": "machine code sections only (.text*)",
            },
            "timing": {
                "llc_wall_ms": "whole llc process wall clock, NOT the RA pass",
                "ns_per_call": "monotonic-clock batch timing of the kernel only, "
                               "process startup excluded",
            },
        },
        "runtime_statistics": stats_block,
        "checksums": {f"{c}/{a}": v for (c, a), v in checksum_groups.items()},
        "failures": failures,
        "missing_statistics": [
            {"case_id": r["case_id"], "allocator": r["allocator"],
             "stats_source": r.get("stats_source", "")}
            for r in compile_rows if not r.get("stats_available")
        ][:50],
        "files": {
            "run_dir": str(run_dir),
            "exports": str(run_export),
            "latest": str(LATEST),
            "manifest_csv": str(LATEST / "manifest.csv"),
            "compile_csv": str(LATEST / "compile_results.csv"),
            "runtime_csv": str(LATEST / "runtime_results.csv"),
            "environment_json": str(run_dir / "environment.json"),
            "validation_report": str(run_dir / "validation_report.json"),
        },
        "validation": {"ok": report["ok"],
                       "error_count": report["error_count"],
                       "warning_count": report["warning_count"],
                       "failed_checks": report["failed"]},
        "partial_success": bool(failures) or report["error_count"] > 0,
    }
    # ---- chart-ready aggregates for C ---------------------------------------
    chart = _chart_ready_aggregates(compile_rows, runtime_rows)
    tc.write_json(run_dir / "chart_data.json", chart)
    tc.write_json(run_dir / "run_summary.json", summary)

    # Everything a run needs is now on disk. Complete the immutable snapshot
    # (runs/<run_id>/) and mirror it to latest/ so the two stay byte-identical.
    snapshot_files = finalize_run_export(run_export, run_dir)

    # ---- console report ----------------------------------------------------
    print("-" * 78)
    print(f"elapsed              : {elapsed:.1f}s")
    print(f"cases                : {len(specs)}")
    print(f"compile rows ok      : {n_compile_ok}/{len(compile_rows)}")
    print(f"runtime rows valid   : {n_runtime_valid}/{n_runtime}")
    print(f"stats available      : {n_stats}/{len(compile_rows)} compile rows")
    print(f"spill count verified : {n_spill_verified}/{len(compile_rows)} compile rows")
    print(f"pressure verified    : {n_verified_pressure}/{len(manifest)} cases")
    print(f"validation           : ok={report['ok']} errors={report['error_count']} "
          f"warnings={report['warning_count']}")
    if report["failed"]:
        print(f"failed checks        : {report['failed']}")
    for chk in report["checks"]:
        if not chk["ok"]:
            print(f"  [{chk['severity']}] {chk['name']}: {chk['detail']}")
    print(f"failures             : {len(failures)}")
    for f in failures[:10]:
        print(f"  - {f}")
    print("-" * 78)
    print(f"snapshot files: {len(snapshot_files)} -> "
          f"{', '.join(snapshot_files) or '(none)'}")
    print(f"exports       : {run_export}")
    print(f"latest        : {LATEST}")
    print(f"raw run dir   : {run_dir}")
    print(f"summary       : {run_dir / 'run_summary.json'}")
    print("=" * 78)

    if not report["ok"] or failures:
        print("RESULT: PARTIAL SUCCESS — see failed checks / failures above "
              "and run_summary.json")
        return 2
    print("RESULT: SUCCESS")
    return 0


# ---------------------------------------------------------------------------
# ablation: register-file size (optional, additive experiment)
# ---------------------------------------------------------------------------
def cmd_ablation(config: Dict[str, Any]) -> int:
    """Causal test: same IR, fewer registers -> more spilling?

    Compiles each case for two targets that differ only in register-file size
    (x86_64 = 16 GPRs, i386 = 8 GPRs) and reports spill counts side by side.
    Results go to data/exports/ablation/ and are NEVER merged into the main
    matrix, because the target triple differs.
    """
    acfg = config.get("ablation", {})
    if not acfg.get("enabled"):
        print("ablation disabled in config")
        return 0

    run_id, run_dir = _prepare_run_dir("ablation")
    print("=" * 78)
    print(f"CS323 register-file ablation  (run_id={run_id})")
    print("=" * 78)
    env = discover_environment(config, run_dir)
    tools, caps = env["tools"], env["caps"]
    print(f"llc: {tools['llc'].path}")

    variants = acfg["variants"]
    specs = []
    for fam in acfg["families"]:
        for lvl in acfg["levels"]:
            k = config["matrix"]["level_pressure"][lvl]
            for seed in acfg["seeds"]:
                specs.append(gen.generate(fam, lvl, int(k), int(seed)))

    rows: List[Dict[str, Any]] = []
    total = len(specs) * len(variants) * len(acfg["allocators"])
    done = 0
    for spec in specs:
        case_dir = run_dir / "cases" / spec.case_id
        case_dir.mkdir(parents=True, exist_ok=True)
        src_path = case_dir / f"{spec.case_id}.c"
        tc.write_text(src_path, spec.source_text)
        ll = case_dir / f"{spec.case_id}.ll"
        r_ir = cc.compile_to_ir(str(tools["clang"].path), src_path, ll, config,
                                log_path=case_dir / "clang_ir.log")
        if not r_ir.ok:
            print(f"  {spec.case_id}: IR generation failed, skipping")
            continue
        ir_sha = tc.sha256_file(ll)

        for variant in variants:
            run_cfg = dict(config)
            run_cfg["_target_override"] = {
                "triple": variant["triple"], "cpu": variant["cpu"],
                "features": variant.get("features", ""), "pin_target": True,
            }
            for alloc in acfg["allocators"]:
                done += 1
                out_dir = case_dir / f"{variant['name']}_{alloc}"
                out_dir.mkdir(parents=True, exist_ok=True)
                obj = out_dir / f"{alloc}.o"
                res = cc.run_llc(str(tools["llc"].path), ll, obj, alloc, run_cfg)
                row: Dict[str, Any] = {
                    "run_id": run_id, "case_id": spec.case_id,
                    "family": spec.family, "level": spec.level,
                    "seed": spec.seed, "target_pressure": spec.target_pressure,
                    "ir_sha256": ir_sha, "variant": variant["name"],
                    "target_triple": variant["triple"], "target_cpu": variant["cpu"],
                    "register_file_note": variant.get("note", ""),
                    "allocator": alloc, "status": "ok" if res.ok else "failed",
                    "error": "" if res.ok else (res.stderr or "")[:300],
                    "object_file_bytes": None, "text_section_bytes": None,
                    "greedy_num_spills": None, "greedy_num_reloads": None,
                    "spill_slots": None, "frame_size_bytes": None,
                    "machine_instrs": None, "ra_pass_ms": None,
                    "stats_available": False,
                }
                if res.ok:
                    row["object_file_bytes"] = obj.stat().st_size
                    row["text_section_bytes"] = tc.text_section_bytes(
                        cc._size_tool_path(), obj)
                    stats = cc.emit_stats(
                        str(tools["llc"].path), ll, alloc, run_cfg,
                        caps, obj, out_dir / "stats.json", out_dir)
                    if stats.get("stats_available") and stats.get("stats_stdout_path"):
                        txt = Path(stats["stats_stdout_path"]).read_text(
                            encoding="utf-8", errors="replace")
                        parsed = sp.parse_stats_text(txt)
                        if parsed.present:
                            row["stats_available"] = True
                            mapping = sp.allocator_counter_fields(alloc)
                            for llvm_name, column in mapping.items():
                                val = parsed.stats.get(llvm_name)
                                if val is not None:
                                    row[column] = (int(val) if float(val).is_integer()
                                                   else val)
                            for d in sp.STAT_DEFS:
                                if d.comparable_group == "code_quality":
                                    v = parsed.stats.get(d.llvm_name)
                                    if v is not None:
                                        row[d.field] = (int(v) if float(v).is_integer()
                                                        else v)
                            zero = sp.infer_zeros_from_absence(parsed, alloc)
                            if zero["verified_zero"]:
                                for name in zero["counters"]:
                                    col = mapping.get(name)
                                    if col and row.get(col) is None:
                                        row[col] = 0
                    pt = cc.measure_pass_times(
                        str(tools["llc"].path), ll, alloc, run_cfg, out_dir, repeats=2)
                    row["ra_pass_ms"] = pt.get("ra_pass_ms")
                rows.append(row)
                print(f"  [{done}/{total}] {spec.case_id} {variant['name']} {alloc}: "
                      f"spills={row.get('greedy_num_spills')} "
                      f"frame={row.get('frame_size_bytes')}")

    out_dir = EXPORTS / "ablation"
    out_dir.mkdir(parents=True, exist_ok=True)
    cols = ["run_id", "case_id", "family", "level", "seed", "target_pressure",
            "variant", "target_triple", "target_cpu", "register_file_note",
            "allocator", "greedy_num_spills", "greedy_num_reloads", "spill_slots",
            "frame_size_bytes", "machine_instrs", "text_section_bytes",
            "object_file_bytes", "ra_pass_ms", "stats_available", "ir_sha256",
            "status", "error"]
    n = write_csv_file(out_dir / "ablation_results.csv", cols, rows)
    tc.write_json(out_dir / "ablation_summary.json", {
        "run_id": run_id, "rows": n,
        "purpose": acfg.get("purpose"), "variants": variants,
        "caution": ("Rows here use different target triples and must NOT be mixed "
                    "into the main matrix CSVs."),
    })
    # Snapshot the metadata next to the CSV so the ablation is as traceable as
    # the main matrix (environment, probe and summary travel with the numbers).
    abl_snapshot = EXPORTS / "runs" / run_id
    abl_snapshot.mkdir(parents=True, exist_ok=True)
    for name in ("ablation_results.csv", "ablation_summary.json"):
        shutil.copy2(out_dir / name, abl_snapshot / name)
    for name in ("environment.json", "toolchain_probe.json"):
        srcf = run_dir / name
        if srcf.exists():
            shutil.copy2(srcf, abl_snapshot / name)
    tc.write_text(abl_snapshot / "RAW_RUN_DIR.txt", str(run_dir) + "\n")

    print("-" * 78)
    _print_ablation_table(rows)
    print(f"\nexport  : {out_dir / 'ablation_results.csv'}  ({n} rows)")
    print(f"snapshot: {abl_snapshot}")
    print(f"raw     : {run_dir}")
    return 0


def _print_ablation_table(rows: List[Dict[str, Any]]) -> None:
    """Side-by-side spills per (level, variant) so the causal effect is visible."""
    import statistics as _st
    buckets: Dict[Tuple[str, str], List[float]] = {}
    frames: Dict[Tuple[str, str], List[float]] = {}
    for r in rows:
        if r.get("status") != "ok":
            continue
        key = (r["level"], r["variant"])
        if r.get("greedy_num_spills") is not None:
            buckets.setdefault(key, []).append(float(r["greedy_num_spills"]))
        if r.get("frame_size_bytes") is not None:
            frames.setdefault(key, []).append(float(r["frame_size_bytes"]))
    variants = sorted({k[1] for k in buckets})
    if not variants:
        print("no ablation data")
        return
    # Baseline first so the "fewer registers" column is always last and the
    # printed ratio reads as (fewer-register spills) / (baseline spills).
    base_variant = variants[0]
    print(f"{'level':8s} " + " ".join(f"{v + ' spills':>16s}" for v in variants)
          + " " + " ".join(f"{v + ' frame_B':>13s}" for v in variants)
          + "   fewRegs/base")
    for lvl in ("low", "medium", "high"):
        vals = {v: _st.mean(buckets[(lvl, v)]) for v in variants
                if (lvl, v) in buckets}
        if len(vals) < 2:
            continue
        fvals = {v: _st.mean(frames[(lvl, v)]) for v in variants
                 if (lvl, v) in frames}
        base = vals.get(base_variant, 0.0)
        other_variant = next(v for v in variants if v != base_variant)
        other = vals.get(other_variant, float("nan"))
        ratio = (other / base) if base > 0 else float("inf") if other > 0 else float("nan")
        ratio_txt = "inf (baseline=0)" if base == 0 and other > 0 else f"{ratio:5.2f}x"
        print(f"{lvl:8s} " + " ".join(f"{vals.get(v, float('nan')):16.1f}"
                                      for v in variants)
              + " " + " ".join(f"{fvals.get(v, float('nan')):13.0f}"
                               for v in variants)
              + f"   {ratio_txt}")


# ---------------------------------------------------------------------------
# unit tests
# ---------------------------------------------------------------------------
def cmd_unit() -> int:
    import unittest
    loader = unittest.TestLoader()
    suite = loader.discover(str(HERE / "tests"), pattern="test_*.py", top_level_dir=str(HERE))
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="CS323 LLVM register-allocation experiment runner")
    parser.add_argument("--mode", required=True,
                        choices=["doctor", "smoke", "full", "unit", "validate", "ablation"])
    parser.add_argument("--config", default=str(tc.CONFIG_PATH),
                        help="path to experiment.json")
    parser.add_argument("--validate-dir", default=str(LATEST),
                        help="directory to validate in --mode validate")
    args = parser.parse_args(argv)

    config = tc.load_config(Path(args.config))
    RAW.mkdir(parents=True, exist_ok=True)

    if args.mode == "unit":
        return cmd_unit()
    if args.mode == "doctor":
        run_dir = RAW / "doctor" / tc.run_stamp()
        return cmd_doctor(config, run_dir)
    if args.mode == "validate":
        report = vr.validate(Path(args.validate_dir))
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 2
    if args.mode == "smoke":
        return execute_run(config, "smoke", smoke=True)
    if args.mode == "full":
        return execute_run(config, "full", smoke=False)
    if args.mode == "ablation":
        return cmd_ablation(config)
    return 1


if __name__ == "__main__":
    sys.exit(main())
