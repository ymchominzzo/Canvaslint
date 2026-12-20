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
from canvaslint import (compare_ab, content_hash, lint_text,  # noqa: E402
                        parse_fields, parse_skill_packs, parse_trace_id)

CHOREO_SHA = "0123456789abcdef0123456789abcdef01234567"
SWORD_SHA = "89abcdef0123456789abcdef0123456789abcdef"
STILLGEN_SHA = "fedcba9876543210fedcba9876543210fedcba98"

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
trace_id: beat:lighthouse>shot:wide-1>dsl:keeper-v1
skill_packs: choreo@0123456789abcdef0123456789abcdef01234567, swordskill@89abcdef0123456789abcdef0123456789abcdef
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
                      "sampler: euler_a\nsteps: 30\nguidance: 7.5\n"
                      "trace_id: dsl:cat-v1\n"
                      f"skill_packs: stillframe@{CHOREO_SHA}\n")
        result = lint_text(text)
        self.assertTrue(result["passed"], result["issues"])
        self.assertEqual(result["lint"], [])


class TestTraceId(unittest.TestCase):
    def test_valid_chain_in_result(self):
        result = lint_text(GOOD)
        self.assertEqual(result["trace_id"],
                         "beat:lighthouse>shot:wide-1>dsl:keeper-v1")
        self.assertNotIn("trace_id_missing", rules(result))
        self.assertNotIn("trace_id_format", rules(result))

    def test_all_stages_and_single_segment_pass(self):
        full = variant(
            "trace_id: beat:lighthouse>shot:wide-1>dsl:keeper-v1",
            "trace_id: beat:b1>shot:s1>dsl:d1>frame:f1>check:c1")
        self.assertTrue(lint_text(full)["passed"])
        single = variant(
            "trace_id: beat:lighthouse>shot:wide-1>dsl:keeper-v1",
            "trace_id: dsl:keeper-v1")
        self.assertEqual(lint_text(single)["trace_id"], "dsl:keeper-v1")

    def test_spaces_around_separator_normalised(self):
        result = lint_text(variant(
            "beat:lighthouse>shot:wide-1",
            "beat:lighthouse > shot:wide-1"))
        self.assertEqual(result["trace_id"],
                         "beat:lighthouse>shot:wide-1>dsl:keeper-v1")

    def test_missing_warns_but_passes_legacy(self):
        result = lint_text(variant(
            "trace_id: beat:lighthouse>shot:wide-1>dsl:keeper-v1\n", ""))
        self.assertIn("trace_id_missing", rules(result))
        self.assertTrue(result["passed"])  # warning only, legacy compat
        self.assertIsNone(result["trace_id"])

    def test_malformed_ids_fail(self):
        for bad in ("beat:Lighthouse",          # slug charset
                    "scene:lighthouse",          # unknown stage
                    "beat:",                     # empty slug
                    "lighthouse",                # no stage prefix
                    "shot:wide-1>beat:lighthouse",  # out of order
                    "beat:a>beat:b",             # repeated stage
                    "beat:a>",                   # empty segment
                    "beat:a b"):                 # space in slug
            with self.subTest(bad=bad):
                result = lint_text(variant(
                    "beat:lighthouse>shot:wide-1>dsl:keeper-v1", bad))
                self.assertIn("trace_id_format", rules(result))
                self.assertFalse(result["passed"])
                self.assertIsNone(result["trace_id"])

    def test_empty_trace_id_fails(self):
        result = lint_text(variant(
            "trace_id: beat:lighthouse>shot:wide-1>dsl:keeper-v1",
            "trace_id:"))
        self.assertIn("trace_id_format", rules(result))
        self.assertFalse(result["passed"])

    def test_parse_trace_id_helper(self):
        self.assertEqual(parse_trace_id("beat:a>frame:f-2"),
                         [("beat", "a"), ("frame", "f-2")])
        with self.assertRaises(ValueError):
            parse_trace_id("beat:a>beat:b")


class TestContentHash(unittest.TestCase):
    def test_hash_shape_and_in_result(self):
        result = lint_text(GOOD)
        self.assertRegex(result["content_hash"], r"^[0-9a-f]{12}$")
        self.assertEqual(result["content_hash"], content_hash(GOOD))

    def test_whitespace_and_line_shifts_keep_hash(self):
        shifted = "\n\n  " + GOOD.replace("\n", "  \r\n") + "\n\n"
        self.assertEqual(content_hash(shifted), content_hash(GOOD))
        spaced = GOOD.replace("subject: a lighthouse",
                              "subject:   a\tlighthouse")
        self.assertEqual(content_hash(spaced), content_hash(GOOD))

    def test_inserted_declaration_changes_hash_not_trace(self):
        # The pipeline hole this closes: inserting a line shifts every
        # line number below it, but trace_id stays the join key and
        # content_hash flags that the body drifted.
        inserted = GOOD.replace("action:", "note: inserted\naction:", 1)
        before, after = lint_text(GOOD), lint_text(inserted)
        self.assertEqual(before["trace_id"], after["trace_id"])
        self.assertNotEqual(before["content_hash"],
                            after["content_hash"])


class TestSkillPacks(unittest.TestCase):
    def test_valid_packs_parsed_into_result(self):
        result = lint_text(GOOD)
        self.assertEqual(result["skill_packs"],
                         {"choreo": CHOREO_SHA, "swordskill": SWORD_SHA})
        self.assertNotIn("skill_packs_missing", rules(result))
        self.assertNotIn("skill_packs_unknown", rules(result))

    def test_missing_warns_but_passes_legacy(self):
        result = lint_text(variant(
            f"skill_packs: choreo@{CHOREO_SHA}, "
            f"swordskill@{SWORD_SHA}\n", ""))
        self.assertIn("skill_packs_missing", rules(result))
        self.assertTrue(result["passed"])  # warning only, legacy compat
        self.assertEqual(result["skill_packs"], {})

    def test_bad_hash_or_entry_fails(self):
        for bad in ("choreo@abc123",                 # short hash
                    "choreo@" + "g" * 40,            # non-hex
                    "choreo@" + "a" * 41,            # long hash
                    "choreo",                        # no @hash
                    f"choreo@{CHOREO_SHA},",         # empty entry
                    f"choreo@{CHOREO_SHA}, choreo@{SWORD_SHA}"):  # dup
            with self.subTest(bad=bad):
                result = lint_text(variant(
                    f"choreo@{CHOREO_SHA}, swordskill@{SWORD_SHA}", bad))
                self.assertIn("skill_packs_format", rules(result))
                self.assertFalse(result["passed"])
                self.assertEqual(result["skill_packs"], {})

    def test_empty_skill_packs_fails(self):
        result = lint_text(variant(
            f"skill_packs: choreo@{CHOREO_SHA}, "
            f"swordskill@{SWORD_SHA}", "skill_packs:"))
        self.assertIn("skill_packs_format", rules(result))
        self.assertFalse(result["passed"])

    def test_unknown_repo_warns_but_passes(self):
        result = lint_text(variant(
            f"choreo@{CHOREO_SHA}, swordskill@{SWORD_SHA}",
            f"choreo@{CHOREO_SHA}, nosuchskill@{SWORD_SHA}"))
        self.assertIn("skill_packs_unknown", rules(result))
        self.assertTrue(result["passed"])
        self.assertEqual(result["skill_packs"]["nosuchskill"], SWORD_SHA)

    def test_all_known_repos_accepted(self):
        known = ["worldskill", "scenarioskill", "characterskill",
                 "affectskill", "directingskill", "choreo",
                 "swordskill", "danceskill", "stillframe",
                 "canvaslint", "framecheck", "stillgen"]
        value = ", ".join(f"{name}@{CHOREO_SHA}" for name in known)
        result = lint_text(variant(
            f"choreo@{CHOREO_SHA}, swordskill@{SWORD_SHA}", value))
        self.assertNotIn("skill_packs_unknown", rules(result))
        self.assertEqual(len(result["skill_packs"]), len(known))

    def test_stillgen_pack_passes_without_warning(self):
        # stillgen compiles the image spec and hands it to canvaslint;
        # it is a known pack, so it must not raise skill_packs_unknown.
        result = lint_text(variant(
            f"choreo@{CHOREO_SHA}, swordskill@{SWORD_SHA}",
            f"stillgen@{STILLGEN_SHA}"))
        self.assertTrue(result["passed"], result["issues"])
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["skill_packs"], {"stillgen": STILLGEN_SHA})
        self.assertNotIn("skill_packs_unknown", rules(result))

    def test_uppercase_hash_lowercased(self):
        result = lint_text(variant(CHOREO_SHA, CHOREO_SHA.upper()))
        self.assertEqual(result["skill_packs"]["choreo"], CHOREO_SHA)

    def test_parse_skill_packs_helper(self):
        self.assertEqual(parse_skill_packs(f"choreo@{CHOREO_SHA}"),
                         {"choreo": CHOREO_SHA})
        with self.assertRaises(ValueError):
            parse_skill_packs("choreo@xyz")

    def test_trace_fields_present_even_on_failure(self):
        result = lint_text("subject: only this\n")
        self.assertFalse(result["passed"])
        self.assertIsNone(result["trace_id"])
        self.assertRegex(result["content_hash"], r"^[0-9a-f]{12}$")
        self.assertEqual(result["skill_packs"], {})


class TestVectorLayers(unittest.TestCase):
    """Vector layer declaration lint (2026-12-19 design, 5-6 sections)."""

    @staticmethod
    def text(*lines):
        return GOOD + "\n".join(lines) + "\n"

    @staticmethod
    def coupling(src, dst, gain=0.5, lag=0, transfer="linear"):
        return json.dumps({"from": src, "to": dst, "gain": gain,
                           "lag_frames": lag, "transfer": transfer})

    def test_vector_good_declaration_passes_clean(self):
        text = self.text(
            'vector_layers: {"dial": "realistic", "couplings": ['
            + self.coupling("subject.velocity", "camera.velocity",
                            0.65, 4, "spring") + ", "
            + self.coupling("camera.velocity", "background.parallax",
                            -0.8, 0, "linear") + "]}",
            'vector_layer: {"name": "style", "anchor_radius": 0.35, '
            '"palette_shares": [0.6, 0.3, 0.1]}',
            'vector_layer: {"name": "camera", "anchor": '
            '{"axis_side": 1}, "damping": 0.35}',
            'vector_motion: {"layer": "subject", "mode": "absolute"}',
        )
        result = lint_text(text)
        self.assertEqual(result["issues"], [])
        self.assertTrue(result["passed"])
        self.assertTrue(result["vector_layers"]["declared"])
        self.assertEqual(result["vector_layers"]["edge_count"], 2)
        self.assertEqual(result["vector_layers"]["layer_count"], 2)

    def test_no_vector_lines_means_not_declared(self):
        result = lint_text(GOOD)
        self.assertEqual(result["issues"], [])
        self.assertFalse(result["vector_layers"]["declared"])

    def test_repeated_vector_labels_not_duplicate_field(self):
        text = self.text(
            'vector_layer: {"name": "style", "anchor_radius": 0.35}',
            'vector_layer: {"name": "camera", "anchor": {"axis_side": 1}}',
            'vector_coupling: ' + self.coupling("subject.velocity",
                                                "camera.velocity", 0.5, 4, "spring"),
            'vector_coupling: ' + self.coupling("camera.velocity",
                                                "background.parallax", -0.8),
        )
        result = lint_text(text)
        self.assertNotIn("duplicate_field", rules(result))
        self.assertEqual(result["issues"], [])

    def test_cycle_gain_sum_over_one_blocked(self):
        text = self.text(
            'vector_coupling: ' + self.coupling("subject.velocity", "camera.velocity", 0.8, 2),
            'vector_coupling: ' + self.coupling("camera.velocity", "background.parallax", -0.7, 1),
            'vector_coupling: ' + self.coupling("background.parallax", "style.intensity", 0.6, 1),
            'vector_coupling: ' + self.coupling("style.intensity", "subject.velocity", 0.5, 1),
        )
        result = lint_text(text)
        self.assertFalse(result["passed"])
        self.assertIn("vector_cycle_divergence", rules(result))
        # the acceptance case: cycle blocked by canvaslint
        issue = next(i for i in result["issues"]
                     if i["rule"] == "vector_cycle_divergence")
        self.assertEqual(issue["severity"], "error")
        self.assertIn("sum|gain|", issue["detail"])

    def test_cycle_under_one_only_warns(self):
        text = self.text(
            'vector_coupling: ' + self.coupling("camera.velocity", "style.intensity", 0.3, 1),
            'vector_coupling: ' + self.coupling("style.intensity", "camera.velocity", 0.3, 1),
        )
        result = lint_text(text)
        self.assertTrue(result["passed"], result["issues"])
        self.assertIn("vector_cycle", rules(result))
        self.assertNotIn("vector_cycle_divergence", rules(result))

    def test_dial_scaling_applies_to_cycle_lint(self):
        text = self.text(
            'vector_layers: {"dial": "cartoon"}',
            'vector_coupling: ' + self.coupling("camera.velocity", "style.intensity", 0.3),
            'vector_coupling: ' + self.coupling("style.intensity", "camera.velocity", 0.3),
        )
        result = lint_text(text)
        self.assertFalse(result["passed"])
        self.assertIn("vector_cycle_divergence", rules(result))

    def test_background_independent_and_parallax_sign(self):
        result = lint_text(self.text(
            'vector_layer: {"name": "background", "independent": true}'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_background_independent", rules(result))

        result = lint_text(self.text(
            'vector_coupling: ' + self.coupling("camera.velocity",
                                                "background.parallax", 0.8)))
        self.assertFalse(result["passed"])
        self.assertIn("vector_parallax_sign", rules(result))

        result = lint_text(self.text(
            'vector_coupling: ' + self.coupling("subject.velocity",
                                                "background.speed_near", -0.5)))
        self.assertFalse(result["passed"])
        self.assertIn("vector_background_independent", rules(result))

        result = lint_text(self.text(
            'vector_coupling: ' + self.coupling("camera.velocity",
                                                "background.parallax", -0.8)))
        self.assertTrue(result["passed"], result["issues"])

    def test_camera_axis_side_conflict_and_target(self):
        result = lint_text(self.text(
            'vector_layer: {"name": "camera", "anchor": {"axis_side": 1}, '
            '"axis_side": -1}'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_axis_side_conflict", rules(result))

        result = lint_text(self.text(
            'vector_layer: {"name": "camera", "anchor": {"axis_side": 0}}'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_axis_side_conflict", rules(result))

        result = lint_text(self.text(
            'vector_coupling: ' + self.coupling("affect.arousal",
                                                "camera.axis_side", 0.1)))
        self.assertTrue(result["passed"], result["issues"])
        self.assertIn("vector_axis_side_target", rules(result))

    def test_style_anchor_radius_lint(self):
        result = lint_text(self.text(
            'vector_layer: {"name": "style", "anchor_radius": 0.56}'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_anchor_radius_exceeded", rules(result))

        result = lint_text(self.text(
            'vector_layer: {"name": "style", "anchor_radius": -0.1}'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_anchor_radius_exceeded", rules(result))

        result = lint_text(self.text(
            'vector_layer: {"name": "style", "anchor_radius": null}'))
        self.assertTrue(result["passed"], result["issues"])
        self.assertIn("vector_style_anchor_missing", rules(result))

        result = lint_text(self.text(
            'vector_layer: {"name": "style", "palette_shares": [0.6, 0.3, 0.1]}'))
        self.assertTrue(result["passed"], result["issues"])
        self.assertIn("vector_style_anchor_missing", rules(result))

        result = lint_text(self.text(
            'vector_layer: {"name": "style", "anchor_radius": 0.35}'))
        self.assertTrue(result["passed"], result["issues"])
        self.assertNotIn("vector_style_anchor_missing", rules(result))

    def test_palette_shares_lint(self):
        result = lint_text(self.text(
            'vector_layer: {"name": "style", "anchor_radius": 0.35, '
            '"palette_shares": [0.5, 0.2]}'))
        self.assertTrue(result["passed"], result["issues"])
        self.assertIn("vector_palette_shares_sum", rules(result))

        result = lint_text(self.text(
            'vector_layer: {"name": "style", "anchor_radius": 0.35, '
            '"palette_shares": [0.7, -0.1, 0.4]}'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_palette_shares_invalid", rules(result))

    def test_double_count_subject_and_camera_absolute(self):
        # structured: both absolute -> blocked
        result = lint_text(self.text(
            'vector_motion: {"layer": "subject", "mode": "absolute"}',
            'vector_motion: {"layer": "camera", "mode": "absolute"}'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_double_count", rules(result))
        self.assertTrue(result["vector_layers"]["double_count"])

        # one absolute + one relative -> fine
        result = lint_text(self.text(
            'vector_motion: {"layer": "subject", "mode": "absolute"}',
            'vector_motion: {"layer": "camera", "mode": "relative"}'))
        self.assertTrue(result["passed"], result["issues"])
        self.assertNotIn("vector_double_count", rules(result))

        # vector_layers shorthand
        result = lint_text(self.text(
            'vector_layers: {"subject_motion": "absolute", '
            '"camera_motion": "absolute"}'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_double_count", rules(result))

        # compiled marker phrases together in the text -> blocked
        result = lint_text(self.text(
            'note: 피사체 절대 운동(월드 기준): 돌진, 카메라 절대 운동(월드 기준): 트래킹'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_double_count", rules(result))

    def test_affect_reverse_inference_blocked(self):
        result = lint_text(self.text(
            'vector_coupling: ' + self.coupling("style.intensity",
                                                "affect.arousal", 0.2)))
        self.assertFalse(result["passed"])
        self.assertIn("vector_affect_reverse_inference", rules(result))

    def test_unknown_transfer_channel_layer_and_format(self):
        result = lint_text(self.text(
            'vector_coupling: ' + self.coupling("subject.velocity",
                                                "camera.velocity", 0.5, 0, "magic")))
        self.assertFalse(result["passed"])
        self.assertIn("vector_transfer_unknown", rules(result))

        result = lint_text(self.text(
            'vector_coupling: ' + self.coupling("subject.nope", "camera.velocity")))
        self.assertFalse(result["passed"])
        self.assertIn("vector_channel_unknown", rules(result))

        result = lint_text(self.text(
            'vector_layer: {"name": "lighting", "anchor_radius": 0.2}'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_layer_unknown", rules(result))

        result = lint_text(self.text('vector_coupling: {not json'))
        self.assertFalse(result["passed"])
        self.assertIn("vector_format", rules(result))

    def test_fixed_anchor_missing_warning(self):
        result = lint_text(self.text(
            'vector_coupling: ' + self.coupling("subject.velocity", "camera.velocity", 0.3),
            'vector_coupling: ' + self.coupling("camera.velocity", "background.parallax", -0.5),
            'vector_coupling: ' + self.coupling("background.parallax", "style.saturation", 0.2),
            'vector_coupling: ' + self.coupling("subject.facing", "affect.dominance", 0.1),
            'vector_coupling: ' + self.coupling("affect.dominance", "subject.facing", 0.1),
        ))
        # every one of the 5 layers has an incoming edge -> warning only
        self.assertIn("vector_fixed_anchor_missing", rules(result))
        self.assertTrue(result["passed"])

    def test_fixed_anchor_counts_layers_not_channels(self):
        # Regression for the dst_layer unpacking bug: _v_parse_address returns
        # (layer, channel, ok).  Five distinct destination CHANNELS spread over
        # only two layers must not satisfy "every one of the 5 layers has an
        # incoming edge".
        text = self.text(
            'vector_coupling: ' + self.coupling("camera.velocity", "subject.velocity", 0.1),
            'vector_coupling: ' + self.coupling("camera.velocity", "subject.accel", 0.1),
            'vector_coupling: ' + self.coupling("camera.velocity", "subject.facing", 0.1),
            'vector_coupling: ' + self.coupling("camera.velocity", "style.intensity", 0.1),
            'vector_coupling: ' + self.coupling("camera.velocity", "style.saturation", 0.1),
        )
        result = lint_text(text)
        self.assertNotIn("vector_fixed_anchor_missing", rules(result))
        self.assertTrue(result["passed"], result["issues"])


class TestActionBlockingPrompt(unittest.TestCase):
    """Action blocking prompt lint (2026-12-19, blocking_prompt_* rules)."""

    @staticmethod
    def action(text, extra=""):
        return variant("action: raising a lantern", "action: " + text) + extra

    def blocking_rules(self, result):
        return [r for r in rules(result) if r.startswith("blocking_")]

    def test_good_spec_has_no_blocking_issues(self):
        self.assertEqual(self.blocking_rules(lint_text(GOOD)), [])

    def test_weave_unannounced_is_error(self):
        result = lint_text(self.action(
            "the trio weaving past each other while sujin darts behind taeho"))
        self.assertFalse(result["passed"])
        self.assertIn("blocking_prompt_weave", rules(result))
        self.assertEqual(
            next(i for i in result["issues"]
                 if i["rule"] == "blocking_prompt_weave")["severity"], "error")

    def test_declared_movement_allows_weave(self):
        decl = ('blocking: {"movements": [{"actor": "sujin", "kind": '
                '"weave", "path": "front arc", "t_start": 1, "t_end": 2}]}\n')
        result = lint_text(self.action("the trio weaving past each other", decl))
        self.assertNotIn("blocking_prompt_weave", rules(result))
        self.assertTrue(result["passed"], result["issues"])

    def test_depth_plane_split_warns(self):
        result = lint_text(self.action("front=three survivors, back=zombie horde"))
        self.assertIn("blocking_prompt_depth_plane", rules(result))
        self.assertTrue(result["passed"])  # warning only

    def test_melee_range_warns_without_contact_distance(self):
        result = lint_text(self.action("minsu twists a zombie's wrist krav maga style"))
        self.assertIn("blocking_prompt_melee_range", rules(result))
        self.assertTrue(result["passed"])
        # contact distance declared -> clean
        ok = lint_text(self.action(
            "minsu twists a zombie's wrist krav maga style at 0.7 m contact"))
        self.assertNotIn("blocking_prompt_melee_range", rules(ok))

    def test_friendly_fire_warns(self):
        result = lint_text(self.action("sujin and taeho standing facing each other"))
        self.assertIn("blocking_prompt_friendly_fire", rules(result))

    def test_exaggeration_triggers_warn(self):
        result = lint_text(self.action(
            "the blade scrapes orange sparks while a bright muzzle flash and "
            "spinning brass casing fly off"))
        got = rules(result)
        self.assertEqual(got.count("blocking_prompt_exaggeration"), 3, got)
        self.assertTrue(result["passed"])  # warning only

    def test_physics_causation_triad(self):
        bad = lint_text(self.action("taeho shoves the front rank flat"))
        self.assertFalse(bad["passed"])
        self.assertIn("blocking_prompt_physics_causation", rules(bad))
        ok = lint_text(self.action(
            "taeho drives his boot sole into the chest, force backward, and "
            "the zombie collapses flat on its back"))
        self.assertNotIn("blocking_prompt_physics_causation", rules(ok))

    def test_offhand_pin_required_for_shooting(self):
        bad = lint_text(self.action("minsu fires a point-blank pistol shot"))
        self.assertFalse(bad["passed"])
        self.assertIn("blocking_prompt_offhand", rules(bad))
        ok = lint_text(self.action(
            "minsu fires a compact 9mm pistol at the enemy, two-handed pistol grip"))
        self.assertNotIn("blocking_prompt_offhand", rules(ok))
        pin_decl = ('blocking: {"cast": [{"id": "minsu", "faction": "ally", '
                    '"off_hand": "off-hand tucked at chest"}]}\n')
        ok2 = lint_text(self.action("minsu fires a pistol shot at the enemy", pin_decl))
        self.assertNotIn("blocking_prompt_offhand", rules(ok2))

    def test_grapple_and_shoot_mixed_in_one_sentence(self):
        result = lint_text(self.action(
            "minsu twists the wrist and fires a point-blank shot, finger on "
            "the grip"))
        self.assertIn("blocking_prompt_offhand", rules(result))
        self.assertFalse(result["passed"])

    def test_empty_hand_grab_air(self):
        result = lint_text(self.action("minsu reaches out and grabs at nothing"))
        self.assertIn("blocking_prompt_offhand", rules(result))

    def test_blocking_declaration_must_be_json(self):
        result = lint_text(self.action("walking", "blocking: {not json\n"))
        self.assertIn("blocking_format", rules(result))
        self.assertFalse(result["passed"])

    def test_zombie_prompt_text_full_scan(self):
        zombie = (
            "taeho sweeps his greatsword in a wide arc that throws orange sparks "
            "off the wet asphalt, sujin ducks under the sweep and darts behind "
            "his back, minsu steps over her low crouch, twists a zombie's wrist "
            "krav maga style, elbows it and fires a point-blank pistol shot with "
            "a bright muzzle flash and a spinning brass casing; trio weaving past "
            "each other; taeho cross-guards his greatsword like a gladiator "
            "shield to shove the front rank back")
        result = lint_text(self.action(zombie))
        self.assertFalse(result["passed"])
        got = set(rules(result))
        for expected in ("blocking_prompt_weave", "blocking_prompt_melee_range",
                         "blocking_prompt_exaggeration",
                         "blocking_prompt_physics_causation",
                         "blocking_prompt_offhand"):
            self.assertIn(expected, got)


class TestBeatWindowAndI2VAnchor(unittest.TestCase):
    """Beat trim & I2V anchor lint (2026-12-20, harness principles 1+3)."""

    I2V_DECL = (
        "beat_window: [1.5, 3.5]\n"
        "start_frame: frames/s01_start.png\n"
        'character_refs: ["sheet-minsu.png", "sheet-taeho.png"]\n'
        "generation_mode: i2v\n"
        "clip_duration: 8\n"
    )

    def i2v_rules(self, result):
        return [r for r in rules(result)
                if r.startswith(("beat_window", "i2v_", "generation_mode"))]

    def test_legacy_spec_is_out_of_scope_and_clean(self):
        result = lint_text(GOOD)
        self.assertEqual(self.i2v_rules(result), [])
        self.assertEqual(result["issues"], [])
        self.assertFalse(result["i2v_anchor"]["in_scope"])
        self.assertTrue(result["passed"])

    def test_valid_i2v_declaration_passes_clean(self):
        result = lint_text(GOOD + self.I2V_DECL)
        self.assertEqual(result["issues"], [])
        self.assertTrue(result["passed"])
        anchor = result["i2v_anchor"]
        self.assertTrue(anchor["in_scope"])
        self.assertTrue(anchor["complete"])
        self.assertEqual(anchor["start_frame"], "frames/s01_start.png")
        self.assertEqual(anchor["character_refs"],
                         ["sheet-minsu.png", "sheet-taeho.png"])
        self.assertEqual(anchor["beat_window"]["duration_s"], 2.0)
        self.assertTrue(anchor["beat_window"]["in_recommended_band"])

    def test_missing_anchors_warn_by_default_and_error_when_required(self):
        # in-scope via beat_window only -> anchor gaps are warnings
        result = lint_text(GOOD + "beat_window: [1.5, 3.5]\n")
        got = rules(result)
        self.assertIn("i2v_start_frame_missing", got)
        self.assertIn("i2v_character_refs_missing", got)
        self.assertNotIn("beat_window_missing", got)
        self.assertTrue(result["passed"])
        self.assertFalse(result["i2v_anchor"]["complete"])
        for issue in result["issues"]:
            if issue["rule"].startswith("i2v_"):
                self.assertEqual(issue["severity"], "warning")
        # require_i2v=True turns the same gaps into errors
        strict = lint_text(GOOD, require_i2v=True)
        self.assertFalse(strict["passed"])
        err = {i["rule"]: i["severity"] for i in strict["issues"]}
        self.assertEqual(err.get("i2v_start_frame_missing"), "error")
        self.assertEqual(err.get("i2v_character_refs_missing"), "error")
        self.assertEqual(err.get("beat_window_missing"), "warning")
        self.assertTrue(strict["i2v_anchor"]["required"])
        # strict with a complete anchor set passes
        ok = lint_text(GOOD + self.I2V_DECL, require_i2v=True)
        self.assertTrue(ok["passed"], ok["issues"])
        self.assertEqual(self.i2v_rules(ok), [])

    def test_i2v_anchor_without_beat_window_warns(self):
        decl = ("start_frame: frames/s01_start.png\n"
                'character_refs: ["sheet-minsu.png"]\n')
        result = lint_text(GOOD + decl)
        self.assertIn("beat_window_missing", rules(result))
        self.assertTrue(result["passed"])  # warning only
        self.assertTrue(result["i2v_anchor"]["complete"])

    def test_t2v_only_generation_is_blocked(self):
        for mode in ("t2v", "text_to_video", "text-only", "T2V"):
            result = lint_text(GOOD + f"generation_mode: {mode}\n")
            self.assertFalse(result["passed"], mode)
            self.assertIn("i2v_t2v_blocked", rules(result), mode)
        ok = lint_text(GOOD + self.I2V_DECL)
        self.assertNotIn("i2v_t2v_blocked", rules(ok))
        unknown = lint_text(GOOD + "generation_mode: magic\n")
        self.assertIn("generation_mode_unknown", rules(unknown))
        self.assertTrue(unknown["passed"])  # warning only

    def test_beat_window_formats_accepted(self):
        for value in ('[1.5, 3.5]', '{"start_s": 1.5, "end_s": 3.5}',
                      '1.5-3.5', '1.5~3.5', '1.5, 3.5'):
            text = (GOOD + "start_frame: frames/a.png\n"
                    'character_refs: ["sheet.png"]\n'
                    f"beat_window: {value}\n")
            result = lint_text(text)
            self.assertEqual(self.i2v_rules(result), [], value)
            self.assertEqual(result["i2v_anchor"]["beat_window"]["start_s"], 1.5)
            self.assertEqual(result["i2v_anchor"]["beat_window"]["end_s"], 3.5)

    def test_beat_window_malformed_is_error(self):
        for value in ('not-a-window', '[1.5]', '{"start_s": "a", "end_s": 3}',
                      '[]', 'abc-3'):
            text = GOOD + f"beat_window: {value}\n"
            result = lint_text(text)
            self.assertIn("beat_window_format", rules(result), value)
            self.assertFalse(result["passed"], value)

    def test_beat_window_range_and_bounds(self):
        bad = lint_text(GOOD + "beat_window: [-1, 2]\n")
        self.assertIn("beat_window_range", rules(bad))
        rev = lint_text(GOOD + "beat_window: [3.5, 1.5]\n")
        self.assertIn("beat_window_range", rules(rev))
        self.assertFalse(rev["passed"])
        over = lint_text(GOOD + "beat_window: [6.5, 8.5]\nclip_duration: 8\n")
        self.assertIn("beat_window_bounds", rules(over))
        self.assertFalse(over["passed"])

    def test_beat_window_length_bands(self):
        # ideal 1.5-3.5: clean
        ok = lint_text(GOOD + "beat_window: [2, 4]\n")
        self.assertNotIn("beat_window_length", rules(ok))
        # 1.0-4.0 recommended band edge but outside ideal -> clean, flagged
        edge = lint_text(GOOD + "beat_window: [0.5, 1.5]\n")
        self.assertNotIn("beat_window_length", rules(edge))
        self.assertFalse(
            edge["i2v_anchor"]["beat_window"]["in_recommended_band"])
        # outside 1.0-4.0 -> warning (still passes)
        warn = lint_text(GOOD + "beat_window: [0, 0.8]\n")
        self.assertIn("beat_window_length", rules(warn))
        sev = next(i["severity"] for i in warn["issues"]
                   if i["rule"] == "beat_window_length")
        self.assertEqual(sev, "warning")
        self.assertTrue(warn["passed"])
        # outside hard 0.5-8.0 -> error
        for value in ('[0, 0.3]', '[0, 8.5]'):
            hard = lint_text(GOOD + f"beat_window: {value}\n")
            self.assertIn("beat_window_length", rules(hard), value)
            sev = next(i["severity"] for i in hard["issues"]
                       if i["rule"] == "beat_window_length")
            self.assertEqual(sev, "error", value)
            self.assertFalse(hard["passed"], value)

    def test_start_frame_empty_or_malformed(self):
        empty = lint_text(GOOD + "start_frame:\ncharacter_refs: [\"a.png\"]\n")
        self.assertIn("i2v_start_frame_empty", rules(empty))
        self.assertFalse(empty["passed"])
        bad_obj = lint_text(
            GOOD + 'start_frame: {"foo": "bar"}\ncharacter_refs: ["a.png"]\n')
        self.assertIn("i2v_start_frame_format", rules(bad_obj))
        bad_json = lint_text(
            GOOD + "start_frame: {not json\ncharacter_refs: [\"a.png\"]\n")
        self.assertIn("i2v_start_frame_format", rules(bad_json))
        # object form with a known key is accepted
        ok = lint_text(
            GOOD + 'start_frame: {"ref": "frames/a.png", "prompt": "wide"}\n'
            'character_refs: ["a.png"]\nbeat_window: [1.5, 3.5]\n')
        self.assertEqual(self.i2v_rules(ok), [])
        self.assertTrue(ok["passed"], ok["issues"])

    def test_character_refs_empty_or_malformed(self):
        empty = lint_text(GOOD + "start_frame: f.png\ncharacter_refs: []\n")
        self.assertIn("i2v_character_refs_empty", rules(empty))
        self.assertFalse(empty["passed"])
        blank = lint_text(GOOD + "start_frame: f.png\ncharacter_refs:\n")
        self.assertIn("i2v_character_refs_empty", rules(blank))
        bad = lint_text(
            GOOD + 'start_frame: f.png\ncharacter_refs: [""]\n')
        self.assertIn("i2v_character_refs_format", rules(bad))
        bad_json = lint_text(
            GOOD + "start_frame: f.png\ncharacter_refs: [not json\n")
        self.assertIn("i2v_character_refs_format", rules(bad_json))
        # comma-separated plain list and object entries accepted
        ok = lint_text(
            GOOD + "start_frame: f.png\ncharacter_refs: minsu.png, taeho.png\n"
            "beat_window: [1.5, 3.5]\n")
        self.assertEqual(ok["i2v_anchor"]["character_refs"],
                         ["minsu.png", "taeho.png"])
        ok2 = lint_text(
            GOOD + "start_frame: f.png\n"
            'character_refs: [{"ref": "sheet.png", "role": "identity"}]\n'
            "beat_window: [1.5, 3.5]\n")
        self.assertEqual(self.i2v_rules(ok2), [])
        self.assertTrue(ok2["passed"], ok2["issues"])

    def test_cli_require_i2v_flag(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "spec.txt"
            path.write_text(GOOD, encoding="utf-8")
            warn = subprocess.run([sys.executable, "canvaslint.py", str(path),
                                   "--json"], capture_output=True, text=True)
            self.assertEqual(warn.returncode, 0, warn.stderr)
            strict = subprocess.run([sys.executable, "canvaslint.py", str(path),
                                     "--require-i2v", "--json"],
                                    capture_output=True, text=True)
            self.assertEqual(strict.returncode, 1, strict.stderr)
            data = json.loads(strict.stdout)
            self.assertIn("i2v_start_frame_missing", rules(data))
            self.assertTrue(data["i2v_anchor"]["required"])


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromModule(
        sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.wasSuccessful():
        print(f"ALL PASS ({result.testsRun} tests)")
        sys.exit(0)
    sys.exit(1)
