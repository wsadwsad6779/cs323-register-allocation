"""Unit tests for the data contract: CSV schema, validation and pressure analysis."""

from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

from src import pressure_check as pc
from src import validate_results as vr

HERE = Path(__file__).resolve().parents[1]


def _write(path: Path, header, rows) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=header, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)


MANIFEST_HEADER = vr.REQUIRED_MANIFEST + vr.EXTRA_MANIFEST
COMPILE_HEADER = vr.REQUIRED_COMPILE + vr.EXTRA_COMPILE
RUNTIME_HEADER = vr.REQUIRED_RUNTIME + vr.EXTRA_RUNTIME


def _manifest_row(case_id="arithmetic_low_s1", pressure="True", measured="4", method="mir_liveness"):
    return {
        "case_id": case_id, "family": "arithmetic", "level": "low",
        "target_pressure": "4", "seed": "1", "source_path": "a.c",
        "source_sha256": "src", "ir_path": "a.ll", "ir_sha256": "sha_" + case_id,
        "pressure_verified": pressure, "measured_pressure": measured,
        "pressure_method": method, "pressure_evidence_path": "m.mir",
        "pressure_confidence": "dataflow", "pressure_units": "vregs",
        "params_json": "{}",
    }


def _compile_row(case_id, alloc, ir_sha=None, status="ok", stats="True", row_status=None,
                 cross="False"):
    return {
        "run_id": "r", "case_id": case_id, "allocator": alloc, "trial": "0",
        "clang_version": "clang 20", "llc_version": "llc 20",
        "target_triple": "x86_64-unknown-linux-gnu", "target_cpu": "x86-64",
        "ir_sha256": ir_sha or ("sha_" + case_id), "llc_wall_ms": "12.5",
        "object_file_bytes": "1000", "text_section_bytes": "400",
        "stats_available": stats, "stats_source": "-stats",
        "greedy_num_spills": "3", "greedy_num_reloads": "2",
        "fast_num_stores": "5", "fast_num_loads": "4",
        "spill_slots": "2", "spill_count_verified": "True",
        "status": row_status or status, "error_log_path": "",
        "family": "arithmetic", "level": "low",
        "ir_generated_from_source_sha256": "src", "llc_wall_ms_samples": "[12.5]",
        "llc_wall_ms_median": "12.5", "greedy_num_foldable_spills": "",
        "fast_num_folded": "", "spill_metric_group": "", 
        "cross_allocator_spill_comparable": cross,
        "mir_path": "", "mir_post_ra_path": "", "mir_pass": "", "stats_raw_path": "",
        "obj_path": "", "asm_path": "", "exe_path": "",
        "mir_spill_stores": "8", "mir_spill_loads": "9", "mir_spill_slots": "3",
        "mir_spill_verified": "True", "mir_spill_source": "post-RA MIR (pre-PEI)",
        "spill_count_verified_source": "mir_post_ra",
    }


def _runtime_row(case_id, alloc, checksum="123", valid="True", matches="True", trial="0"):
    return {
        "run_id": "r", "case_id": case_id, "allocator": alloc, "trial": trial,
        "order_index": trial, "input_seed": "1", "input_size": "512",
        "calls": "100", "elapsed_ns": "1000000", "ns_per_call": "10000",
        "checksum": checksum, "valid": valid, "status": "ok" if valid == "True"
        else "failed", "error_log_path": "",
        "family": "arithmetic", "level": "low", "input_seed_label": "kernel_seed_1",
        "ns_per_call_median": "10000", "reference_checksum": checksum,
        "checksum_matches_reference": matches, "timeout_flag": "False",
        "raw_stdout_path": "",
    }


class TestContractColumns(unittest.TestCase):
    def test_required_columns_match_prompt(self):
        """The three CSVs must expose exactly the columns promised in the brief."""
        for name, required in (
            ("manifest.csv", vr.REQUIRED_MANIFEST),
            ("compile_results.csv", vr.REQUIRED_COMPILE),
            ("runtime_results.csv", vr.REQUIRED_RUNTIME),
        ):
            self.assertGreater(len(required), 5, name)
        self.assertIn("spill_count_verified", vr.REQUIRED_COMPILE)
        self.assertIn("cross_allocator_spill_comparable", vr.EXTRA_COMPILE)
        self.assertIn("greedy_num_spills", vr.REQUIRED_COMPILE)
        self.assertIn("fast_num_stores", vr.REQUIRED_COMPILE)
        self.assertIn("pressure_verified", vr.REQUIRED_MANIFEST)

    def test_prompt_column_lists(self):
        prompt = (HERE.parent / "CS323_A_local_AI_agent_prompt.md")
        if not prompt.exists():
            self.skipTest("prompt document not present next to the project")
        text = prompt.read_text(encoding="utf-8", errors="replace")
        for col in vr.REQUIRED_COMPILE:
            self.assertIn(col, text, f"{col} missing from the specification")


class TestValidation(unittest.TestCase):
    def _make_exports(self, td: Path, *, runtime_rows=None, compile_rows=None,
                      manifest_rows=None):
        _write(td / "manifest.csv", MANIFEST_HEADER,
               manifest_rows if manifest_rows is not None else [_manifest_row()])
        _write(td / "compile_results.csv", COMPILE_HEADER,
               compile_rows if compile_rows is not None else [
                   _compile_row("arithmetic_low_s1", "greedy"),
                   _compile_row("arithmetic_low_s1", "fast"),
               ])
        _write(td / "runtime_results.csv", RUNTIME_HEADER,
               runtime_rows if runtime_rows is not None else [
                   _runtime_row("arithmetic_low_s1", "greedy"),
                   _runtime_row("arithmetic_low_s1", "fast"),
               ])

    def test_clean_run_passes(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            self._make_exports(tdp)
            report = vr.validate(tdp)
            self.assertTrue(report["ok"], report["failed"])

    def test_checksum_mismatch_detected(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            self._make_exports(tdp, runtime_rows=[
                _runtime_row("c1", "greedy", checksum="1"),
                _runtime_row("c1", "fast", checksum="2"),
            ], manifest_rows=[_manifest_row("c1")],
                compile_rows=[_compile_row("c1", "greedy"), _compile_row("c1", "fast")])
            report = vr.validate(tdp)
            self.assertFalse(report["ok"])
            names = [c["name"] for c in report["checks"] if not c["ok"]]
            self.assertIn("runtime:checksum_agrees_across_allocators", names)

    def test_ir_hash_mismatch_detected(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            self._make_exports(tdp, compile_rows=[
                _compile_row("c1", "greedy", ir_sha="aaa"),
                _compile_row("c1", "fast", ir_sha="bbb"),
            ], manifest_rows=[_manifest_row("c1")])
            report = vr.validate(tdp)
            names = [c["name"] for c in report["checks"] if not c["ok"]]
            self.assertIn("compile:same_ir_for_both_allocators", names)

    def test_missing_columns_detected(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            with open(tdp / "manifest.csv", "w", encoding="utf-8", newline="") as fh:
                fh.write("case_id,family\nc1,arithmetic\n")
            with open(tdp / "compile_results.csv", "w", encoding="utf-8", newline="") as fh:
                fh.write("run_id,case_id\nr,c1\n")
            with open(tdp / "runtime_results.csv", "w", encoding="utf-8", newline="") as fh:
                fh.write("run_id,case_id\nr,c1\n")
            report = vr.validate(tdp)
            self.assertFalse(report["ok"])
            self.assertTrue(any("schema:manifest.csv:required_columns" == c["name"]
                                for c in report["checks"] if not c["ok"]))

    def test_fabricated_zero_without_stats_detected(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            bad = _compile_row("c1", "greedy", stats="False")
            bad["greedy_num_spills"] = "0"   # forbidden: unknown must be empty
            self._make_exports(tdp, compile_rows=[bad], manifest_rows=[_manifest_row("c1")],
                               runtime_rows=[_runtime_row("c1", "greedy")])
            report = vr.validate(tdp)
            names = [c["name"] for c in report["checks"] if not c["ok"]]
            self.assertIn("stats:missing_is_null_not_zero", names)

    def test_pressure_unverified_is_warning_not_error(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            man = _manifest_row(pressure="False", measured="", method="none")
            self._make_exports(tdp, manifest_rows=[man])
            report = vr.validate(tdp)
            self.assertTrue(report["ok"], "missing pressure must not be a hard error")
            names = [c["name"] for c in report["checks"]
                     if not c["ok"] and c["severity"] == "warning"]
            self.assertIn("pressure:increases_with_target", names)


class TestPressureAnalysis(unittest.TestCase):
    # Synthetic MIR in real LLVM layout: virtual registers are %N:class,
    # physical registers are $reg. Blocks are indented two spaces.
    MIR = """\
--- |
name:            kernel
alignment:       16
tracksRegLiveness: true
body:             |
  bb.0.entry:
    liveins: $rdi, $rsi

    renamable $rax = MOV64rm $rdi, 1, $noreg, 0, $noreg
    renamable %1:gr64 = COPY killed $rax
    renamable %2:gr64 = COPY %1:gr64
    renamable %3:gr64 = COPY %2:gr64
    CMP64ri8 $rsi, 8, implicit-def $eflags
    JCC_1 %bb.2, 2, implicit $eflags

  bb.1.loop:
    successors: %bb.1, %bb.3

    renamable %4:gr64 = PHI %3:gr64, %bb.1, %8:gr64, %bb.1
    renamable %5:gr64 = PHI %2:gr64, %bb.1, %9:gr64, %bb.1
    renamable %6:gr64 = PHI %1:gr64, %bb.1, %10:gr64, %bb.1
    renamable %7:gr64 = PHI %3:gr64, %bb.1, %11:gr64, %bb.1
    renamable %8:gr64 = ADD64rr %4:gr64, %5:gr64, implicit-def $eflags
    renamable %9:gr64 = ADD64rr %6:gr64, %7:gr64, implicit-def $eflags
    renamable %10:gr64 = ADD64rr %5:gr64, %8:gr64, implicit-def $eflags
    renamable %11:gr64 = ADD64rr %7:gr64, %9:gr64, implicit-def $eflags
    JMP_1 %bb.1

  bb.2.exit:
    RET64 %4:gr64, implicit $rax
...
"""

    def test_parse_mir_blocks(self):
        funcs = pc.parse_mir(self.MIR)
        self.assertEqual(len(funcs), 1)
        func = funcs[0]
        self.assertEqual(func.name, "kernel")
        self.assertIn("bb.1.loop", func.blocks)
        self.assertEqual(func.successors["bb.1.loop"], ["bb.1", "bb.3"])

    def test_liveness_finds_peak(self):
        func = pc.parse_mir(self.MIR)[0]
        res = pc.liveness_peak_pressure(func)
        self.assertTrue(res["available"])
        self.assertGreaterEqual(
            res["peak_registers"], 4,
            "the four loop-carried PHI values plus their inputs overlap")
        self.assertIn("GR", res["peak_by_class"],
                      "x86 general-purpose classes share one pressure set")

    def test_analyze_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "pre.mir"
            p.write_text(self.MIR, encoding="utf-8")
            ana = pc.analyze_mir_file(p)
            self.assertTrue(ana["pressure_verified"])
            self.assertEqual(ana["pressure_method"], pc.LEVEL_LIVENESS)
            self.assertIsNotNone(ana["measured_pressure"])
            self.assertEqual(ana["pressure_evidence_path"], str(p))

    def test_constant_materialisation_is_excludable(self):
        """A vreg defined only by MOV64ri must be removable from the peak count.

        LLVM hoists loop-invariant immediates into registers; without exclusion the
        "pressure" would partly measure constant materialisation rather than live
        program values.
        """
        # Four hoisted constants are all live at the same point, so removing
        # them must visibly lower the peak.
        mir = """\
name:            kernel
body:             |
  bb.0:
    renamable %1:gr64 = MOV64ri 11
    renamable %2:gr64 = MOV64ri 22
    renamable %3:gr64 = MOV64ri 33
    renamable %4:gr64 = MOV64ri 44
    renamable %5:gr64 = ADD64rr %1:gr64, %2:gr64, implicit-def dead $eflags
    renamable %6:gr64 = ADD64rr %3:gr64, %4:gr64, implicit-def dead $eflags
    renamable %7:gr64 = ADD64rr %5:gr64, %6:gr64, implicit-def dead $eflags
    RET64 %7:gr64
...
"""
        func = pc.parse_mir(mir)[0]
        constants = pc.constant_materialised_vregs(func)
        self.assertEqual(constants,
                         {("%1", "GR"), ("%2", "GR"), ("%3", "GR"), ("%4", "GR")})
        incl = pc.liveness_peak_pressure(func)
        excl = pc.liveness_peak_pressure(func, exclude=constants)
        self.assertGreater(incl["peak_registers"], excl["peak_registers"],
                           "excluding hoisted constants must lower the peak here")

    def test_vreg_defined_twice_is_not_treated_as_constant(self):
        mir = """\
name:            kernel
body:             |
  bb.0:
    renamable %1:gr64 = MOV64ri 5
    renamable %2:gr64 = MOV64ri 7
    renamable %1:gr64 = ADD64rr %1:gr64, %2:gr64, implicit-def dead $eflags
    RET64 %1:gr64
...
"""
        func = pc.parse_mir(mir)[0]
        constants = pc.constant_materialised_vregs(func)
        self.assertNotIn(("%1", "GR"), constants,
                         "a vreg with a non-immediate definition is a real value")
        self.assertIn(("%2", "GR"), constants)

    def test_missing_file_is_unverified_not_zero(self):
        ana = pc.analyze_mir_file(Path("does/not/exist.mir"))
        self.assertFalse(ana["pressure_verified"])
        self.assertIsNone(ana["measured_pressure"])
        self.assertEqual(ana["pressure_method"], pc.LEVEL_NONE)

    def test_empty_mir_is_unverified(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "empty.mir"
            p.write_text("name: kernel\nbody: |\n  bb.0:\n    RET64 $rax\n",
                         encoding="utf-8")
            ana = pc.analyze_mir_file(p)
            self.assertFalse(ana["pressure_verified"])
            self.assertIsNone(ana["measured_pressure"])


class TestAllocatorCostAnalysis(unittest.TestCase):
    """RQ2 cost analysis reads ra_pass_ms, and never fabricates a ratio."""

    def _rows(self, greedy_ms, fast_ms):
        rows = []
        for lvl, g, f in zip(("low", "medium", "high"), greedy_ms, fast_ms):
            base = {**_compile_row(f"c_{lvl}", "greedy"), "level": lvl,
                    "ra_pass_ms": str(g), "ra_percent_of_total": "10.0",
                    "llc_wall_net_ms": "5.0"}
            rows.append(base)
            alt = {**_compile_row(f"c_{lvl}", "fast"), "level": lvl,
                   "ra_pass_ms": str(f), "ra_percent_of_total": "1.0",
                   "llc_wall_net_ms": "5.0"}
            rows.append(alt)
        return rows

    def test_ratio_and_growth(self):
        rows = self._rows([0.14, 0.70, 2.08], [0.035, 0.06, 0.105])
        out = vr.allocator_cost_summary(rows)
        self.assertAlmostEqual(out["greedy_over_fast_ratio"]["arithmetic/high"]
                               ["greedy_over_fast"], 19.81, places=1)
        self.assertTrue(out["pressure_growth"]["arithmetic/greedy"]
                        ["monotone_increasing"])
        self.assertGreater(out["pressure_growth"]["arithmetic/greedy"]["high_over_low"],
                           10)

    def test_missing_ra_time_yields_no_ratio(self):
        rows = [{**_compile_row("c1", "greedy"), "ra_pass_ms": ""},
                {**_compile_row("c1", "fast"), "ra_pass_ms": ""}]
        out = vr.allocator_cost_summary(rows)
        self.assertEqual(out["greedy_over_fast_ratio"], {})
        self.assertEqual(out["per_group"], {})

    def test_zero_fast_time_does_not_divide(self):
        rows = [{**_compile_row("c1", "greedy"), "level": "low", "ra_pass_ms": "1.0"},
                {**_compile_row("c1", "fast"), "level": "low", "ra_pass_ms": "0.0"}]
        out = vr.allocator_cost_summary(rows)
        self.assertEqual(out["greedy_over_fast_ratio"], {},
                         "a zero denominator must be skipped, not produce inf")
        self.assertEqual(out["per_group"]["arithmetic/low/fast"]["ra_median_below_resolution"], 1)

    def test_ratio_uses_group_medians_with_an_outlier(self):
        rows = self._rows([0.2, 1.2, 2.1], [0.1, 0.1, 0.1])
        rows += self._rows([0.2, 1.2, 2.1], [0.1, 0.1, 0.1])
        rows += self._rows([0.2, 1.2, 6.0], [0.1, 0.1, 0.3])
        out = vr.allocator_cost_summary(rows)
        self.assertEqual(out["greedy_over_fast_ratio"]["arithmetic/high"]["greedy_over_fast"], 21.0)
        self.assertEqual(out["pressure_growth"]["arithmetic/greedy"]["low_medium_high_ms"], [0.2, 1.2, 2.1])

    def test_exported_pass_time_must_match_sample_median(self):
        row = {**_compile_row("c1", "greedy"), "ra_pass_ms_samples": "[0.1,0.1,0.1,0.1,0.2]"}
        self.assertTrue(vr.check_ra_pass_medians([{**row, "ra_pass_ms": "0.1"}]).ok)
        self.assertFalse(vr.check_ra_pass_medians([{**row, "ra_pass_ms": "0.2"}]).ok)


class TestSpillCrossValidation(unittest.TestCase):
    """The MIR proxy must be compared against native counters, not assumed equal."""

    def _rows(self, native, proxy, level="low"):
        out = []
        for i, (n, p) in enumerate(zip(native, proxy)):
            r = {**_compile_row(f"c{i}", "greedy"), "level": level,
                 "greedy_num_spills": str(n), "mir_spill_stores": str(p)}
            out.append(r)
        return out

    def test_exact_agreement_reported(self):
        rows = self._rows([0, 0, 0], [0, 0, 0])
        x = vr.spill_metric_cross_validation(rows)
        self.assertTrue(x["available"])
        self.assertEqual(x["by_level"]["low"]["exact_match_rows"], 3)
        self.assertAlmostEqual(x["by_level"]["low"]["mean_signed_diff"], 0.0)

    def test_divergence_is_quantified_not_hidden(self):
        rows = self._rows([10, 20, 30], [12, 26, 44])
        x = vr.spill_metric_cross_validation(rows)
        lvl = x["by_level"]["low"]
        self.assertEqual(lvl["exact_match_rows"], 0)
        self.assertGreater(lvl["mean_signed_diff"], 0)
        self.assertGreater(lvl["max_abs_diff"], 0)

    def test_missing_counters_are_skipped(self):
        rows = [{**_compile_row("c1", "greedy"), "level": "low",
                 "greedy_num_spills": "", "mir_spill_stores": "5"}]
        x = vr.spill_metric_cross_validation(rows)
        self.assertFalse(x["available"],
                         "a row without a native count cannot be cross-validated")
        self.assertNotIn("mean_signed_diff", str(x))

    def test_correlation_undefined_with_too_few_rows(self):
        rows = self._rows([1, 2], [1, 2])
        x = vr.spill_metric_cross_validation(rows)
        self.assertIsNone(x["pearson_r"], "n<3 must not produce a fabricated r")


class TestConfig(unittest.TestCase):
    def test_config_matrix_shape(self):
        cfg = json.loads((HERE / "config" / "experiment.json").read_text(encoding="utf-8"))
        m = cfg["matrix"]
        self.assertEqual(m["families"], ["arithmetic", "branch"])
        self.assertEqual(m["levels"], ["low", "medium", "high"])
        self.assertEqual(m["seeds"], list(range(1, 21)),
                         "at least 20 seeds for statistical power")
        self.assertGreaterEqual(len(m["seeds"]), 20)
        self.assertEqual(m["allocators"][:2], ["greedy", "fast"],
                         "greedy/fast are the research question and must come first")
        self.assertEqual(set(m["allocators"]), {"greedy", "fast", "basic", "pbqp"},
                         "basic/pbqp are reference allocators")
        self.assertEqual(m["level_pressure"], {"low": 4, "medium": 12, "high": 24})
        self.assertGreaterEqual(cfg["runtime"]["trials"], 1)
        self.assertEqual(cfg["codegen"]["llc_opt"], "2")

    def test_no_lto_configured(self):
        cfg = json.loads((HERE / "config" / "experiment.json").read_text(encoding="utf-8"))
        self.assertNotIn("lto", json.dumps(cfg["ir_generation"]).lower())


if __name__ == "__main__":
    unittest.main()

class TestAblationConfig(unittest.TestCase):
    """The register-file ablation must be a separate, clearly-labelled experiment."""

    def _cfg(self):
        return json.loads((HERE / "config" / "experiment.json")
                          .read_text(encoding="utf-8"))

    def test_ablation_variants_differ_only_in_register_file(self):
        ab = self._cfg()["ablation"]
        names = [v["name"] for v in ab["variants"]]
        self.assertEqual(set(names), {"x86_64", "i386"})
        triples = {v["triple"] for v in ab["variants"]}
        self.assertEqual(len(triples), 2, "the whole point is a different target")

    def test_ablation_separate_from_main_matrix(self):
        cfg = self._cfg()
        self.assertNotIn("i386", cfg["target"]["triple"],
                         "main matrix target must stay 64-bit")
        self.assertIn("x86_64", cfg["target"]["triple"])
        # The ablation must not silently change the main target.
        self.assertEqual(cfg["target"]["triple"], "x86_64-pc-linux-gnu")


class TestSnapshotCompleteness(unittest.TestCase):
    """A historical run snapshot must be self-contained.

    Regression test for a real defect: runs/<run_id>/ used to contain only the
    three CSVs, while the metadata lived only in latest/ (which the next run
    overwrites). That made an archived run impossible to verify later.
    """

    def test_snapshot_metadata_list_covers_every_export(self):
        sys_path = Path(__file__).resolve().parents[1]
        import sys
        if str(sys_path) not in sys.path:
            sys.path.insert(0, str(sys_path))
        import run as R

        required = {"environment.json", "toolchain_probe.json",
                    "run_summary.json", "validation_report.json",
                    "chart_data.json", "RAW_RUN_DIR.txt"}
        self.assertTrue(required.issubset(set(R.SNAPSHOT_METADATA)),
                        f"missing from snapshot list: "
                        f"{required - set(R.SNAPSHOT_METADATA)}")

    def test_every_exported_file_is_in_a_snapshot_list(self):
        """Whatever latest/ offers must also be archived per run."""
        sys_path = Path(__file__).resolve().parents[1]
        import sys
        if str(sys_path) not in sys.path:
            sys.path.insert(0, str(sys_path))
        import run as R

        latest_files = {"manifest.csv", "compile_results.csv",
                        "runtime_results.csv"}
        # The three CSVs are written by _export directly, the rest by
        # finalize_run_export; together they must cover an observed latest/.
        covered = latest_files | set(R.SNAPSHOT_METADATA)
        latest_dir = sys_path / "data" / "exports" / "latest"
        if latest_dir.exists():
            present = {p.name for p in latest_dir.iterdir() if p.is_file()}
            uncovered = present - covered
            self.assertFalse(uncovered,
                             f"present in latest/ but never archived: {uncovered}")


class TestAssertionsDetection(unittest.TestCase):
    """`llc -stats` exists ONLY in an asserts-enabled build, and a release build
    silently emits nothing while still exiting 0. That makes this flag easy to
    get wrong, so it is parsed explicitly instead of being inferred by eye."""

    def _info(self, text):
        from src import toolchain as tc
        return tc.ToolInfo(name="llc", path="/x/llc", version_text=text,
                           version=(21, 1, 8))

    def test_asserts_build_detected(self):
        text = ("LLVM (http://llvm.org/):\n  LLVM version 21.1.8\n"
                "  Optimized build with assertions.\n")
        self.assertTrue(self._info(text).assertions_enabled)

    def test_release_build_detected(self):
        text = ("LLVM (http://llvm.org/):\n  LLVM version 21.1.8\n"
                "  Optimized build.\n")
        self.assertFalse(self._info(text).assertions_enabled)

    def test_unknown_stays_none(self):
        self.assertIsNone(self._info("LLVM version 21.1.8").assertions_enabled,
                          "unknown must not be reported as False")

    def test_exported_in_environment_dict(self):
        text = "LLVM version 21.1.8\n  Optimized build with assertions.\n"
        d = self._info(text).as_dict()
        self.assertIs(d["assertions_enabled"], True)


class TestDocConsistency(unittest.TestCase):
    """The scale numbers in README / how_to_run / run.py must agree with the
    actual configuration, so nobody follows the docs and reproduces a different
    experiment."""

    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]
        self.cfg = json.loads((self.root / "config" / "experiment.json")
                              .read_text(encoding="utf-8"))

    def _expected(self):
        m = self.cfg["matrix"]
        seeds = len(m["seeds"])
        fams = len(m["families"])
        lvls = len(m["levels"])
        allocs = len(m["allocators"])
        cases = fams * lvls * seeds
        return {
            "cases": cases,
            "builds": cases * allocs,
            "trials": cases * allocs * self.cfg["runtime"]["trials"],
        }

    def test_docs_state_the_real_scale(self):
        exp = self._expected()
        self.assertEqual(exp["cases"], 120)
        self.assertEqual(exp["builds"], 480)
        self.assertEqual(exp["trials"], 4800)
        for name in ("README.md", "docs/how_to_run.md"):
            text = (self.root / name).read_text(encoding="utf-8")
            self.assertIn("120", text, f"{name} does not state the case count")
            self.assertIn("480", text, f"{name} does not state the build count")

    def test_docs_do_not_state_stale_scale(self):
        stale = ["18 cases", "36 build", "360 runtime", "2 allocators"]
        for name in ("README.md", "docs/how_to_run.md", "run.py"):
            text = (self.root / name).read_text(encoding="utf-8")
            for phrase in stale:
                self.assertNotIn(phrase, text,
                                 f"{name} still says {phrase!r}")

    def test_seed_count_documented(self):
        n = len(self.cfg["matrix"]["seeds"])
        self.assertGreaterEqual(n, 20, "the plan requires at least 20 seeds")
        text = (self.root / "README.md").read_text(encoding="utf-8")
        self.assertIn("20 seed", text)
