"""Unit tests for the deterministic kernel generator."""

from __future__ import annotations

import hashlib
import re
import unittest
from pathlib import Path

from src import generator as gen


class TestDeterminism(unittest.TestCase):
    def test_same_inputs_same_source(self):
        a = gen.generate("arithmetic", "medium", 12, 2)
        b = gen.generate("arithmetic", "medium", 12, 2)
        self.assertEqual(a.source_text, b.source_text)
        self.assertEqual(a.source_sha256, b.source_sha256)

    def test_seed_changes_source(self):
        a = gen.generate("arithmetic", "medium", 12, 1)
        b = gen.generate("arithmetic", "medium", 12, 2)
        self.assertNotEqual(a.source_text, b.source_text)

    def test_level_changes_source(self):
        a = gen.generate("arithmetic", "low", 4, 1)
        b = gen.generate("arithmetic", "high", 24, 1)
        self.assertNotEqual(a.source_text, b.source_text)

    def test_family_changes_source(self):
        a = gen.generate("arithmetic", "medium", 12, 1)
        b = gen.generate("branch", "medium", 12, 1)
        self.assertNotEqual(a.source_text, b.source_text)

    def test_case_id(self):
        s = gen.generate("branch", "high", 24, 3)
        self.assertEqual(s.case_id, "branch_high_s3")

    def test_manifest_row_is_stable(self):
        s = gen.generate("arithmetic", "low", 4, 1)
        self.assertEqual(s.manifest_row(), gen.generate("arithmetic", "low", 4, 1).manifest_row())


class TestABI(unittest.TestCase):
    def test_kernel_signature_present(self):
        for fam in gen.FAMILIES:
            for lvl in gen.LEVELS:
                spec = gen.generate(fam, lvl, 8, 1)
                self.assertIn("uint64_t kernel(const uint64_t *input, size_t n)",
                              spec.source_text,
                              f"{fam}/{lvl} must expose the C ABI symbol")

    def test_includes(self):
        spec = gen.generate("arithmetic", "low", 4, 1)
        self.assertIn("#include <stdint.h>", spec.source_text)
        self.assertIn("#include <stddef.h>", spec.source_text)

    def test_noinlinable(self):
        spec = gen.generate("branch", "low", 4, 1)
        self.assertIn("CS323_NOINLINE", spec.source_text)


class TestNoUndefinedBehaviour(unittest.TestCase):
    """Static filters over the generated C. Conservative, not a proof."""

    def _all_sources(self):
        for fam in gen.FAMILIES:
            for lvl, k in (("low", 4), ("medium", 12), ("high", 24)):
                yield f"{fam}/{lvl}", gen.generate(fam, lvl, k, 1).source_text

    @staticmethod
    def _code_lines(src):
        for ln in src.splitlines():
            s = ln.strip()
            if not s or s.startswith(("/*", "*", "//", "#")):
                continue
            yield ln

    def _code_without_helper(self, src):
        out, skipping = [], False
        for ln in self._code_lines(src):
            if "cs323_rotl(uint64_t v" in ln:
                skipping = True
                continue
            if skipping:
                if ln.strip().startswith("}"):
                    skipping = False
                continue
            out.append(ln)
        return out

    def test_no_signed_arithmetic(self):
        for name, src in self._all_sources():
            stripped = src.replace("uint64_t", "U64").replace("uintmax_t", "U64")
            for ln in self._code_lines(stripped):
                self.assertIsNone(
                    re.search(r"\bint\b(?!\d)", ln),
                    f"{name}: unexpected signed integer type: {ln.strip()[:-40]}")
                self.assertNotIn("(int)", ln, f"{name}: cast to signed int")

    def test_no_division_or_modulo_by_variable(self):
        for name, src in self._all_sources():
            for ln in self._code_lines(src):
                self.assertNotRegex(
                    ln, r"[^*/]/[^/*]|%\s*[A-Za-z_(]",
                    f"{name}: division/modulo could divide by zero: {ln.strip()}")

    def test_shift_amounts_are_compile_time_constants(self):
        """Every shift outside the documented rotate helper has a literal RHS.

        cs323_rotl(v, s) intentionally shifts by a parameter; every call site
        passes a literal (checked by test_rotl_call_sites_use_literal_shift).
        """
        for name, src in self._all_sources():
            for ln in self._code_without_helper(src):
                if "<<" not in ln and ">>" not in ln:
                    continue
                for m in re.finditer(r"(<<|>>)\s*([^;)]+)", ln):
                    rhs = m.group(2).strip()
                    self.assertTrue(
                        bool(re.fullmatch(r"\d+u?", rhs)),
                        f"{name}: non-constant shift amount {rhs!r}")

    def test_rotl_call_sites_use_literal_shift(self):
        for name, src in self._all_sources():
            for m in re.finditer(r"cs323_rotl\(([^;]*?),\s*(\d+)\)", src):
                self.assertRegex(m.group(2), r"^\d+$", f"{name}: bad rotate amount")

    def test_rotl_avoids_shift_by_64(self):
        for name, src in self._all_sources():
            if "cs323_rotl" in src:
                self.assertIn("(64u - s)", src, f"{name}: rotl must avoid shift by 64")

    def test_no_volatile(self):
        for name, src in self._all_sources():
            self.assertNotIn("volatile", src, f"{name}: volatile fakes memory traffic")

    def test_no_io_in_kernel(self):
        for name, src in self._all_sources():
            for bad in ("printf", "malloc", "free(", "fopen", "fwrite"):
                self.assertNotIn(bad, src, f"{name}: I/O inside kernel TU")

    def test_arrays_are_bounds_safe_statically(self):
        for name, src in self._all_sources():
            for m in re.finditer(r"input\[([^\]]+)\]", src):
                idx = m.group(1)
                ok = idx == "i" or bool(re.fullmatch(r"\d+", idx))
                self.assertTrue(ok, f"{name}: unexpected index expression {idx!r}")
            if "input[i]" in src:
                self.assertIn("i < n", src, f"{name}: loop must be bounded by n")


class TestAccumulatorCount(unittest.TestCase):
    def test_number_of_accumulators_matches_target(self):
        spec = gen.generate("arithmetic", "high", 24, 1)
        declared = re.findall(r"uint64_t (a\d+) = ", spec.source_text)
        self.assertEqual(len(declared), 24)

    def test_low_level_smaller(self):
        low = gen.generate("arithmetic", "low", 4, 1).source_text
        high = gen.generate("arithmetic", "high", 24, 1).source_text
        self.assertEqual(len(re.findall(r"uint64_t a\d+ = ", low)), 4)
        self.assertEqual(len(re.findall(r"uint64_t a\d+ = ", high)), 24)
        self.assertLess(len(low), len(high))

    def test_every_accumulator_is_used_in_fold(self):
        spec = gen.generate("branch", "medium", 12, 1)
        for j in range(12):
            self.assertRegex(spec.source_text, rf"\bh \^= a{j}\b")


class TestInputDependence(unittest.TestCase):
    def test_kernel_reads_input_memory(self):
        for fam in gen.FAMILIES:
            spec = gen.generate(fam, "high", 24, 1)
            self.assertIn("input[i]", spec.source_text,
                          f"{fam}: kernel must read run-time input")

    def test_kernel_returns_accumulator_value(self):
        for fam in gen.FAMILIES:
            spec = gen.generate(fam, "high", 24, 1)
            self.assertIn("return h;", spec.source_text)


class TestMatrix(unittest.TestCase):
    def test_matrix_size(self):
        specs = gen.build_matrix(
            ["arithmetic", "branch"], ["low", "medium", "high"],
            {"low": 4, "medium": 12, "high": 24}, [1, 2, 3])
        self.assertEqual(len(specs), 2 * 3 * 3)
        ids = [s.case_id for s in specs]
        self.assertEqual(len(set(ids)), len(ids), "case ids must be unique")

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            gen.generate("nope", "low", 4, 1)
        with self.assertRaises(ValueError):
            gen.generate("arithmetic", "nope", 4, 1)
        with self.assertRaises(ValueError):
            gen.generate("arithmetic", "low", 0, 1)
        with self.assertRaises(ValueError):
            gen.generate("arithmetic", "low", 4, -1)

    def test_pressure_parameter_recorded(self):
        spec = gen.generate("branch", "high", 24, 1)
        self.assertEqual(spec.params["target_pressure"], 24)
        self.assertIn("not a measured value", spec.params["note"])


class TestMinimalExample(unittest.TestCase):
    def test_minimal_kernel_exists_and_matches_abi(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "minimal_kernel.c"
        text = path.read_text(encoding="utf-8")
        self.assertIn("uint64_t kernel(const uint64_t *input, size_t n)", text)


if __name__ == "__main__":
    unittest.main()