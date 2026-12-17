"""The analyses behind the API, from an upload to the answer."""

import json
import shutil
import tempfile
from unittest.mock import patch

import numpy as np
import pandas as pd
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APITestCase

from .agent_service import compare_model_variants
from .models import CausalGraph
from .services import (
    assess_overlap,
    compute_confounder_sensitivity_sweep,
    compute_root_cause_attributions,
    judge_refutations,
    preprocess_data_frame_for_causal,
    summarize_robustness,
)


class ApiTestCase(APITestCase):
    def setUp(self):
        self.client.credentials(HTTP_X_AITIOLIN_SESSION="cd" * 32, HTTP_X_AITIOLIN_SEED="42")
        self.media = tempfile.mkdtemp(prefix="causal_query_media_")
        self.override = override_settings(MEDIA_ROOT=self.media, OPENAI_API_KEY="", OPENAI_BASE_URL="https://api.openai.com/v1")
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def post(self, path, payload, expected=200):
        response = self.client.post(f"/api/{path}/", payload, format="json")
        response.render()
        self.assertEqual(response.status_code, expected, response.content[:400])
        return json.loads(response.content)

    def upload(self, data, edges=(), expected=200):
        content = data if isinstance(data, str) else data.to_csv(index=False)
        response = self.client.post(
            "/api/upload_csv/", {"file": SimpleUploadedFile("data.csv", content.encode(), content_type="text/csv")},
            format="multipart",
        )
        self.assertEqual(response.status_code, expected, response.data)
        if expected != 200:
            return response.data
        self.graph_id = response.data["graph_id"]
        self.ids = {item["name"]: item["id"] for item in response.data["variables"]}
        if edges:
            self.save(edges)
        return response.data

    def save(self, edges, expected=200):
        return self.post("save_graph", {
            "graph_id": self.graph_id, "name": "G",
            "edges": [{"source": source, "target": target, "directed": True} for source, target in edges],
        }, expected)

    def edges(self):
        return sorted((e.source.name, e.target.name) for e in CausalGraph.objects.get(pk=self.graph_id).edges.all())

    def query(self, treatment="T", outcome="Y", **more):
        return {"graph_id": self.graph_id, "treatment": self.ids[treatment], "outcome": self.ids[outcome], **more}


CONFOUNDED = [("X", "T"), ("X", "Y"), ("T", "Y")]


def confounded(rows=400, effect=-0.2, seed=1):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=rows)
    t = (rng.random(rows) < 1 / (1 + np.exp(-0.5 * x))).astype(int)
    y = (rng.random(rows) < np.clip(0.75 + effect * t + 0.05 * x, 0.02, 0.98)).astype(int)
    return pd.DataFrame({"T": t, "Y": y, "X": x})


class OutcomeCodingTests(ApiTestCase):
    def effects(self, frame):
        self.upload(frame, CONFOUNDED)
        single = self.post("causal_inference", self.query(method_name="backdoor.linear_regression"))
        dashboard = self.post("robustness_dashboard", self.query(estimators=["backdoor.linear_regression"]))
        return single, dashboard["baseline_estimate"]

    def test_the_sign_does_not_depend_on_which_value_is_more_common(self):
        # Coded 1 and 2 with 2 more common, the estimate was reversed: the more common value
        # became 0. The dashboard showed the opposite sign for the same question.
        frame = confounded()
        plain, _ = self.effects(frame)
        self.assertLess(plain["estimated_effect"], -0.1)
        shifted, dashboard = self.effects(frame.assign(Y=frame["Y"] + 1))
        self.assertGreater(float((frame["Y"] == 1).mean()), 0.5)
        self.assertAlmostEqual(shifted["estimated_effect"], plain["estimated_effect"], places=9)
        self.assertAlmostEqual(shifted["estimated_effect"], dashboard, places=9)

    def test_another_scale_is_kept_and_explained(self):
        frame = confounded()
        plain, _ = self.effects(frame)
        percent, dashboard = self.effects(frame.assign(Y=frame["Y"] * 100))
        self.assertAlmostEqual(percent["estimated_effect"], 100 * plain["estimated_effect"], places=6)
        self.assertAlmostEqual(percent["estimated_effect"], dashboard, places=6)
        note = next(item for item in percent["variable_coding"] if item["variable"] == "Y")
        self.assertIn("Divided by 100 it is the change in the share of 100", note["message"])


class UploadTests(ApiTestCase):
    def test_a_trailing_comma_leaves_every_value_in_its_column(self):
        data = self.upload("T,Y,X\n0,100,7,\n1,101,8,\n")
        self.assertEqual(data["preview"][0], {"T": 0, "Y": 100, "X": 7})

    def test_a_surplus_value_is_explained(self):
        error = self.upload("T,Y\n0,1\n1,1,5\n", expected=400)["error"]
        self.assertIn("Line 3 has 3 values", error)

    def test_spaces_in_the_header_do_not_stop_the_graph_from_being_saved(self):
        self.upload("T, Y, X\n0,1,2\n1,0,3\n1,1,4\n", [("T", "Y"), ("X", "Y")])
        self.assertEqual(self.edges(), [("T", "Y"), ("X", "Y")])


class SavingTests(ApiTestCase):
    def test_a_rejected_save_changes_nothing(self):
        # The edges were deleted before the unknown name was noticed, and stayed deleted.
        self.upload(confounded(30), CONFOUNDED)
        self.save([("X", "T"), ("X", "nowhere")], expected=400)
        self.assertEqual(self.edges(), sorted(CONFOUNDED))


class CleaningTests(ApiTestCase):
    STEP = {"step_id": "log:Income", "step_type": "log_transform", "column": "Income", "params": {}}

    def test_a_missing_value_in_the_preview_is_no_error(self):
        # The answer could not be written as JSON after the file had been replaced. Trying
        # again took the logarithm of the logarithm.
        frame = pd.DataFrame({"Income": [1000.0, 2000.0, 3000.0], "Age": [None, 30.0, 40.0]})
        self.upload(frame)
        result = self.post("agent/apply_cleaning", {"graph_id": self.graph_id, "steps": [self.STEP]})
        self.assertIsNone(result["preview"][0]["Age"])
        graph = CausalGraph.objects.get(pk=self.graph_id)
        self.assertEqual(len(graph.cleaning_plan), 1)
        stored = pd.read_csv(graph.cleaned_file.path)["Income"]
        self.assertAlmostEqual(stored.iloc[0], float(np.log(1000.0)), places=6)

    def test_a_failure_leaves_the_data_as_they_were(self):
        self.upload(pd.DataFrame({"Income": [1.0, 2.0, 3.0], "Age": [1, 2, 3]}))
        self.post("agent/apply_cleaning", {"graph_id": self.graph_id, "steps": [self.STEP]})
        before = CausalGraph.objects.get(pk=self.graph_id)
        with patch("causal_app.views.AgentApplyCleaningResponseSerializer", side_effect=ValueError("x")):
            self.post("agent/apply_cleaning", {"graph_id": self.graph_id, "steps": [self.STEP]}, expected=400)
        after = CausalGraph.objects.get(pk=self.graph_id)
        self.assertEqual((after.cleaned_file.name, after.cleaning_plan), (before.cleaned_file.name, before.cleaning_plan))
        self.assertTrue(after.cleaned_file.storage.exists(after.cleaned_file.name))

    def test_infinite_values_do_not_break_the_profile(self):
        self.upload("a,b\n1,2\ninf,3\n4,5\n")
        profile = self.post("agent/profile", {"graph_id": self.graph_id})
        self.assertIn("infinite_values", [issue["issue_type"] for issue in profile["issues"]])


class QueryValidationTests(ApiTestCase):
    PATHS = ("causal_inference", "robustness_dashboard", "agent/compare_models")

    def test_a_variable_has_no_effect_on_itself(self):
        self.upload(confounded(60), CONFOUNDED)
        for path in self.PATHS + ("agent/estimate_plan",):
            with self.subTest(path=path):
                self.assertIn("two different variables", self.post(path, self.query("T", "T"), 400)["error"])
        self.post("assess_query", self.query("T", "T", estimand="ATE"), 400)
        self.post("what_if_analysis", self.query("T", "T", treatment_value=1), 400)

    def test_a_cyclic_graph_gives_no_estimate(self):
        self.upload(confounded(60), CONFOUNDED + [("Y", "X")])
        for path in self.PATHS:
            with self.subTest(path=path):
                self.assertIn("cycles", self.post(path, self.query(), 400)["error"])
        self.assertIn("cycles", self.post("what_if_analysis", self.query(treatment_value=1), 400)["error"])
        plan = self.post("agent/estimate_plan", self.query())
        self.assertFalse(plan["identification"]["identifiable"])
        self.assertEqual(self.post("assess_query", self.query(estimand="ATE"))["badge"], "reject")


class OverlapTests(ApiTestCase):
    def assess(self, frame):
        self.upload(frame, CONFOUNDED)
        return self.post("assess_query", self.query(estimand="ATE"))

    def test_good_overlap_is_checked_and_trusted(self):
        answer = self.assess(confounded())
        self.assertEqual((answer["badge"], answer["overlap_ok"], answer["overlap_status"]), ("trust", True, "ok"))
        self.assertIn("propensities", answer["overlap_note"])

    def test_poor_overlap_is_not_trusted(self):
        # Treated almost only above, untreated almost only below: this was "trust", overlap ok.
        rng = np.random.default_rng(3)
        x = rng.normal(size=400)
        t = (rng.random(400) < 1 / (1 + np.exp(-6 * x))).astype(int)
        answer = self.assess(pd.DataFrame({"T": t, "Y": t + x + rng.normal(size=400), "X": x}))
        self.assertEqual((answer["badge"], answer["overlap_ok"], answer["overlap_status"]), ("caution", False, "warning"))
        self.assertTrue(answer["overlap_warnings"])

    def test_no_overlap_at_all_is_rejected(self):
        x = np.arange(200) / 100 - 1
        answer = self.assess(pd.DataFrame({"T": (x > 0).astype(int), "Y": x, "X": x}))
        self.assertEqual((answer["badge"], answer["overlap_status"]), ("reject", "none"))

    def test_three_rows_prove_nothing(self):
        answer = self.assess(pd.DataFrame({"T": [0, 1, 1], "Y": [0, 1, 0], "X": [1, 2, 3]}))
        self.assertEqual((answer["badge"], answer["overlap_ok"], answer["overlap_status"]), ("caution", None, "not_assessed"))

    def test_a_numeric_treatment_needs_variation_of_its_own(self):
        rng = np.random.default_rng(4)
        x = rng.normal(size=300)
        free = pd.DataFrame({"T": x + rng.normal(size=300), "X": x})
        bound = pd.DataFrame({"T": x + 0.05 * rng.normal(size=300), "X": x})
        self.assertEqual(assess_overlap(free, "T", ["X"])["status"], "ok")
        self.assertEqual(assess_overlap(bound, "T", ["X"])["status"], "warning")

    def test_no_path_from_treatment_to_outcome_is_no_effect_by_assumption(self):
        self.upload(confounded(), [("X", "T"), ("X", "Y")])
        answer = self.post("assess_query", self.query(estimand="ATE"))
        self.assertNotEqual(answer["badge"], "trust")


class RobustnessTests(SimpleTestCase):
    @staticmethod
    def refutations(**effects):
        return {name: {"status": "ok", "estimated_effect": effect} for name, effect in effects.items()}

    def test_a_refuter_that_ran_has_not_passed(self):
        found = self.refutations(placebo_treatment=0.4, dummy_outcome=0.001, random_common_cause=0.5, data_subsample=-0.3)
        judge_refutations(found, 0.5, 0.05, 0.05)
        self.assertEqual({name: item["passed"] for name, item in found.items()},
                         {"placebo_treatment": False, "dummy_outcome": True, "random_common_cause": True, "data_subsample": False})
        diagnostics, _, score = summarize_robustness([], found, {}, 0.5, standard_error=0.05)
        passed = next(item for item in diagnostics if item["label"] == "Refuters passed")
        self.assertEqual((passed["value"], passed["status"]), ("2 of 4", "watch"))
        self.assertIn("placebo treatment", passed["details"])
        self.assertEqual(score, 0.5)

    def test_an_error_is_not_judged(self):
        found = {"placebo_treatment": {"status": "error", "summary": "x", "estimated_effect": None}}
        judge_refutations(found, 0.5, 0.05, 0.05)
        self.assertIsNone(found["placebo_treatment"]["passed"])

    def test_near_zero_the_estimators_do_not_disagree_by_a_share_of_nothing(self):
        estimates = [{"method_name": str(value), "estimated_effect": value, "error": "", "status": "ok"} for value in (0.001, -0.002)]
        diagnostics, _, _ = summarize_robustness(estimates, {}, {}, 0.001, standard_error=0.05)
        by_label = {item["label"]: item for item in diagnostics}
        self.assertEqual(by_label["Estimator spread"]["status"], "good")
        self.assertIn("less than one standard error", by_label["Estimator spread"]["details"])
        # Agreement about nothing is not evidence of an effect.
        self.assertEqual(by_label["Estimate against its standard error"]["status"], "watch")

    def test_an_almost_exact_fit_has_a_high_robustness_value(self):
        rng = np.random.default_rng(5)
        t = rng.normal(size=200)
        frame = pd.DataFrame({"T": t, "Y": 2 * t + 1e-9 * rng.normal(size=200)})
        # 0.0 before: the formula subtracted two numbers equal in all their digits.
        self.assertGreater(compute_confounder_sensitivity_sweep(frame, "T", "Y", [], 2.0)["robustness_value"], 0.99)


class CompetingGraphTests(SimpleTestCase):
    def test_noise_around_zero_does_not_make_the_graphs_disagree(self):
        rng = np.random.default_rng(8)
        frame = pd.DataFrame(rng.normal(size=(400, 3)), columns=["T", "X", "Y"])
        frame["Y"] += 0.3 * frame["X"]
        result = compare_model_variants(frame, CONFOUNDED, "T", "Y", "backdoor.linear_regression")["stability"]
        self.assertLess(result["spread"], result["standard_error"])
        self.assertEqual(result["verdict"], "stable")


class RootCauseTests(SimpleTestCase):
    def scores(self, frame):
        found = compute_root_cause_attributions(preprocess_data_frame_for_causal(frame), "Y")
        return {item["variable"]: item["score"] for item in found["anomaly_attribution"]}

    def setUp(self):
        rng = np.random.default_rng(9)
        self.strong, self.weak = rng.normal(size=500), rng.normal(size=500)
        self.frame = pd.DataFrame({
            "strong_m": self.strong, "weak_mm": 1000 * self.weak, "Y": 2 * self.strong + 0.3 * self.weak,
        })

    def test_the_unit_of_a_variable_does_not_decide_the_ranking(self):
        scores = self.scores(self.frame)
        self.assertGreater(scores["strong_m"], 5 * scores["weak_mm"])
        other_unit = self.scores(self.frame.assign(weak_mm=self.weak))
        self.assertAlmostEqual(scores["weak_mm"], other_unit["weak_mm"], places=9)

    def test_category_names_do_not_decide_the_ranking(self):
        groups = np.random.default_rng(10).integers(0, 3, size=500)
        y = np.where(groups == 1, 3.0, 0.0) + self.weak
        scores = [
            self.scores(pd.DataFrame({"group": [names[g] for g in groups], "Y": y}))["group"]
            for names in (["low", "mid", "high"], ["a", "b", "c"])
        ]
        self.assertGreater(scores[0], 0.5)
        self.assertAlmostEqual(*scores, places=9)

