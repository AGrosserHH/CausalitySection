"""Runs the real DoWhy path through estimate_effect.

Every API test patches estimate_effect, so without this module nothing executes its body.
No database is needed.
"""
import json
from pathlib import Path

from unittest.mock import patch

import networkx as nx
import numpy as np
import pandas as pd
from django.test import SimpleTestCase
from scipy.stats import chi2_contingency

from .agent_service import compare_model_variants
from .services import (
    analyze_time_series_graph,
    arrow_clearance,
    association_matrix,
    build_admissibility_summary,
    build_dot_graph,
    canvas_positions,
    estimate_effect,
    pair_association,
    preprocess_data_frame_for_causal,
    run_estimator_comparison,
    summarize_robustness,
    variable_coding_notes,
    verify_proposed_edges,
)


class LegacyEstimateEffectTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        rng = np.random.default_rng(7)
        n = 2000
        confounder = rng.normal(size=n)
        treatment = (confounder + rng.normal(size=n) > 0).astype(int)
        outcome = 2.0 * treatment + 1.5 * confounder + rng.normal(scale=0.5, size=n)
        cls.frame = pd.DataFrame({"T": treatment, "Y": outcome, "C": confounder})
        cls.dot_graph = build_dot_graph([("C", "T"), ("C", "Y"), ("T", "Y")])[0]

    def test_linear_regression_recovers_the_known_effect(self):
        result = estimate_effect(self.frame, "T", "Y", self.dot_graph, "backdoor.linear_regression")
        self.assertEqual(result["method_name"], "backdoor.linear_regression")
        self.assertIsInstance(result["estimated_effect"], float)
        # The generating coefficient is 2.0; the naive difference in means is about 3.7.
        self.assertAlmostEqual(result["estimated_effect"], 2.0, delta=0.1)

    def test_failure_is_explicit_and_names_the_cause(self):
        levels = np.where(self.frame["C"] > 0.5, "high", np.where(self.frame["C"] < -0.5, "low", "mid"))
        frame = self.frame.assign(T=levels)
        with self.assertRaises(ValueError) as caught:
            estimate_effect(frame, "T", "Y", self.dot_graph, "backdoor.propensity_score_matching")
        message = str(caught.exception)
        self.assertIn("backdoor.propensity_score_matching", message)
        self.assertIn("No other method or unadjusted mean difference was substituted", message)
        # The underlying reason has to reach the person running the analysis, not only the log.
        cause = caught.exception.__cause__
        self.assertIsNotNone(cause)
        first_line = (str(cause).strip().splitlines() or [type(cause).__name__])[0]
        self.assertIn(first_line[:60].rstrip("."), message)


WORLD_BANK_PANEL = (
    Path(__file__).resolve().parents[2] / "examples" / "worldbank" / "worldbank_health_mortality_panel.csv"
)


class TimeSeriesWindowTests(SimpleTestCase):
    """Windows must be periods of time shared by all entities, not slices of rows."""

    @staticmethod
    def panel(entities, days):
        rng = np.random.default_rng(11)
        rows = []
        for entity in entities:
            a_values = rng.normal(size=days)
            for day in range(days):
                rows.append({
                    "timestamp": f"2024-01-{day + 1:02d}",
                    "entity": entity,
                    "A": a_values[day],
                    # B follows A with a one-step delay inside each entity.
                    "B": a_values[day - 1] if day else 0.0,
                })
        return pd.DataFrame(rows)

    def test_windows_split_time_not_entities(self):
        result = analyze_time_series_graph(
            self.panel(["u1", "u2", "u3"], 12), [("A", "B")],
            time_column="timestamp", entity_column="entity", window_count=3, max_lag=2,
        )
        windows = result["dynamic_graphs"]
        self.assertEqual([(w["start"][:10], w["end"][:10]) for w in windows], [
            ("2024-01-01", "2024-01-04"), ("2024-01-05", "2024-01-08"), ("2024-01-09", "2024-01-12"),
        ])
        self.assertEqual(result["window_count"], 3)

    def test_lag_uses_history_from_before_the_window(self):
        result = analyze_time_series_graph(
            self.panel(["u1", "u2"], 9), [("A", "B")],
            time_column="timestamp", entity_column="entity", window_count=3, max_lag=2,
        )
        first, *later = [window["edges"][0] for window in result["dynamic_graphs"]]
        # Three timestamps per window. The first window has no earlier source
        # value for its first target, leaving two pairs: too few to correlate.
        self.assertIsNone(first["best_lag"])
        self.assertIsNone(first["strength"])
        self.assertEqual(first["status"], "insufficient_evidence")
        # Later windows pair their first target with the previous window's
        # source value, keeping all three pairs and the exact one-step relation.
        for edge in later:
            self.assertEqual(edge["best_lag"], 1)
            self.assertAlmostEqual(edge["strength"], 1.0, places=4)

    def test_a_window_without_enough_observations_is_not_an_association_of_zero(self):
        # Same data: a perfect one-step relation in the two windows that can be measured.
        # Counting the unmeasurable first window as 0.0 gave strength 0.67, stability 0.29
        # and the verdict "weak".
        result = analyze_time_series_graph(
            self.panel(["u1", "u2"], 9), [("A", "B")],
            time_column="timestamp", entity_column="entity", window_count=3, max_lag=2,
        )
        edge = result["edge_stability"][0]
        self.assertEqual(edge["window_strengths"], [None, 1.0, 1.0])
        self.assertEqual(edge["valid_windows"], 2)
        self.assertAlmostEqual(edge["mean_strength"], 1.0, places=4)
        self.assertAlmostEqual(edge["stability"], 1.0, places=4)
        self.assertEqual(edge["status"], "supported")
        evidence = next(d for d in result["diagnostics"] if d["label"] == "Edges with enough evidence")
        self.assertEqual((evidence["value"], evidence["status"]), ("1 of 1", "good"))
        self.assertIn("2 of 3 windows", result["temporal_hints"][("A", "B")]["details"])

    def test_nothing_measurable_gives_no_stability_and_no_verdict(self):
        # Two timestamps per window: never three lagged pairs. This used to report a
        # stability of 1.0 next to the status "rejected".
        result = analyze_time_series_graph(
            self.panel(["u1", "u2"], 6), [("A", "B")],
            time_column="timestamp", entity_column="entity", window_count=3, max_lag=1,
        )
        edge = result["edge_stability"][0]
        self.assertEqual(edge["window_strengths"], [None, None, None])
        self.assertIsNone(edge["mean_strength"])
        self.assertIsNone(edge["stability"])
        self.assertEqual(edge["status"], "insufficient_evidence")
        self.assertEqual(result["temporal_hints"], {})
        evidence = next(d for d in result["diagnostics"] if d["label"] == "Edges with enough evidence")
        self.assertEqual((evidence["value"], evidence["status"]), ("0 of 1", "watch"))

    def test_one_measurable_window_cannot_show_stability(self):
        # One entity, six timestamps, two windows of three. The first window keeps two lagged
        # pairs, the second three: one measurable window, and nothing to compare it with.
        result = analyze_time_series_graph(
            self.panel(["u1"], 6), [("A", "B")],
            time_column="timestamp", entity_column="entity", window_count=2, max_lag=1,
        )
        edge = result["edge_stability"][0]
        self.assertEqual(edge["window_strengths"], [None, 1.0])
        self.assertEqual(edge["valid_windows"], 1)
        self.assertAlmostEqual(edge["mean_strength"], 1.0, places=4)
        self.assertIsNone(edge["stability"])
        self.assertEqual(edge["status"], "insufficient_evidence")
        self.assertEqual(result["temporal_hints"], {})

    def test_a_measured_association_of_zero_is_kept_as_zero(self):
        # Source and target unrelated by construction in every window: measured, and weak
        # or rejected, but not "insufficient".
        frame = self.panel(["u1", "u2", "u3", "u4"], 24)
        rng = np.random.default_rng(3)
        frame["B"] = rng.normal(size=len(frame))
        result = analyze_time_series_graph(
            frame, [("A", "B")], time_column="timestamp", entity_column="entity", window_count=3, max_lag=1,
        )
        edge = result["edge_stability"][0]
        self.assertEqual(edge["valid_windows"], 3)
        self.assertNotEqual(edge["status"], "insufficient_evidence")
        self.assertTrue(all(value is not None for value in edge["window_strengths"]))

    def test_unparsable_timestamps_are_left_out(self):
        frame = self.panel(["u1", "u2"], 12)
        frame.loc[5, "timestamp"] = "not a date"
        result = analyze_time_series_graph(
            frame, [("A", "B")],
            time_column="timestamp", entity_column="entity", window_count=3, max_lag=1,
        )
        rows = next(d for d in result["diagnostics"] if d["label"] == "Rows analysed")
        self.assertEqual(rows["value"], 23)
        self.assertEqual(result["window_count"], 3)

    def test_fewer_timestamps_than_windows_is_reported(self):
        result = analyze_time_series_graph(
            self.panel(["u1", "u2", "u3", "u4"], 3), [("A", "B")],
            time_column="timestamp", entity_column="entity", window_count=4, max_lag=1,
        )
        self.assertEqual(result["window_count"], 3)
        self.assertEqual(result["requested_window_count"], 4)
        windows = next(d for d in result["diagnostics"] if d["label"] == "Windows")
        self.assertEqual(windows["status"], "watch")


class PreprocessingMissingValueTests(SimpleTestCase):
    """A missing value must neither stop the conversion nor become a category of its own."""

    FRAME = pd.DataFrame({
        "region": ["a", "b", None, "a", "b", "b"],
        "flag": ["yes", "no", None, "yes", "yes", " "],
        "amount": [1.0, None, 3.0, 4.0, 100.0, 2.0],
    })

    def test_a_text_column_with_a_missing_value_is_converted(self):
        # This raised "float() argument must be a string or a real number, not 'NAType'".
        encoded = preprocess_data_frame_for_causal(self.FRAME)
        self.assertEqual(encoded.attrs["column_kinds"], {"region": "category", "flag": "boolean", "amount": "numeric"})
        # The missing region becomes the most frequent one ("b"), the missing yes/no the most frequent answer.
        self.assertEqual(encoded["region"].tolist(), [0.0, 1.0, 1.0, 0.0, 1.0, 1.0])
        self.assertEqual(encoded["flag"].tolist(), [1.0, 0.0, 1.0, 1.0, 1.0, 1.0])

    def test_a_missing_category_is_never_a_code_between_two_categories(self):
        # The median of the codes 0 and 1 is 0.5, which is no category at all.
        encoded = preprocess_data_frame_for_causal(pd.DataFrame({"group": ["a", "b", None, None]}))
        self.assertTrue(set(encoded["group"]) <= {0.0, 1.0}, encoded["group"].tolist())

    def test_a_missing_number_is_still_filled_with_the_median(self):
        self.assertEqual(preprocess_data_frame_for_causal(self.FRAME)["amount"].tolist(), [1.0, 3.0, 3.0, 4.0, 100.0, 2.0])

    def test_without_imputation_missing_stays_missing(self):
        encoded = preprocess_data_frame_for_causal(self.FRAME, impute=False)
        self.assertEqual(encoded.isna().sum().to_dict(), {"region": 1, "flag": 2, "amount": 1})
        self.assertEqual(encoded["region"].dropna().tolist(), [0.0, 1.0, 0.0, 1.0, 1.0])
        self.assertEqual(encoded.attrs["column_kinds"]["region"], "category")

    def test_the_world_bank_panel_no_longer_stops_the_conversion(self):
        panel = pd.read_csv(WORLD_BANK_PANEL)
        self.assertGreater(int(panel["region"].isna().sum()), 0)
        encoded = preprocess_data_frame_for_causal(panel)
        self.assertEqual(int(encoded.isna().sum().sum()), 0)


class TimeSeriesTimeColumnTests(SimpleTestCase):
    """A time column of numbers is not a count of nanoseconds since 1970."""

    @staticmethod
    def panel(times, entities=("u1", "u2", "u3")):
        rng = np.random.default_rng(3)
        rows = []
        for entity in entities:
            a_values = rng.normal(size=len(times))
            for position, moment in enumerate(times):
                rows.append({
                    "when": moment, "entity": entity, "A": a_values[position],
                    "B": a_values[position - 1] if position else 0.0,
                })
        return pd.DataFrame(rows)

    def analyse(self, times):
        return analyze_time_series_graph(
            self.panel(times), [("A", "B")], time_column="when", entity_column="entity", window_count=3, max_lag=2,
        )

    @staticmethod
    def coverage(result):
        return next(d for d in result["diagnostics"] if d["label"] == "Time coverage")

    def test_whole_numbers_from_1800_to_2200_are_calendar_years(self):
        result = self.analyse(list(range(2000, 2012)))
        self.assertEqual(result["time_kind"], "calendar_year")
        self.assertEqual([(w["start"], w["end"]) for w in result["dynamic_graphs"]],
                         [("2000", "2003"), ("2004", "2007"), ("2008", "2011")])
        self.assertEqual(self.coverage(result)["value"], "2000 to 2011")
        self.assertIn("calendar years", self.coverage(result)["details"])
        # The year 2000 used to be shown as 1970-01-01T00:00:00.000002.
        self.assertNotIn("1970", json.dumps(result["dynamic_graphs"]) + self.coverage(result)["value"])
        self.assertEqual(result["edge_stability"][0]["best_lag"], 1)
        self.assertEqual(result["edge_stability"][0]["status"], "supported")

    def test_years_written_as_text_or_with_a_decimal_point_are_years_too(self):
        for times in ([str(year) for year in range(2000, 2012)], [float(year) for year in range(2000, 2012)]):
            result = self.analyse(times)
            self.assertEqual(result["time_kind"], "calendar_year")
            self.assertEqual(result["dynamic_graphs"][0]["start"], "2000")

    def test_other_numbers_are_an_ordered_index_and_are_shown_as_they_are(self):
        result = self.analyse(list(range(1, 13)))
        self.assertEqual(result["time_kind"], "numeric_index")
        self.assertEqual([(w["start"], w["end"]) for w in result["dynamic_graphs"]], [("1", "4"), ("5", "8"), ("9", "12")])
        self.assertEqual(self.coverage(result)["value"], "1 to 12")
        self.assertIn("not converted to dates", self.coverage(result)["details"])
        halves = self.analyse([step / 2 for step in range(12)])
        self.assertEqual((halves["dynamic_graphs"][0]["start"], halves["dynamic_graphs"][0]["end"]), ("0", "1.5"))

    def test_dates_are_still_dates(self):
        days = pd.date_range("2024-01-01", periods=12, freq="D")
        for times in (list(days), [day.strftime("%Y-%m-%d") for day in days]):
            result = self.analyse(times)
            self.assertEqual(result["time_kind"], "timestamp")
            self.assertEqual([(w["start"][:10], w["end"][:10]) for w in result["dynamic_graphs"]],
                             [("2024-01-01", "2024-01-04"), ("2024-01-05", "2024-01-08"), ("2024-01-09", "2024-01-12")])

    def test_the_world_bank_panel_is_labelled_with_its_years(self):
        panel = pd.read_csv(WORLD_BANK_PANEL)
        result = analyze_time_series_graph(
            panel, [("health_expenditure_per_capita", "child_mortality_rate")],
            time_column="year", entity_column="country", window_count=4, max_lag=2,
        )
        self.assertEqual(result["time_kind"], "calendar_year")
        self.assertEqual([(w["start"], w["end"]) for w in result["dynamic_graphs"]],
                         [("2000", "2005"), ("2006", "2010"), ("2011", "2016"), ("2017", "2021")])
        self.assertEqual(self.coverage(result)["value"], "2000 to 2021")
        missing = next(d for d in result["diagnostics"] if d["label"] == "Missing values")
        expected = int(panel[["health_expenditure_per_capita", "child_mortality_rate"]].isna().sum().sum())
        self.assertGreater(expected, 0)
        self.assertEqual((missing["value"], missing["status"]), (expected, "watch"))


class TimeSeriesMissingValueTests(SimpleTestCase):
    """Only observed values count. A value filled in with the median of all periods is not one."""

    def test_a_filled_in_value_is_not_an_observed_pair(self):
        # A is observed on four days only. Filled with its median, it used to give five
        # and six lagged pairs in the two windows, and the status "supported".
        days = pd.date_range("2024-01-01", periods=12, freq="D")
        rng = np.random.default_rng(4)
        a_values = np.full(12, np.nan)
        a_values[[0, 1, 6, 7]] = rng.normal(size=4)
        frame = pd.DataFrame({"when": days, "A": a_values, "B": rng.normal(size=12)})
        result = analyze_time_series_graph(frame, [("A", "B")], time_column="when", entity_column="", window_count=2, max_lag=1)
        for window in result["dynamic_graphs"]:
            edge = window["edges"][0]
            self.assertEqual((edge["status"], edge["strength"], edge["pairs"]), ("insufficient_evidence", None, 0))
        self.assertEqual(result["edge_stability"][0]["status"], "insufficient_evidence")
        self.assertEqual(result["temporal_hints"], {})
        missing = next(d for d in result["diagnostics"] if d["label"] == "Missing values")
        self.assertEqual((missing["value"], missing["status"]), (8, "watch"))
        self.assertIn("not filled in", missing["details"])

    def test_each_window_reports_its_observed_pairs(self):
        frame = TimeSeriesWindowTests.panel(["u1", "u2", "u3"], 12)
        complete = analyze_time_series_graph(frame, [("A", "B")], time_column="timestamp", entity_column="entity", window_count=3, max_lag=2)
        # Three entities and four days per window. The first day of the first window has no day before it.
        self.assertEqual([w["edges"][0]["pairs"] for w in complete["dynamic_graphs"]], [9, 12, 12])
        self.assertEqual(next(d for d in complete["diagnostics"] if d["label"] == "Missing values")["status"], "good")
        # One missing source value removes exactly the pair it belongs to.
        frame.loc[(frame["entity"] == "u1") & (frame["timestamp"] == "2024-01-06"), "A"] = np.nan
        result = analyze_time_series_graph(frame, [("A", "B")], time_column="timestamp", entity_column="entity", window_count=3, max_lag=2)
        self.assertEqual([w["edges"][0]["pairs"] for w in result["dynamic_graphs"]], [9, 11, 12])
        self.assertEqual([w["edges"][0]["best_lag"] for w in result["dynamic_graphs"]], [1, 1, 1])
        self.assertAlmostEqual(result["dynamic_graphs"][1]["edges"][0]["strength"], 1.0, places=6)


class TimeSeriesLagAndDirectionTests(SimpleTestCase):
    """The lag is the one most windows chose, and a relationship that reverses is not supported."""

    @staticmethod
    def series(parts, days=40):
        """One series; in window k, B is ``sign`` times the value A had ``lag`` days earlier."""
        rng = np.random.default_rng(8)
        total = days * len(parts)
        a_values = rng.normal(size=total)
        b_values = np.zeros(total)
        for window, (lag, sign) in enumerate(parts):
            for day in range(window * days, (window + 1) * days):
                if day >= lag:
                    b_values[day] = sign * a_values[day - lag]
        return pd.DataFrame({"when": pd.date_range("2020-01-01", periods=total, freq="D"), "A": a_values, "B": b_values})

    def analyse(self, parts):
        return analyze_time_series_graph(
            self.series(parts), [("A", "B")], time_column="when", entity_column="", window_count=len(parts), max_lag=3,
        )

    def test_a_relationship_that_reverses_is_not_supported_and_gets_no_lag_in_between(self):
        # Lag 1 and positive in the first window, lag 3 and negative in the second. This was
        # reported as lag 2, strength 1, stability 1, "supported".
        result = self.analyse([(1, 1), (3, -1)])
        edge = result["edge_stability"][0]
        self.assertEqual(edge["window_lags"], [1, 3])
        self.assertEqual(edge["window_directions"], [1, -1])
        self.assertIsNone(edge["best_lag"])
        self.assertEqual(edge["best_lag_tied"], [1, 3])
        self.assertEqual(edge["lag_counts"], {"1": 1, "3": 1})
        self.assertEqual(edge["status"], "direction_unstable")
        self.assertAlmostEqual(edge["mean_strength"], 1.0, places=3)
        self.assertEqual(edge["direction_consistency"], 0.0)
        # Such an edge must not support the graph elsewhere in the application.
        self.assertNotIn(("A", "B"), result["temporal_hints"])
        self.assertEqual([w["edges"][0]["direction"] for w in result["dynamic_graphs"]], [1, -1])
        changing = next(d for d in result["diagnostics"] if d["label"] == "Edges that change direction")
        self.assertEqual((changing["value"], changing["status"]), (1, "watch"))

    def test_the_lag_is_the_one_most_windows_chose(self):
        result = self.analyse([(1, 1), (1, 1), (3, 1)])
        edge = result["edge_stability"][0]
        # The average of 1, 1 and 3 rounds to 2, a lag no window chose.
        self.assertEqual(edge["window_lags"], [1, 1, 3])
        self.assertEqual(edge["best_lag"], 1)
        self.assertEqual(edge["best_lag_tied"], [])
        self.assertEqual(edge["lag_counts"], {"1": 2, "3": 1})
        self.assertEqual(edge["status"], "supported")
        self.assertEqual(result["temporal_hints"][("A", "B")]["best_lag"], 1)
        changing = next(d for d in result["diagnostics"] if d["label"] == "Edges that change direction")
        self.assertEqual((changing["value"], changing["status"]), (0, "good"))

    def test_a_weak_window_of_the_other_sign_is_not_a_reversal(self):
        # Clear and positive in the first half, close to nothing (and slightly negative) in the second.
        rng = np.random.default_rng(0)
        a_values = rng.normal(size=400)
        b_values = np.zeros(400)
        b_values[1:200] = a_values[0:199]
        b_values[200:] = -0.1 * a_values[199:399] + rng.normal(size=200)
        frame = pd.DataFrame({"when": pd.date_range("2020-01-01", periods=400, freq="D"), "A": a_values, "B": b_values})
        edge = analyze_time_series_graph(frame, [("A", "B")], time_column="when", entity_column="", window_count=2, max_lag=3)["edge_stability"][0]
        self.assertEqual(edge["window_directions"], [1, -1])
        self.assertLess(edge["window_strengths"][1], 0.2)
        self.assertEqual(edge["status"], "weak")


class EdgeVerifierTextColumnTests(SimpleTestCase):
    """The verifier must work on an upload as loaded, where categories and yes/no are text."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The bundled Telco sample: Contract and Churn are text, TotalCharges is text with blanks.
        cls.churn = pd.read_csv(Path(__file__).resolve().parents[2] / "Churn.csv")

    @staticmethod
    def checks(frame, source, target):
        edge = verify_proposed_edges(frame, [{"source": source, "target": target, "reason": "test"}])[0]
        return edge, {item["name"]: item for item in edge["verifier_breakdown"]}

    def test_text_columns_are_checked_not_rejected(self):
        edge, checks = self.checks(self.churn, "Contract", "Churn")
        self.assertEqual(checks["pair_coverage"]["score"], 1.0)
        self.assertEqual(checks["pair_coverage"]["status"], "supported")
        self.assertGreater(checks["marginal_correlation"]["score"], 0.3)
        self.assertIsNotNone(checks["partial_correlation"]["score"])
        self.assertEqual(edge["verification_status"], "supported")

    def test_a_raw_frame_scores_like_an_encoded_one(self):
        _, raw = self.checks(self.churn, "tenure", "Churn")
        _, encoded = self.checks(preprocess_data_frame_for_causal(self.churn), "tenure", "Churn")
        self.assertAlmostEqual(raw["marginal_correlation"]["score"], encoded["marginal_correlation"]["score"])
        # With the upload as loaded, the verifier can tell an identifier from a quantity and
        # does not "control for" customerID; an already encoded frame hides that difference.
        self.assertEqual(raw["partial_correlation"]["controls"], ["gender", "SeniorCitizen", "Partner"])
        self.assertIn("customerID", encoded["partial_correlation"]["controls"])

    def test_coverage_counts_blank_text_as_missing(self):
        blanks = int((self.churn["TotalCharges"].astype(str).str.strip() == "").sum())
        self.assertGreater(blanks, 0)
        _, checks = self.checks(self.churn, "TotalCharges", "Churn")
        self.assertAlmostEqual(checks["pair_coverage"]["score"], 1 - blanks / len(self.churn))


class AssociationMeasureTests(SimpleTestCase):
    """What the edge checks measure must not depend on what categories are called."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.churn = pd.read_csv(Path(__file__).resolve().parents[2] / "Churn.csv")
        cls.encoded = preprocess_data_frame_for_causal(cls.churn)

    @staticmethod
    def three_groups():
        # The outcome is 0 in the first group and 1 in the other two. Coded 0/1/2 in
        # alphabetical order this gave |r| = 0.87; renaming the odd group so that it sorts
        # into the middle gave 0.00 for the same data.
        return pd.DataFrame({
            "group": np.repeat(["alpha", "beta", "gamma"], 40),
            "y": np.r_[np.zeros(40), np.ones(80)],
            "other": np.tile([0.0, 1.0, 2.0, 3.0], 30),
        })

    def test_renaming_a_category_does_not_change_the_copilot_verdict(self):
        frame = self.three_groups()
        renamed = frame.assign(group=frame["group"].replace({"alpha": "bravo"}))
        proposal = [{"source": "group", "target": "y", "reason": "test"}]
        first, second = verify_proposed_edges(frame, proposal)[0], verify_proposed_edges(renamed, proposal)[0]
        scores = lambda edge: {item["name"]: item["score"] for item in edge["verifier_breakdown"]}
        for name in ("marginal_correlation", "partial_correlation"):
            self.assertAlmostEqual(scores(first)[name], scores(second)[name], places=9)
        self.assertAlmostEqual(scores(first)["marginal_correlation"], 1.0, places=9)  # the group decides y
        self.assertEqual(first["recommended_action"], second["recommended_action"])
        self.assertEqual(first["verification_status"], second["verification_status"])
        self.assertEqual(first["confidence"], second["confidence"])

    def test_each_measure_matches_its_textbook_definition(self):
        frame, encoded = self.churn, self.encoded
        score, metric, _ = pair_association(frame, encoded, "tenure", "MonthlyCharges")
        self.assertEqual(metric, "abs_pearson")
        self.assertAlmostEqual(score, abs(np.corrcoef(encoded["tenure"], encoded["MonthlyCharges"])[0, 1]), places=9)
        # A yes/no column against a number: the point-biserial correlation.
        score, metric, _ = pair_association(frame, encoded, "tenure", "Churn")
        self.assertAlmostEqual(score, abs(np.corrcoef(encoded["tenure"], encoded["Churn"])[0, 1]), places=9)
        # Categories against a number: the correlation ratio.
        groups = frame.groupby("Contract")["tenure"]
        between = (groups.size() * (groups.mean() - frame["tenure"].mean()) ** 2).sum()
        ratio = float(np.sqrt(between / ((frame["tenure"] - frame["tenure"].mean()) ** 2).sum()))
        score, metric, _ = pair_association(frame, encoded, "Contract", "tenure")
        self.assertEqual(metric, "correlation_ratio")
        self.assertAlmostEqual(score, ratio, places=9)
        # Two sets of categories: Cramer's V from the chi-square statistic.
        table = pd.crosstab(frame["Contract"], frame["PaymentMethod"])
        chi_square = chi2_contingency(table, correction=False)[0]
        score, metric, _ = pair_association(frame, encoded, "Contract", "PaymentMethod")
        self.assertEqual(metric, "cramers_v")
        self.assertAlmostEqual(score, float(np.sqrt(chi_square / (len(frame) * (min(table.shape) - 1)))), places=9)

    def test_partial_association_of_numbers_is_the_partial_correlation(self):
        rng = np.random.default_rng(5)
        z = rng.normal(size=400)
        frame = pd.DataFrame({"x": z + rng.normal(size=400), "y": z + rng.normal(size=400), "z": z})
        residual = lambda name: frame[name] - np.polyval(np.polyfit(frame["z"], frame[name], 1), frame["z"])
        expected = abs(np.corrcoef(residual("x"), residual("y"))[0, 1])
        score, _, controls = pair_association(frame, preprocess_data_frame_for_causal(frame), "x", "y", ["z"])
        self.assertEqual(controls, ["z"])
        self.assertAlmostEqual(score, expected, places=9)

    def test_a_category_used_as_a_control_is_label_independent_too(self):
        frame = self.three_groups().assign(x=np.tile([0.0, 1.0, 0.0, 2.0, 1.0], 24))
        frame["y"] = frame["y"] + 0.5 * frame["x"]
        renamed = frame.assign(group=frame["group"].replace({"alpha": "bravo"}))
        first = pair_association(frame, preprocess_data_frame_for_causal(frame), "x", "y", ["group"])[0]
        second = pair_association(renamed, preprocess_data_frame_for_causal(renamed), "x", "y", ["group"])[0]
        self.assertAlmostEqual(first, second, places=9)

    def test_identifier_like_text_is_not_assessed_as_a_quantity(self):
        score, metric, _ = pair_association(self.churn, self.encoded, "customerID", "Churn")
        self.assertIsNone(score)
        self.assertEqual(metric, "not_assessed")
        edge = verify_proposed_edges(self.churn, [{"source": "customerID", "target": "Churn", "reason": "test"}])[0]
        check = next(item for item in edge["verifier_breakdown"] if item["name"] == "marginal_correlation")
        self.assertIsNone(check["score"])
        self.assertIn("Not assessed", check["details"])

    def test_the_pairwise_ranking_is_label_independent(self):
        frame = self.three_groups()
        renamed = frame.assign(group=frame["group"].replace({"alpha": "bravo"}))
        first, second = association_matrix(frame), association_matrix(renamed)
        self.assertAlmostEqual(first.at["group", "y"], second.at["group", "y"], places=9)
        self.assertAlmostEqual(first.at["group", "y"], first.at["y", "group"], places=12)


class _Estimand:
    def __init__(self, backdoor):
        self._backdoor = backdoor

    def get_backdoor_variables(self):
        return self._backdoor


class BackdoorPathTests(SimpleTestCase):
    """Only non-causal paths need blocking, and a collider blocks until it is adjusted for."""

    @staticmethod
    def summary(edges, adjustment, treatment="T", outcome="Y"):
        graph = nx.DiGraph(edges)
        frame = pd.DataFrame({name: np.arange(6, dtype=float) for name in graph.nodes})
        result = build_admissibility_summary(graph, _Estimand(adjustment), treatment, outcome, frame)
        review = next(item for item in result["admissibility_checklist"] if item["label"] == "Backdoor path review")
        return result, review["status"]

    def test_direct_effect_is_a_causal_path_not_a_backdoor_path(self):
        result, status = self.summary([("T", "Y")], [])
        self.assertEqual(result["causal_paths"], ["T -> Y"])
        self.assertEqual(result["open_backdoor_paths"], [])
        self.assertEqual(status, "pass")

    def test_confounder_path_is_open_until_adjusted_for(self):
        edges = [("C", "T"), ("C", "Y"), ("T", "Y")]
        result, status = self.summary(edges, [])
        self.assertEqual(result["open_backdoor_paths"], ["T <- C -> Y"])
        self.assertEqual(result["minimal_adjustment_sets"], [["C"]])
        self.assertEqual(status, "warn")
        result, status = self.summary(edges, ["C"])
        self.assertEqual(result["blocked_paths"], ["T <- C -> Y"])
        self.assertEqual(result["open_backdoor_paths"], [])
        self.assertEqual(status, "pass")

    def test_mediated_effect_is_causal_and_adjusting_for_the_mediator_is_flagged(self):
        edges = [("T", "M"), ("M", "Y")]
        result, status = self.summary(edges, [])
        self.assertEqual(result["causal_paths"], ["T -> M -> Y"])
        self.assertEqual(status, "pass")
        result, status = self.summary(edges, ["M"])
        self.assertEqual(status, "warn")
        self.assertTrue(any("caused by the treatment" in issue for issue in result["graph_issues"]))

    def test_collider_keeps_a_path_closed_until_it_is_adjusted_for(self):
        # T <- A -> M <- B -> Y: M is a collider, so this backdoor path is closed as drawn.
        edges = [("A", "T"), ("A", "M"), ("B", "M"), ("B", "Y"), ("T", "Y")]
        result, status = self.summary(edges, [])
        self.assertEqual(result["blocked_paths"], ["T <- A -> M <- B -> Y"])
        self.assertEqual(result["minimal_adjustment_sets"], [[]])
        self.assertEqual(status, "pass")
        result, status = self.summary(edges, ["M"])
        self.assertEqual(result["open_backdoor_paths"], ["T <- A -> M <- B -> Y"])
        self.assertEqual(status, "warn")

    def test_adjusting_for_a_descendant_of_a_collider_opens_the_path_too(self):
        edges = [("A", "T"), ("A", "M"), ("B", "M"), ("B", "Y"), ("M", "D"), ("T", "Y")]
        result, status = self.summary(edges, ["D"])
        self.assertEqual(result["open_backdoor_paths"], ["T <- A -> M <- B -> Y"])
        self.assertEqual(status, "warn")

    def test_bundled_churn_graph_passes_with_its_adjustment_set(self):
        edges = [("tenure", "Contract"), ("tenure", "Churn"), ("gender", "Contract"),
                 ("gender", "Churn"), ("Contract", "Churn")]
        result, status = self.summary(edges, ["tenure", "gender"], "Contract", "Churn")
        self.assertEqual(result["causal_paths"], ["Contract -> Churn"])
        self.assertEqual(result["open_backdoor_paths"], [])
        self.assertEqual(result["blocked_paths"],
                         ["Contract <- gender -> Churn", "Contract <- tenure -> Churn"])
        self.assertEqual(status, "pass")

    def test_a_cycle_fails_the_review_instead_of_guessing(self):
        result, status = self.summary([("T", "Y"), ("Y", "T")], [])
        self.assertFalse(result["dag_valid"])
        self.assertEqual(status, "fail")


class StabilityVerdictTests(SimpleTestCase):
    """'Stable' is reserved for estimates that agree in size, not only in direction."""

    EDGES = [("C", "T"), ("C", "Y"), ("T", "Y")]  # yields two variants: canvas and minimal

    def verdict(self, *effects):
        results = [{"estimated_effect": value, "method_name": "test"} for value in effects]
        frame = pd.DataFrame({"C": [0.0, 1.0], "T": [0.0, 1.0], "Y": [0.0, 1.0]})
        with patch("causal_app.services.estimate_effect", side_effect=results):
            return compare_model_variants(frame, self.EDGES, "T", "Y")["stability"]

    def test_close_estimates_are_stable(self):
        stability = self.verdict(-0.150, -0.160)
        self.assertEqual(stability["verdict"], "stable")
        self.assertEqual(stability["stable_threshold"], 0.15)

    def test_same_direction_but_a_third_apart_is_not_stable(self):
        # The bundled Churn graph: -0.1545 adjusted, -0.2315 in the minimal model.
        stability = self.verdict(-0.1545, -0.2315)
        self.assertEqual(stability["verdict"], "moderate")
        self.assertAlmostEqual(stability["relative_spread"], 0.3326, places=3)
        self.assertIn("range", stability["summary"])

    def test_a_sign_change_is_unstable(self):
        self.assertEqual(self.verdict(-0.10, 0.10)["verdict"], "unstable")


class VariableCodingTests(SimpleTestCase):
    """A text column becomes numbers before estimation; the result has to say how."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.raw = pd.read_csv(Path(__file__).resolve().parents[2] / "Churn.csv")
        cls.encoded = preprocess_data_frame_for_causal(cls.raw)

    def test_three_category_treatment_is_reported_with_a_warning(self):
        treatment, outcome = variable_coding_notes(self.raw, self.encoded, "Contract", "Churn")
        self.assertEqual([(level["value"], level["code"]) for level in treatment["levels"]],
                         [("Month-to-month", 0.0), ("One year", 1.0), ("Two year", 2.0)])
        self.assertEqual(treatment["severity"], "warning")
        self.assertIn("equally far apart", treatment["message"])
        self.assertIn("Reviewed comparison", treatment["message"])
        # A yes/no outcome is explained, not warned about.
        self.assertEqual([(level["value"], level["code"]) for level in outcome["levels"]], [("No", 0.0), ("Yes", 1.0)])
        self.assertEqual(outcome["severity"], "info")

    def test_numeric_columns_need_no_note(self):
        # tenure is numeric; TotalCharges is numbers written as text, with blanks.
        self.assertEqual(variable_coding_notes(self.raw, self.encoded, "tenure", "TotalCharges"), [])

    def test_two_category_treatment_names_the_comparison(self):
        note = variable_coding_notes(self.raw, self.encoded, "gender", "tenure")[0]
        self.assertEqual(note["severity"], "info")
        self.assertIn("compares Male with Female", note["message"])


class EstimatorComparisonTests(SimpleTestCase):
    """Methods that cannot fit the treatment are set aside, and disagreement is measured
    against the size of the effect."""

    class _Model:
        def __init__(self):
            self.calls = []

        def estimate_effect(self, _estimand, method_name):
            self.calls.append(method_name)
            return type("Estimate", (), {"value": -0.15})()

    METHODS = ["backdoor.linear_regression", "backdoor.propensity_score_matching"]

    def test_propensity_methods_are_not_applicable_to_a_three_level_treatment(self):
        model = self._Model()
        results = run_estimator_comparison(model, None, self.METHODS, treatment_name="Contract", treatment_values=3)
        self.assertEqual(model.calls, ["backdoor.linear_regression"])
        self.assertEqual([item["status"] for item in results], ["ok", "not_applicable"])
        self.assertIn("Contract takes 3 values", results[1]["note"])
        self.assertEqual(results[1]["error"], "")

    def test_propensity_methods_run_for_a_two_level_treatment(self):
        model = self._Model()
        results = run_estimator_comparison(model, None, self.METHODS, treatment_name="T", treatment_values=2)
        self.assertEqual(model.calls, self.METHODS)
        self.assertEqual([item["status"] for item in results], ["ok", "ok"])

    @staticmethod
    def spread(*effects, not_applicable=0):
        comparison = [{"method_name": f"m{i}", "estimated_effect": value, "error": "", "status": "ok"}
                      for i, value in enumerate(effects)]
        comparison += [{"method_name": f"n{i}", "estimated_effect": None, "error": "", "status": "not_applicable"}
                       for i in range(not_applicable)]
        diagnostics, _, score = summarize_robustness(comparison, {}, {}, effects[0])
        return next(item for item in diagnostics if item["label"] == "Estimator spread"), score

    def test_small_effects_that_differ_by_half_are_flagged(self):
        # 0.12 apart: fine under the old absolute limit of 0.2, but a 32% disagreement.
        item, score = self.spread(-0.26, -0.38)
        self.assertEqual(item["status"], "watch")
        self.assertAlmostEqual(item["relative"], 0.3158, places=3)
        self.assertIn("disagree by 32%", item["details"])
        self.assertAlmostEqual(score, 0.6842, places=3)

    def test_close_estimates_agree(self):
        item, _ = self.spread(-0.150, -0.155)
        self.assertEqual(item["status"], "good")

    def test_a_single_estimate_cannot_show_agreement(self):
        item, _ = self.spread(-0.15, not_applicable=2)
        self.assertEqual(item["status"], "watch")
        self.assertIn("no other method fits this treatment", item["details"])


class PresetLayoutTests(SimpleTestCase):
    """A preset graph must show every arrow: none may run behind a node it does not touch."""

    NODE_RADIUS = 27  # canvas nodes are 54 px wide

    def clearance(self, edges):
        positions = canvas_positions(edges)
        self.assertEqual(set(positions), {name for edge in edges for name in edge})
        return arrow_clearance({name: (p["x"], p["y"]) for name, p in positions.items()}, edges)

    def test_bundled_samples_show_every_arrow(self):
        manifest = json.loads((Path(__file__).resolve().parents[2] / "examples/manifest.json").read_text(encoding="utf-8"))
        for sample in manifest["samples"]:
            edges = [tuple(edge) for edge in sample["edges"]]
            with self.subTest(sample=sample["id"]):
                self.assertGreater(self.clearance(edges), self.NODE_RADIUS + 30)

    def test_the_old_grid_hid_an_arrow_behind_a_node(self):
        # Churn, Contract and gender sat in one row, so gender -> Churn ran through Contract.
        edges = [("tenure", "Contract"), ("tenure", "Churn"), ("gender", "Contract"),
                 ("gender", "Churn"), ("Contract", "Churn")]
        grid = {name: (120 + i % 3 * 220, 100 + i // 3 * 180)
                for i, name in enumerate(sorted({n for edge in edges for n in edge}))}
        self.assertLess(arrow_clearance(grid, edges), 1)

    def test_a_shortcut_past_a_mediator_is_not_drawn_through_it(self):
        self.assertGreater(self.clearance([("A", "B"), ("B", "C"), ("A", "C")]), self.NODE_RADIUS + 30)

    def test_layout_stays_centred_when_that_already_leaves_room(self):
        # Two confounders left, treatment and outcome on the centre line: the usual picture.
        edges = [("tenure", "Contract"), ("tenure", "Churn"), ("gender", "Contract"),
                 ("gender", "Churn"), ("Contract", "Churn")]
        positions = canvas_positions(edges)
        self.assertEqual(positions["Contract"]["y"], positions["Churn"]["y"])
        self.assertEqual(positions["gender"]["y"] + positions["tenure"]["y"], 2 * positions["Churn"]["y"])
        self.assertLess(positions["gender"]["x"], positions["Contract"]["x"])
        self.assertLess(positions["Contract"]["x"], positions["Churn"]["x"])

    def test_positions_are_reproducible(self):
        edges = [("A", "B"), ("B", "C"), ("A", "C")]
        self.assertEqual(canvas_positions(edges), canvas_positions(list(reversed(edges))))
