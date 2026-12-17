"""Which rows, which baseline and which model an estimate uses, and when there is none."""

import numpy as np
import pandas as pd
from django.test import SimpleTestCase

from .agent_service import apply_cleaning_plan, profile_data_frame, suggest_cleaning_plan
from .services import (
    compute_confounder_sensitivity_sweep,
    compute_root_cause_attributions,
    prepare_query_data,
    preprocess_data_frame_for_causal,
    run_estimator_comparison,
    select_baseline,
    summarize_robustness,
)
from .test_query_checks import CONFOUNDED, ApiTestCase

LINEAR = "backdoor.linear_regression"
MATCHING = "backdoor.propensity_score_matching"
WEIGHTING = "backdoor.propensity_score_weighting"


def balanced(rows=500, seed=1):
    """As many treated as untreated; the effect is 2."""
    rng = np.random.default_rng(seed)
    x = rng.normal(size=rows)
    order = np.argsort(np.argsort(x + rng.logistic(scale=2, size=rows)))
    t = (order >= rows // 2).astype(float)
    return pd.DataFrame({"T": t, "Y": 2 * t + x + rng.normal(size=rows), "X": x}), rng


class MissingTreatmentOrOutcomeTests(ApiTestCase):
    def test_the_reviewed_example_keeps_two_treatment_values(self):
        frame = pd.DataFrame({"T": [0, 0, 1, 1, None], "Y": [1, 2, 3, 4, 5]})
        usable, encoded, sample = prepare_query_data(frame, ("T", "Y"))
        self.assertEqual(sorted(encoded["T"].unique()), [0.0, 1.0])
        self.assertEqual((len(usable), sample["rows"], sample["used"], sample["excluded"]), (4, 5, 4, 1))
        self.assertEqual(sample["missing"], {"T": 1})
        self.assertIn("1 of 5 rows (20.0%) were left out", sample["notes"][0])

    def test_one_missing_treatment_does_not_rule_out_matching_and_weighting(self):
        frame, _ = balanced()
        frame.loc[len(frame)] = [np.nan, 0.0, 0.0]
        self.upload(frame, CONFOUNDED)
        answer = self.post("robustness_dashboard", self.query())
        self.assertEqual([item["status"] for item in answer["estimator_comparison"]], ["ok"] * 3)
        self.assertEqual(answer["sample"]["excluded"], 1)

    def test_missing_values_no_longer_pull_the_effect_towards_zero(self):
        # 30% of the treatments missing gave 1.5 instead of 2, with the badge "trust" and no note.
        complete, rng = balanced()
        gaps = rng.random(len(complete)) < 0.3
        for label, column, values in (
            ("treatment", "T", complete["T"]),
            ("outcome", "Y", complete["Y"]),
            ("treatment as text", "T", complete["T"].map({1.0: "Yes", 0.0: "No"})),
        ):
            with self.subTest(label):
                frame = complete.assign(**{column: values.where(~gaps, None)})
                self.upload(complete[~gaps], CONFOUNDED)
                expected = self.post("causal_inference", self.query(method_name=LINEAR))["estimated_effect"]
                self.upload(frame, CONFOUNDED)
                answer = self.post("causal_inference", self.query(method_name=LINEAR))
                self.assertAlmostEqual(answer["estimated_effect"], expected, places=9)
                self.assertEqual(answer["sample"]["missing"], {column: int(gaps.sum())})
                what_if = self.post("what_if_analysis", self.query(treatment_value=1))
                self.assertAlmostEqual(what_if["estimated_ate"], expected, places=9)
                compared = self.post("agent/compare_models", self.query(method_name=LINEAR))
                self.assertAlmostEqual(compared["models"][0]["estimated_effect"], expected, places=9)
                assessed = self.post("assess_query", self.query(estimand="ATE"))
                self.assertEqual((assessed["badge"], assessed["sample_size"]), ("caution", int((~gaps).sum())))
                self.assertIn("were left out", " ".join(assessed["reasons"]))

    def test_complete_data_are_not_commented_on(self):
        self.upload(balanced()[0], CONFOUNDED)
        answer = self.post("causal_inference", self.query())
        self.assertEqual((answer["sample"]["excluded"], answer["sample"]["notes"]), (0, []))
        assessed = self.post("assess_query", self.query(estimand="ATE"))
        self.assertEqual(assessed["badge"], "trust")
        self.assertEqual(assessed["admissibility_checklist"][-1]["status"], "pass")

    def test_no_row_with_both_is_explained(self):
        self.upload(pd.DataFrame({"T": [1, 0, None, None], "Y": [None, None, 1, 2], "X": [1, 2, 3, 4]}), CONFOUNDED)
        for path, more in (("causal_inference", {}), ("robustness_dashboard", {}), ("assess_query", {"estimand": "ATE"}),
                           ("what_if_analysis", {"treatment_value": 1}), ("agent/compare_models", {}), ("agent/estimate_plan", {})):
            with self.subTest(path):
                self.assertIn("No row has a usable value of T and Y", self.post(path, self.query(**more), 400)["error"])

    def test_a_filled_confounder_is_reported(self):
        frame, _ = balanced()
        frame.loc[:99, "X"] = np.nan
        self.upload(frame, CONFOUNDED)
        note = next(n for n in self.post("causal_inference", self.query())["variable_coding"] if n["variable"] == "X")
        self.assertEqual(note["severity"], "warning")
        self.assertIn("100 missing values of X (20.0%) were filled in", note["message"])

    def test_filling_a_column_with_two_values_never_invents_a_third(self):
        frame = pd.DataFrame({"a": [0.0, 1.0, 0.0, 1.0, None], "b": [1.0, 2.0, 1.0, 2.0, None], "c": [1.0, 2.0, 3.0, 9.0, None]})
        self.assertEqual(preprocess_data_frame_for_causal(frame).iloc[4][["a", "b", "c"]].tolist(), [0.0, 1.0, 2.5])
        steps = [step for step in suggest_cleaning_plan(profile_data_frame(frame)) if step["step_type"] == "impute_missing"]
        self.assertEqual({step["column"]: step["params"]["strategy"] for step in steps}, {"a": "mode", "b": "mode", "c": "median"})
        self.assertTrue(all("treatment or outcome" in step["rationale"] for step in steps))
        self.assertEqual(apply_cleaning_plan(frame, steps)[0].iloc[4].tolist(), [0.0, 1.0, 2.5])

    def test_a_treatment_filled_by_cleaning_is_pointed_out(self):
        frame, _ = balanced()
        frame.loc[:49, "T"] = np.nan
        self.upload(frame, CONFOUNDED)
        step = {"step_id": "i", "step_type": "impute_missing", "column": "T", "params": {"strategy": "mode"}}
        self.post("agent/apply_cleaning", {"graph_id": self.graph_id, "steps": [step]})
        notes = self.post("causal_inference", self.query())["sample"]["notes"]
        self.assertEqual(len(notes), 1)
        self.assertIn("50 missing values of T were filled in by a cleaning step", notes[0])


class BaselineTests(ApiTestCase):
    OK = {"method_name": LINEAR, "status": "ok", "estimated_effect": 1.5, "error": ""}
    SKIPPED = {"method_name": MATCHING, "status": "not_applicable", "estimated_effect": None, "error": ""}

    def test_only_a_method_that_returned_a_number_is_a_baseline(self):
        failed = {"method_name": WEIGHTING, "status": "error", "estimated_effect": None, "error": "x"}
        endless = {"method_name": WEIGHTING, "status": "ok", "estimated_effect": float("nan"), "error": ""}
        for others in ([self.SKIPPED], [failed], [endless], [self.SKIPPED, failed, endless]):
            self.assertIs(select_baseline([*others, self.OK]), self.OK)
            self.assertIs(select_baseline([self.OK, *others]), self.OK)
            self.assertIsNone(select_baseline(others))

    def test_a_result_that_is_no_number_is_an_error(self):
        class Model:
            def estimate_effect(self, _estimand, method_name):
                return type("Estimate", (), {"value": float("inf") if method_name == LINEAR else None})()

        for item in run_estimator_comparison(Model(), None, [LINEAR, MATCHING]):
            self.assertEqual((item["status"], item["estimated_effect"]), ("error", None))
            self.assertIn("finite number", item["error"])

    def test_the_order_of_the_estimators_does_not_lose_the_baseline(self):
        rng = np.random.default_rng(3)
        x, t = rng.normal(size=400), rng.integers(0, 3, size=400)
        self.upload(pd.DataFrame({"T": t, "Y": 1.5 * t + x + rng.normal(size=400), "X": x}), CONFOUNDED)
        first = self.post("robustness_dashboard", self.query(estimators=[LINEAR, MATCHING]))
        # Matching does not fit three values. Named first it was the baseline, and the score was 0.
        second = self.post("robustness_dashboard", self.query(estimators=[MATCHING, LINEAR]))
        self.assertEqual((second["baseline_method"], second["baseline_estimate"]), (LINEAR, first["baseline_estimate"]))
        self.assertEqual(second["robustness_score"], first["robustness_score"])

    def test_without_a_baseline_there_is_no_score(self):
        rng = np.random.default_rng(3)
        self.upload(pd.DataFrame({"T": rng.integers(0, 3, 90), "Y": rng.normal(size=90), "X": rng.normal(size=90)}), CONFOUNDED)
        answer = self.post("robustness_dashboard", self.query(estimators=[MATCHING, WEIGHTING]))
        self.assertEqual((answer["baseline_method"], answer["baseline_estimate"], answer["robustness_score"]), ("", None, None))
        self.assertEqual(answer["sensitivity_points"], [])


class OneSensitivityModelTests(ApiTestCase):
    """The curve must start at the baseline and reach zero where the robustness value says it does."""

    def setUp(self):
        super().setUp()
        rng = np.random.default_rng(4)
        x, z = rng.normal(size=500), rng.normal(size=500)
        t = (rng.random(500) < 1 / (1 + np.exp(-0.8 * x))).astype(int)
        z = z + 0.9 * t
        self.frame = pd.DataFrame({"T": t, "X": x, "Z": z, "Y": 0.5 * t + x + z + rng.normal(size=500)})

    def consistent(self, answer):
        sweep = answer["sensitivity"]["confounder_sweep"]
        model = sweep["model"]
        self.assertAlmostEqual(model["estimate"], answer["baseline_estimate"], places=8)
        self.assertAlmostEqual(sweep["t_value"], model["estimate"] / model["standard_error"], places=6)
        value = sweep["robustness_value"]
        bias = model["standard_error"] * value * np.sqrt(model["degrees_of_freedom"] / (1 - value))
        self.assertAlmostEqual(bias, abs(answer["baseline_estimate"]), places=6)
        for point in answer["sensitivity_points"]:
            same_sign = point["adjusted_effect"] * answer["baseline_estimate"] > 0
            self.assertEqual(same_sign, point["confounder_strength"] < value)
        return model

    def test_further_causes_of_the_outcome_are_part_of_the_model(self):
        # With the default settings: the curve started at 0.95 and the robustness value (0.40)
        # belonged to another regression that gave 1.49.
        self.upload(self.frame, [*CONFOUNDED, ("Z", "Y")])
        answer = self.post("robustness_dashboard", self.query())
        model = self.consistent(answer)
        self.assertEqual((model["adjusted_for"], model["effect_varies_with"]), (["X"], ["Z"]))
        self.assertEqual(answer["sensitivity"]["partial_r2"]["status"], "unavailable")
        self.assertIn("further causes of the outcome (Z)", answer["sensitivity"]["partial_r2"]["summary"])

    def test_the_plain_graph_agrees_with_dowhy(self):
        self.upload(self.frame, CONFOUNDED)
        answer = self.post("robustness_dashboard", self.query())
        self.consistent(answer)
        stated = answer["sensitivity"]["partial_r2"]["summary"].split("Robustness Value : ")[1].split()[0]
        self.assertAlmostEqual(answer["sensitivity"]["confounder_sweep"]["robustness_value"], float(stated), places=6)

    def test_matching_and_weighting_have_no_curve(self):
        self.upload(self.frame, CONFOUNDED)
        for method in (MATCHING, WEIGHTING):
            with self.subTest(method):
                answer = self.post("robustness_dashboard", self.query(estimators=[method, LINEAR]))
                sweep = answer["sensitivity"]["confounder_sweep"]
                self.assertEqual((answer["baseline_method"], answer["sensitivity_points"]), (method, []))
                self.assertEqual((sweep["status"], sweep["robustness_value"], sweep["model"]), ("unavailable", None, None))
                self.assertIn(method, sweep["summary"])
                labels = {item["label"]: item["value"] for item in answer["diagnostics"]}
                self.assertNotIn("Sign kept under a hidden confounder", labels)
                self.assertEqual(labels["Estimate against its standard error"], "not assessed")
                # The refuters are still judged, and the score has only the two parts that fit.
                passed = [item["passed"] for item in answer["refutations"].values()]
                self.assertNotIn(None, passed)
                agreement = 2 * answer["robustness_score"] - sum(passed) / 4
                relative = next(i["relative"] for i in answer["diagnostics"] if i["label"] == "Estimator spread")
                self.assertTrue(abs(agreement - 1) < 1e-3 or abs(agreement - (1 - relative)) < 1e-3, agreement)

    def test_a_baseline_the_regression_does_not_reproduce_has_no_curve(self):
        result = compute_confounder_sensitivity_sweep(self.frame, "T", "Y", ["X"], 9.0)
        self.assertEqual((result["points"], result["robustness_value"]), ([], None))
        self.assertIn("would not describe the other", result["note"])
        self.assertIsNotNone(result["standard_error"])

    def test_no_curve_no_share_in_the_score(self):
        estimates = [{"method_name": m, "estimated_effect": 1.0, "error": "", "status": "ok"} for m in (MATCHING, LINEAR)]
        self.assertEqual(summarize_robustness(estimates, {}, {}, 1.0, standard_error=0.1, baseline_method=MATCHING)[2], 1.0)


class UnusualOutcomeTests(SimpleTestCase):
    def found(self, frame, **more):
        return compute_root_cause_attributions(preprocess_data_frame_for_causal(frame), "Y", **more)

    def score(self, frame, name="same"):
        return {item["variable"]: item["score"] for item in self.found(frame)["anomaly_attribution"]}[name]

    def test_a_rare_event_is_compared_with_the_rest(self):
        # 5 of 100: the 90th percentile is 0, every row was "unusual" and every score 0.
        y = np.array([1] * 5 + [0] * 95)
        answer = self.found(pd.DataFrame({"Y": y, "same": y}))
        self.assertEqual(answer["status"], "ok")
        self.assertAlmostEqual(answer["anomaly_attribution"][0]["score"], 1 / y.std(), places=6)
        self.assertEqual(answer["comparison"], "the 5 rows with Y = 1 and the 95 rows with Y = 0")
        self.assertIn("only 5 rows", answer["note"])

    def test_every_event_rate_gives_a_score(self):
        for events in (20, 50, 90, 100, 110, 500, 950):
            for low, high in ((0, 1), (1, 2)):
                with self.subTest(events=events, low=low):
                    y = np.array([high] * events + [low] * (1000 - events))
                    self.assertGreater(self.score(pd.DataFrame({"Y": y, "same": y})), 1.0)

    def test_labels_are_shown_instead_of_codes(self):
        frame = pd.DataFrame({"Y": ["Yes"] * 12 + ["No"] * 88, "a": np.arange(100)})
        self.assertIn("12 rows with Y = Yes and the 88 rows with Y = No", self.found(frame, raw_frame=frame)["comparison"])

    def test_mostly_zero_amounts(self):
        rng = np.random.default_rng(2)
        y = np.where(np.arange(1000) < 60, rng.exponential(100, 1000), 0.0)
        answer = self.found(pd.DataFrame({"Y": y, "same": y / 2}))
        self.assertGreater(answer["anomaly_attribution"][0]["score"], 1.0)
        self.assertEqual(answer["comparison"], "the 60 rows with Y above 0 and the 940 others")

    def test_a_continuous_outcome_still_uses_the_highest_tenth(self):
        self.assertEqual(self.found(pd.DataFrame({"Y": np.arange(200.0), "a": np.arange(200)}))["comparison"],
                         "the 20 rows with Y of 179.1 or more and the 180 others")

    def test_no_comparison_is_explained_instead_of_scored_zero(self):
        for values, reason in (([3.0] * 30, "same value in every row"), (["a", "b", "c"] * 10, "3 categories without a numeric order"),
                               ([None] * 30, "")):
            with self.subTest(values[:3]):
                answer = self.found(pd.DataFrame({"Y": values, "a": np.arange(30)}))
                if reason:
                    self.assertEqual((answer["status"], answer["anomaly_attribution"], answer["distribution_change_attribution"]),
                                     ("unavailable", [], []))
                    self.assertIn(reason, answer["note"])


class RejectedQueryTests(ApiTestCase):
    ESTIMATES = (("causal_inference", {}), ("robustness_dashboard", {}), ("what_if_analysis", {"treatment_value": 1}),
                 ("agent/compare_models", {}))

    def rejected(self, frame, edges, reason):
        self.upload(frame, edges)
        assessed = self.post("assess_query", self.query(estimand="ATE"))
        self.assertEqual(assessed["badge"], "reject")
        self.assertIn(reason, " ".join(assessed["reasons"]))
        for path, more in self.ESTIMATES:
            with self.subTest(path):
                answer = self.post(path, self.query(**more), 400)
                self.assertEqual((answer["code"], answer["reasons"]), ("query_rejected", assessed["reasons"]))
                self.assertIn("No estimate was calculated", answer["error"])
                answer = self.post(path, self.query(exploratory=True, **more))
                self.assertEqual((answer["exploratory"], answer["exploratory_reasons"]), (True, assessed["reasons"]))
        plan = self.post("agent/estimate_plan", self.query())["identification"]
        self.assertEqual(plan["rejected"], assessed["reasons"])

    def test_no_path_from_treatment_to_outcome(self):
        self.rejected(balanced()[0], [("X", "T"), ("X", "Y")], "no directed path from T to Y")

    def test_the_outcome_causes_the_treatment(self):
        self.rejected(balanced()[0], [("X", "T"), ("X", "Y"), ("Y", "T")], "no directed path from T to Y")

    def test_no_overlap(self):
        # The dashboard gave this a robustness score of 0.87.
        frame, rng = balanced()
        frame["T"] = (frame["X"] > 0).astype(int)
        frame["Y"] = 2 * frame["T"] + frame["X"] + rng.normal(size=len(frame))
        self.rejected(frame, CONFOUNDED, "Overlap check failed")

    def test_left_out_rows_are_not_a_reason_to_reject(self):
        frame, _ = balanced()
        frame.loc[:99, "T"] = np.nan
        self.rejected(frame, [("X", "T"), ("X", "Y")], "no directed path from T to Y")
        assessed = self.post("assess_query", self.query(estimand="ATE"))
        self.assertIn("100 of 500 rows", assessed["admissibility_checklist"][-1]["details"])

    def test_an_accepted_query_is_not_marked(self):
        self.upload(balanced()[0], CONFOUNDED)
        for path, more in self.ESTIMATES:
            with self.subTest(path):
                for exploratory in (False, True):
                    answer = self.post(path, self.query(exploratory=exploratory, **more))
                    self.assertEqual((answer["exploratory"], answer["exploratory_reasons"]), (False, []))

    def test_a_cycle_cannot_be_overridden(self):
        self.upload(balanced()[0], [*CONFOUNDED, ("Y", "X")])
        for path, more in self.ESTIMATES:
            with self.subTest(path):
                self.assertIn("cycles", self.post(path, self.query(exploratory=True, **more), 400)["error"])
