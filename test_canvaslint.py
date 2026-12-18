#!/usr/bin/env python3
"""Tests for canvaslint: every rule gets a pass and a fail case,
plus CLI exit-code / --json checks. Run: python3 test_canvaslint.py
Prints ALL PASS and exits 0 when everything passes."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from canvaslint import compare_ab, lint_text, parse_fields  # noqa: E402

GOOD = """\
subject: a lighthouse keeper (weathered coat:1.2)
action: raising a lantern
setting: rocky shore at dusk
style: woodcut print
lighting: low warm lantern light
negative: blurry, extra fingers
model: example-model-v1
seed: 42
sampler: euler_a
steps: 30
guidance: 7.5
width: 1024
height: 1024
condition_conflict: axes=pose, lighting
"""


def rules(result):
    return [i["rule"] for i in result["issues"]]


def variant(old, new):
    assert old in GOOD, old
    return GOOD.replace(old, new, 1)


class TestGoodSpec(unittest.TestCase):
    def test_good_spec_passes_clean(self):
        result = lint_text(GOOD)
        self.assertEqual(result["issues"], [])
        self.assertTrue(result["passed"])

    def test_result_shape(self):
        result = lint_text("subject: x\n")
        self.assertIn("issues", result)
        self.assertIn("passed", result)
        for issue in result["issues"]:
            self.assertEqual(set(issue),
                             {"rule", "severity", "line", "detail"})
            self.assertIn(issue["severity"], ("error", "warning"))


class TestFiveFields(unittest.TestCase):
    def test_missing_field_fails(self):
        result = lint_text(variant("style: woodcut print\n", ""))
        self.assertIn("five_field_missing", rules(result))
        self.assertFalse(result["passed"])

    def test_empty_field_fails(self):
        result = lint_text(variant("action: raising a lantern",
                                   "action:"))
        self.assertIn("five_field_empty", rules(result))
        self.assertFalse(result["passed"])

    def test_wrong_order_fails(self):
        text = variant(
            "subject: a lighthouse keeper (weathered coat:1.2)\n"
            "action: raising a lantern",
            "action: raising a lantern\n"
            "subject: a lighthouse keeper (weathered coat:1.2)")
        result = lint_text(text)
        self.assertIn("five_field_order", rules(result))
        self.assertFalse(result["passed"])

    def test_correct_order_passes(self):
        self.assertNotIn("five_field_order", rules(lint_text(GOOD)))


class TestWeights(unittest.TestCase):
    def test_valid_weight_passes(self):
        self.assertNotIn("weight_syntax", rules(lint_text(GOOD)))
        self.assertNotIn("weight_excessive", rules(lint_text(GOOD)))

    def test_non_numeric_weight_fails(self):
        result = lint_text(variant("(weathered coat:1.2)",
                                   "(weathered coat:strong)"))
        self.assertIn("weight_syntax", rules(result))
        self.assertFalse(result["passed"])

    def test_empty_term_fails(self):
        result = lint_text(variant("(weathered coat:1.2)", "(:1.2)"))
        self.assertIn("weight_syntax", rules(result))
        self.assertFalse(result["passed"])

    def test_non_positive_weight_fails(self):
        result = lint_text(variant("(weathered coat:1.2)",
                                   "(weathered coat:0)"))
        self.assertIn("weight_syntax", rules(result))
        self.assertFalse(result["passed"])

    def test_excessive_weight_warns_but_passes(self):
        # > 1.5 is the stated assumption for the warning ceiling.
        result = lint_text(variant("(weathered coat:1.2)",
                                   "(weathered coat:1.9)"))
        self.assertIn("weight_excessive", rules(result))
        self.assertTrue(result["passed"])

    def test_weight_at_ceiling_does_not_warn(self):
        result = lint_text(variant("(weathered coat:1.2)",
                                   "(weathered coat:1.5)"))
        self.assertNotIn("weight_excessive", rules(result))


class TestNegative(unittest.TestCase):
    def test_present_negative_passes(self):
        result = lint_text(GOOD)
        self.assertNotIn("negative_missing", rules(result))
        self.assertNotIn("negative_empty", rules(result))

    def test_missing_negative_warns(self):
        result = lint_text(variant("negative: blurry, extra fingers\n",
                                   ""))
        self.assertIn("negative_missing", rules(result))
        self.assertTrue(result["passed"])  # warning only

    def test_empty_negative_fails(self):
        result = lint_text(variant("negative: blurry, extra fingers",
                                   "negative:"))
        self.assertIn("negative_empty", rules(result))
        self.assertFalse(result["passed"])

    def test_negative_prompt_alias(self):
        result = lint_text(variant("negative:", "negative_prompt:"))
        self.assertNotIn("negative_missing", rules(result))


class TestMetadata(unittest.TestCase):
    def test_complete_metadata_passes(self):
        result = lint_text(GOOD)
        self.assertNotIn("metadata_missing", rules(result))
        self.assertNotIn("seed_alone", rules(result))

    def test_each_missing_field_fails(self):
        for line in ("model: example-model-v1", "seed: 42",
                     "sampler: euler_a", "steps: 30",
                     "guidance: 7.5", "width: 1024", "height: 1024"):
            with self.subTest(line=line):
                result = lint_text(variant(line + "\n", ""))
                self.assertIn("metadata_missing", rules(result))
                self.assertFalse(result["passed"])

    def test_seed_alone_warns(self):
        text = GOOD
        for line in ("model: example-model-v1\n", "sampler: euler_a\n",
                     "steps: 30\n", "guidance: 7.5\n",
                     "width: 1024\n", "height: 1024\n"):
            text = text.replace(line, "")
        result = lint_text(text)
        self.assertIn("seed_alone", rules(result))

    def test_non_integer_steps_fails(self):
        result = lint_text(variant("steps: 30", "steps: thirty"))
        self.assertIn("metadata_value", rules(result))
        self.assertFalse(result["passed"])


class TestCompareAB(unittest.TestCase):
    BASE = {"model": "m1", "seed": 42, "steps": 30, "guidance": 7.5}

    def test_one_variable_passes(self):
        result = compare_ab(self.BASE, {**self.BASE, "seed": 43})
        self.assertTrue(result["passed"])
        self.assertEqual(result["changed_fields"], ["seed"])
        self.assertEqual(result["issues"], [])

    def test_two_variables_fail(self):
        result = compare_ab(self.BASE,
                            {**self.BASE, "seed": 43, "steps": 40})
        self.assertFalse(result["passed"])
        self.assertIn("ab_single_variable", rules(result))
        self.assertEqual(result["changed_fields"], ["seed", "steps"])

    def test_added_field_counts_as_change(self):
        result = compare_ab(self.BASE,
                            {**self.BASE, "seed": 43, "width": 1024})
        self.assertFalse(result["passed"])

    def test_identical_warns_but_passes(self):
        result = compare_ab(self.BASE, dict(self.BASE))
        self.assertTrue(result["passed"])
        self.assertIn("ab_single_variable", rules(result))

    def test_numeric_string_equality(self):
        result = compare_ab(self.BASE, {**self.BASE, "seed": "42"})
        self.assertEqual(result["changed_fields"], [])


class TestConditionConflict(unittest.TestCase):
    def test_axes_enumerated_passes(self):
        self.assertNotIn("condition_conflict_axes",
                         rules(lint_text(GOOD)))

    def test_none_passes(self):
        result = lint_text(variant(
            "condition_conflict: axes=pose, lighting",
            "condition_conflict: none"))
        self.assertNotIn("condition_conflict_axes", rules(result))

    def test_absent_record_is_not_an_issue(self):
        result = lint_text(variant(
            "condition_conflict: axes=pose, lighting\n", ""))
        self.assertNotIn("condition_conflict_axes", rules(result))

    def test_unenumerated_conflict_fails(self):
        result = lint_text(variant(
            "condition_conflict: axes=pose, lighting",
            "condition_conflict: the pose fights the prompt"))
        self.assertIn("condition_conflict_axes", rules(result))
        self.assertFalse(result["passed"])

    def test_empty_axes_fails(self):
        result = lint_text(variant(
            "condition_conflict: axes=pose, lighting",
            "condition_conflict: axes="))
        self.assertIn("condition_conflict_axes", rules(result))
        self.assertFalse(result["passed"])


class TestTotalScore(unittest.TestCase):
    def test_no_total_score_passes(self):
        self.assertNotIn("total_score", rules(lint_text(GOOD)))

    def test_total_score_warns_but_passes(self):
        result = lint_text(GOOD + "total_score: 87\n")
        self.assertIn("total_score", rules(result))
        self.assertTrue(result["passed"])  # warning only


class TestCLI(unittest.TestCase):
    CLI = [sys.executable,
           str(Path(__file__).resolve().parent / "canvaslint.py")]

    def run_cli(self, text, *extra):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".txt", delete=False,
                encoding="utf-8") as fh:
            fh.write(text)
            path = fh.name
        try:
            return subprocess.run(self.CLI + [path, *extra],
                                  capture_output=True, text=True)
        finally:
            Path(path).unlink()

    def test_cli_pass_exit_0(self):
        proc = self.run_cli(GOOD)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("PASS", proc.stdout)

    def test_cli_fail_exit_1(self):
        proc = self.run_cli(variant("style: woodcut print\n", ""))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("FAIL", proc.stdout)
        self.assertIn("five_field_missing", proc.stdout)

    def test_cli_json_output(self):
        proc = self.run_cli(GOOD + "total_score: 87\n", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["passed"])
        self.assertEqual([i["rule"] for i in payload["issues"]],
                         ["total_score"])

    def test_cli_json_fail_exit_1(self):
        proc = self.run_cli("subject: only this\n", "--json")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["passed"])
        self.assertTrue(payload["issues"])



DSL = """\
frame(width=1024, height=1024)
field subject: "a single cat" count=1 kind=living motion=static
field action: "sitting and looking at the camera" motion=static
field setting: "a quiet studio"
field style: "soft photographic portrait"
field lighting: "warm key light"
object cat at(0.5, 0.55, 1.0) size=0.4 depth=mid
palette warm_gray=#8A7F72:0.6 cream=#F2EAD8:0.4
intent exaggeration=none
"""


class TestVerdictAndDsl(unittest.TestCase):
    def test_verdict_shape_and_lint_unification(self):
        result = lint_text("subject: x\n")
        self.assertEqual(result["schema"], "verdict/1")
        self.assertEqual(result["tool"], "canvaslint")
        self.assertEqual(len(result["lint"]), len(result["issues"]))
        for item, issue in zip(result["lint"], result["issues"]):
            self.assertFalse(item["ok"])
            self.assertEqual(item["rule"], issue["rule"])
            self.assertEqual(item["severity"], issue["severity"])
            self.assertEqual(item["detail"], issue["detail"])
            self.assertEqual(item["line"], issue["line"])
            self.assertIn(item["severity"],
                          ("error", "warning", "note", "none"))
        self.assertEqual(result["errors"],
                         [i for i in result["lint"]
                          if i["severity"] == "error"])
        self.assertEqual(result["warnings"],
                         [i for i in result["lint"]
                          if i["severity"] == "warning"])
        self.assertFalse(result["passed"])

    def test_stillframe_dsl_five_fields_extracted(self):
        fields, duplicates = parse_fields(DSL)
        self.assertEqual(duplicates, [])
        for name in ("subject", "action", "setting", "style", "lighting"):
            self.assertIn(name, fields)
        self.assertEqual(fields["subject"][0], "a single cat")
        self.assertEqual(fields["width"], ("1024", 1))
        self.assertEqual(fields["height"], ("1024", 1))
        # No five-field issues; only the still-missing metadata rules fire.
        result = lint_text(DSL)
        self.assertNotIn("five_field_missing", rules(result))
        self.assertNotIn("five_field_order", rules(result))

    def test_stillframe_dsl_plus_label_metadata_passes(self):
        text = DSL + ("negative: blurry\nmodel: m\nseed: 42\n"
                      "sampler: euler_a\nsteps: 30\nguidance: 7.5\n")
        result = lint_text(text)
        self.assertTrue(result["passed"], result["issues"])
        self.assertEqual(result["lint"], [])


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromModule(
        sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.wasSuccessful():
        print(f"ALL PASS ({result.testsRun} tests)")
        sys.exit(0)
    sys.exit(1)
