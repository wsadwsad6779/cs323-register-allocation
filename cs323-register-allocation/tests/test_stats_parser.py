"""Unit tests for the LLVM statistics parser and comparability rules."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src import stats_parser as sp

SAMPLE_TEXT = """\
===-------------------------------------------------------------------------===
                          ... Statistics Collected ...
===-------------------------------------------------------------------------===

 42 regalloc - Number of spills inserted by the inline spiller
 17 regalloc - Number of reloads inserted by the inline spiller
  3 regalloc - Number of spill slots allocated
  5 regalloc - Number of stores inserted by the fast register allocator
  9 regalloc - Number of loads inserted by the fast register allocator
  1 other    - Something completely unrelated
"""


class TestTextParsing(unittest.TestCase):
    def setUp(self):
        self.parsed = sp.parse_stats_text(SAMPLE_TEXT)

    def test_present_counters(self):
        self.assertEqual(self.parsed.stats["NumSpills"], 42)
        self.assertEqual(self.parsed.stats["NumReloads"], 17)
        self.assertEqual(self.parsed.stats["NumSpillSlots"], 3)
        self.assertEqual(self.parsed.stats["NumStores"], 5)

    def test_absent_counter_is_none_not_zero(self):
        # NumFoldableSpills is not in the sample text.
        self.assertIsNone(self.parsed.stats["NumFoldableSpills"])
        self.assertIn("NumFoldableSpills", self.parsed.missing)
        fields = self.parsed.as_fields()
        self.assertIsNone(fields["greedy_num_foldable_spills"])
        self.assertNotEqual(fields["greedy_num_foldable_spills"], 0)

    def test_unknown_llvm_names_ignored(self):
        self.assertNotIn("Something", self.parsed.raw_values)

    def test_field_mapping(self):
        fields = self.parsed.as_fields()
        self.assertEqual(fields["greedy_num_spills"], 42)
        self.assertEqual(fields["greedy_num_reloads"], 17)
        self.assertEqual(fields["fast_num_stores"], 5)
        self.assertEqual(fields["fast_num_loads"], 9)
        self.assertEqual(fields["spill_slots"], 3)


class TestJsonParsing(unittest.TestCase):
    def test_stats_list_shape(self):
        payload = json.dumps({"Stats": [
            {"Name": "NumSpills", "Value": 11},
            {"Name": "NumReloads", "Value": 4},
            {"Name": "unrelated", "Value": 99},
        ]})
        parsed = sp.parse_stats_json(payload)
        self.assertEqual(parsed.format, "json")
        self.assertEqual(parsed.stats["NumSpills"], 11)
        self.assertEqual(parsed.stats["NumReloads"], 4)
        self.assertIsNone(parsed.stats["NumStores"])

    def test_nested_dict_shape(self):
        payload = {"a": {"NumStores": 7}, "b": [{"NumLoads": 2}]}
        parsed = sp.parse_stats_json(payload)
        self.assertEqual(parsed.stats["NumStores"], 7)
        self.assertEqual(parsed.stats["NumLoads"], 2)

    def test_bad_json_is_reported(self):
        parsed = sp.parse_stats_json("{not json")
        self.assertTrue(parsed.warnings)
        self.assertIsNone(parsed.stats["NumSpills"])

    def test_empty_text_all_none(self):
        parsed = sp.parse_stats_text("")
        for d in sp.STAT_DEFS:
            self.assertIsNone(parsed.stats[d.llvm_name])


class TestComparability(unittest.TestCase):
    def test_greedy_counters_comparable_to_each_other(self):
        self.assertTrue(sp.is_cross_comparable("greedy_num_spills", "greedy_num_reloads"))

    def test_fast_counters_comparable_to_each_other(self):
        self.assertTrue(sp.is_cross_comparable("fast_num_stores", "fast_num_loads"))

    def test_greedy_vs_fast_not_comparable(self):
        self.assertFalse(sp.is_cross_comparable("greedy_num_spills", "fast_num_stores"))
        self.assertFalse(sp.is_cross_comparable("greedy_num_reloads", "fast_num_loads"))
        self.assertFalse(sp.is_cross_comparable("spill_slots", "fast_num_stores"))

    def test_groups_are_distinct(self):
        groups = {d.comparable_group for d in sp.STAT_DEFS}
        self.assertIn("greedy_inline_spiller", groups)
        self.assertIn("fast_regalloc", groups)
        self.assertIn("virtregmap", groups)

    def test_spill_metric_for_allocator(self):
        self.assertEqual(sp.spill_metric_for_allocator("greedy"),
                         ["greedy_num_spills", "greedy_num_reloads"])
        self.assertEqual(sp.spill_metric_for_allocator("fast"),
                         ["fast_num_stores", "fast_num_loads"])
        self.assertEqual(sp.spill_metric_for_allocator("pbqp"),
                         ["pbqp_num_spills", "pbqp_num_reloads"],
                         "PBQP shares the VirtRegMap spill counters")
        self.assertEqual(sp.spill_metric_for_allocator("basic"),
                         ["basic_num_spills", "basic_num_reloads"])

    def test_spill_count_verified_requires_all_native_counters(self):
        full = sp.parse_stats_text(SAMPLE_TEXT)
        self.assertTrue(sp.spill_count_verified("greedy", full))
        self.assertTrue(sp.spill_count_verified("fast", full))
        missing = sp.parse_stats_text(
            " 42 regalloc - Number of spills inserted by the inline spiller\n")
        self.assertFalse(sp.spill_count_verified("greedy", missing))
        self.assertTrue(sp.spill_count_verified("pbqp", full),
                        "PBQP shares the same VirtRegMap counters as Greedy")
        self.assertFalse(sp.spill_count_verified("not-a-real-allocator", full))


class TestProvenance(unittest.TestCase):
    def test_every_stat_has_source_and_meaning(self):
        prov = sp.stats_provenance()
        self.assertEqual(len(prov), len(sp.STAT_DEFS))
        for row in prov:
            self.assertTrue(row["source"].startswith("llvm/lib/"), row)
            self.assertTrue(row["meaning"])
            self.assertTrue(row["owner_pass"])

    def test_required_export_fields_exist(self):
        fields = {d.field for d in sp.STAT_DEFS}
        for required in ("greedy_num_spills", "greedy_num_reloads",
                         "fast_num_stores", "fast_num_loads", "spill_slots"):
            self.assertIn(required, fields)


class TestFileDispatch(unittest.TestCase):
    def test_text_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.txt"
            p.write_text(SAMPLE_TEXT, encoding="utf-8")
            parsed = sp.parse_stats_file(p)
            self.assertEqual(parsed.format, "text")
            self.assertEqual(parsed.stats["NumSpills"], 42)

    def test_json_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.json"
            p.write_text(json.dumps({"NumSpills": 8, "NumReloads": 3}), encoding="utf-8")
            parsed = sp.parse_stats_file(p)
            self.assertEqual(parsed.format, "json")
            self.assertEqual(parsed.stats["NumSpills"], 8)


if __name__ == "__main__":
    unittest.main()

class TestBootstrapStatistics(unittest.TestCase):
    """Statistics helpers used to separate effect from noise."""

    def test_identical_series_has_zero_width_ratio_ci(self):
        from src import bench_runner as br
        vals = [100.0, 100.0, 100.0, 100.0]
        res = br.paired_ratio_test(vals, vals)
        self.assertAlmostEqual(res["ratio"], 1.0, places=9)
        self.assertGreaterEqual(res["ci_low"], 0.999)
        self.assertLessEqual(res["ci_high"], 1.001)
        self.assertTrue(res["includes_one"])

    def test_clearly_different_series_excludes_one(self):
        from src import bench_runner as br
        greedy = [100.0, 101.0, 99.0, 100.5, 100.2, 99.8]
        fast = [250.0, 251.0, 249.0, 250.5, 250.2, 249.8]
        res = br.paired_ratio_test(greedy, fast)
        self.assertFalse(res["includes_one"],
                         "a 2.5x difference must exclude 1.0")
        self.assertGreater(res["ratio"], 2.0)

    def test_bootstrap_ci_brackets_the_median(self):
        from src import bench_runner as br
        vals = [10.0, 12.0, 11.0, 13.0, 12.5, 11.5]
        ci = br.bootstrap_ci(vals)
        self.assertLessEqual(ci["ci_low"], ci["median"])
        self.assertGreaterEqual(ci["ci_high"], ci["median"])
        self.assertEqual(ci["n"], 6)

    def test_insufficient_data_returns_none_not_zero(self):
        from src import bench_runner as br
        ci = br.bootstrap_ci([5.0])
        self.assertIsNone(ci["ci_low"])
        self.assertIsNone(ci["ci_high"])
        res = br.paired_ratio_test([1.0], [2.0])
        self.assertIsNone(res["ratio"])
        self.assertIsNone(res["includes_one"])

    def test_deterministic_across_calls(self):
        from src import bench_runner as br
        vals = [10.0, 11.0, 9.5, 10.5, 12.0, 10.2]
        a = br.bootstrap_ci(vals)
        b = br.bootstrap_ci(vals)
        self.assertEqual(a["ci_low"], b["ci_low"])
        self.assertEqual(a["ci_high"], b["ci_high"])


class TestTimePasses(unittest.TestCase):
    """llc --time-passes parsing: RA pass time is isolated from process overhead."""

    SAMPLE = """\
                          Pass execution timing report
===-------------------------------------------------------------------------===
  Total Execution Time: 0.0100 seconds (0.0099 wall clock)

   ---User Time---   --System Time--   --User+System--   ---Wall Time---  --- Name ---
   0.0025 ( 41.7%)   0.0000 (  0.0%)   0.0025 ( 24.8%)   0.0025 ( 24.9%)  X86 DAG->DAG Instruction Selection
   0.0004 (  6.5%)   0.0017 ( 42.2%)   0.0021 ( 20.9%)   0.0021 ( 21.0%)  Greedy Register Allocator
   0.0007 ( 11.5%)   0.0000 (  0.0%)   0.0007 (  6.8%)   0.0007 (  6.8%)  Expand large div/rem
   0.0059 (100.0%)   0.0040 (100.0%)   0.0100 (100.0%)   0.0099 (100.0%)  Total
"""

    def test_parses_ra_pass_wall_time(self):
        r = sp.parse_time_passes(self.SAMPLE)
        self.assertTrue(r["available"])
        self.assertAlmostEqual(r["ra_seconds"]["greedy"], 0.0021, places=6)
        self.assertIsNone(r["ra_seconds"]["fast"],
                          "fast was not in this sample: must be None, not 0.0")

    def test_total_uses_first_header_only(self):
        r = sp.parse_time_passes(self.SAMPLE)
        self.assertAlmostEqual(r["total_seconds"], 0.0100, places=6)

    def test_percent_of_total(self):
        r = sp.parse_time_passes(self.SAMPLE)
        self.assertAlmostEqual(r["ra_percent_of_total"]["greedy"], 21.0, places=1)

    def test_fast_allocator_row(self):
        text = self.SAMPLE.replace("Greedy Register Allocator",
                                   "Fast Register Allocator")
        r = sp.parse_time_passes(text)
        self.assertAlmostEqual(r["ra_seconds"]["fast"], 0.0021, places=6)
        self.assertIsNone(r["ra_seconds"]["greedy"])

    def test_total_row_is_not_a_pass(self):
        r = sp.parse_time_passes(self.SAMPLE)
        self.assertNotIn("Total", r["passes"])

    def test_empty_input_reports_unavailable(self):
        r = sp.parse_time_passes("")
        self.assertFalse(r["available"])
        self.assertIsNone(r["total_seconds"])
        self.assertIsNone(r["ra_seconds"]["greedy"])

    def test_timer_resolution_is_documented(self):
        r = sp.parse_time_passes(self.SAMPLE)
        self.assertAlmostEqual(r["timer_resolution_seconds"], 0.0001, places=9)
        self.assertIn("below resolution", r["note"])


class TestRealAssertsBuildOutput(unittest.TestCase):
    """Shapes captured verbatim from an asserts-enabled LLVM 21.1.8 build.

    These are the descriptions llc actually prints; the STATISTIC identifiers
    (NumSpills etc.) never appear in the output, which is why description
    matching is required.
    """

    GREEDY = """\
===-------------------------------------------------------------------------===
                          ... Statistics Collected ...
===-------------------------------------------------------------------------===

  12 regalloc              - Number of interferences evicted
   3 regalloc              - Number of reloads inserted
  12 regalloc              - Number of rematerialized defs for spilling
   2 regalloc              - Number of spill slots allocated
  14 regalloc              - Number of spilled live ranges
   2 regalloc              - Number of spills inserted
  44 regalloc              - Number of registers assigned
"""

    FAST = """\
  45 regalloc              - Number of loads added
  46 regalloc              - Number of stores added
   4 regalloc              - Number of copies coalesced
  78 regalloc              - Number of interval joins performed
"""

    def test_greedy_counters(self):
        p = sp.parse_stats_text(self.GREEDY)
        self.assertEqual(p.stats["NumSpills"], 2)
        self.assertEqual(p.stats["NumReloads"], 3)
        self.assertEqual(p.stats["NumSpillSlots"], 2)
        self.assertEqual(p.stats["NumSpilledLiveRanges"], 14)
        self.assertEqual(p.stats["NumRematerializedDefs"], 12)
        self.assertEqual(p.stats["NumInterferencesEvicted"], 12)

    def test_fast_counters(self):
        p = sp.parse_stats_text(self.FAST)
        self.assertEqual(p.stats["NumStores"], 46)
        self.assertEqual(p.stats["NumLoads"], 45)
        self.assertIsNone(p.stats["NumSpills"],
                          "fast output has no spill counter: must be None, not 0")

    def test_spilled_ranges_not_confused_with_spills(self):
        """'spilled live ranges' and 'spills inserted' are different units."""
        p = sp.parse_stats_text(self.GREEDY)
        self.assertNotEqual(p.stats["NumSpilledLiveRanges"],
                            p.stats["NumSpills"],
                            "the two counters must not collapse into one")
        self.assertEqual(p.stats["NumSpilledLiveRanges"], 14)
        self.assertEqual(p.stats["NumSpills"], 2)

    def test_no_identifier_substring_needed(self):
        self.assertNotIn("NumSpills", self.GREEDY)
        p = sp.parse_stats_text(self.GREEDY)
        self.assertIn("NumSpills", p.present)
        self.assertEqual(p.match_methods["NumSpills"], "description")

    def test_cross_allocator_still_not_comparable(self):
        g = sp.parse_stats_text(self.GREEDY)
        f = sp.parse_stats_text(self.FAST)
        self.assertFalse(sp.is_cross_comparable("greedy_num_spills", "fast_num_stores"))
        self.assertTrue(sp.spill_count_verified("greedy", g))
        self.assertTrue(sp.spill_count_verified("fast", f))


class TestZeroInference(unittest.TestCase):
    """llc omits a line when a Statistic is 0; that absence must be proven zero
    before it may be recorded as 0 rather than unknown."""

    NO_SPILL = """\
  12 regalloc              - Number of registers assigned
  30 regalloc              - Number of interval joins performed
"""

    WITH_SPILL = """\
  12 regalloc              - Number of registers assigned
   2 regalloc              - Number of spills inserted
  30 regalloc              - Number of interval joins performed
"""

    NO_WITNESS = """\
   1 some-other-pass        - Something unrelated
"""

    def test_absence_with_witness_is_verified_zero(self):
        p = sp.parse_stats_text(self.NO_SPILL)
        ev = sp.infer_zeros_from_absence(p, "greedy")
        self.assertTrue(ev["verified_zero"])
        self.assertIn("NumSpills", ev["counters"])
        self.assertIn("NumReloads", ev["counters"])

    def test_absent_without_witness_is_not_zero(self):
        p = sp.parse_stats_text(self.NO_WITNESS)
        ev = sp.infer_zeros_from_absence(p, "greedy")
        self.assertFalse(ev["verified_zero"],
                         "no witness means the allocator may not have run")

    def test_present_counters_are_not_reinferred(self):
        p = sp.parse_stats_text(self.WITH_SPILL)
        ev = sp.infer_zeros_from_absence(p, "greedy")
        self.assertFalse(ev["verified_zero"])

    def test_fast_no_stack_traffic_is_verified_zero(self):
        """No stores and no loads printed, but witnesses present -> both zero."""
        fast_ok = """\
   4 regalloc              - Number of copies coalesced
  78 regalloc              - Number of interval joins performed
"""
        p = sp.parse_stats_text(fast_ok)
        ev = sp.infer_zeros_from_absence(p, "fast")
        self.assertTrue(ev["verified_zero"])
        self.assertEqual(sorted(ev["counters"]), ["NumLoads", "NumStores"])

    def test_fast_partial_stack_traffic_is_not_zero(self):
        """Stores printed but loads missing -> loads must stay unknown."""
        text = """\
  46 regalloc              - Number of stores added
   4 regalloc              - Number of copies coalesced
  78 regalloc              - Number of interval joins performed
"""
        p = sp.parse_stats_text(text)
        ev = sp.infer_zeros_from_absence(p, "fast")
        self.assertFalse(ev["verified_zero"],
                         "the allocator did emit stores, so a missing load "
                         "counter is unknown rather than verified zero")

    def test_unknown_allocator_never_infers(self):
        p = sp.parse_stats_text(self.NO_SPILL)
        ev = sp.infer_zeros_from_absence(p, "not-a-real-allocator")
        self.assertFalse(ev["verified_zero"])


class TestRangesAreNotSpillOperations(unittest.TestCase):
    """A spilled live range can be resolved by rematerialisation without ever
    emitting a spill operation. Ranges must not be read as 'did spill'."""

    REMAT_ONLY = """\
  12 regalloc              - Number of registers assigned
  30 regalloc              - Number of interval joins performed
   3 regalloc              - Number of rematerialized defs for spilling
   3 regalloc              - Number of spilled live ranges
"""

    def test_rematerialisation_only_yields_zero_spills(self):
        p = sp.parse_stats_text(self.REMAT_ONLY)
        self.assertIsNone(p.stats["NumSpills"], "no spill line was printed")
        ev = sp.infer_zeros_from_absence(p, "greedy")
        self.assertTrue(ev["verified_zero"],
                        "witnesses present and no spill operation line -> zero")
        self.assertIn("NumSpills", ev["counters"])
        self.assertIn("rematerialisation", ev["reason"])

    def test_real_spill_line_blocks_inference(self):
        text = self.REMAT_ONLY.replace(
            "   3 regalloc              - Number of spilled live ranges",
            "   3 regalloc              - Number of spilled live ranges\n"
            "   5 regalloc              - Number of spills inserted")
        p = sp.parse_stats_text(text)
        ev = sp.infer_zeros_from_absence(p, "greedy")
        self.assertFalse(ev["verified_zero"],
                         "spills inserted=5 means the allocator did spill")


class TestFourAllocators(unittest.TestCase):
    """Basic and PBQP share Greedy's spilling machinery, so all three must map
    to their own columns while keeping identical counter semantics."""

    def test_each_allocator_has_distinct_columns(self):
        cols = {a: set(sp.allocator_counter_fields(a).values())
                for a in ("greedy", "fast", "basic", "pbqp")}
        for a, c in cols.items():
            for b, d in cols.items():
                if a != b:
                    self.assertFalse(c & d,
                                     f"{a} and {b} share column names: {c & d}")

    def test_vreg_allocators_share_counter_names(self):
        for a in ("greedy", "basic", "pbqp"):
            self.assertIn("NumSpills", sp.allocator_counter_fields(a))
            self.assertIn("NumReloads", sp.allocator_counter_fields(a))

    def test_fast_has_no_spill_counters(self):
        f = sp.allocator_counter_fields("fast")
        self.assertNotIn("NumSpills", f)
        self.assertIn("NumStores", f)

    def test_ra_pass_name_known_for_all_four(self):
        for a in ("greedy", "fast", "basic", "pbqp"):
            self.assertIn(a, sp.RA_PASS_NAMES)
            self.assertEqual(len(sp.RA_PASS_NAMES[a]), 1)

    def test_basic_pass_time_parsed(self):
        text = ("  Total Execution Time: 0.0100 seconds (0.0099 wall clock)\n"
                "   0.0002 (  4.8%)   0.0002 (  4.8%)   0.0002 (  4.8%)  "
                "Basic Register Allocator\n")
        r = sp.parse_time_passes(text)
        self.assertAlmostEqual(r["ra_seconds"]["basic"], 0.0002, places=6)
        self.assertIsNone(r["ra_seconds"]["greedy"])

    def test_pbqp_pass_time_parsed(self):
        text = ("  Total Execution Time: 0.0100 seconds (0.0099 wall clock)\n"
                "   0.0007 (  6.3%)   0.0000 (  0.0%)   0.0007 (  6.3%)  "
                "PBQP Register Allocator\n")
        r = sp.parse_time_passes(text)
        self.assertAlmostEqual(r["ra_seconds"]["pbqp"], 0.0007, places=6)
