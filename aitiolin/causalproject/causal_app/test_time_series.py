"""Time-series mode: what counts as chance, and what a lag is."""

import numpy as np
import pandas as pd
from django.test import SimpleTestCase

from .services import analyze_time_series_graph


def analyse(frame, time="when", entity="", windows=4, lags=3):
    return analyze_time_series_graph(
        frame, [("A", "B")], time_column=time, entity_column=entity, window_count=windows, max_lag=lags,
    )


def diagnostic(result, label):
    return next((item for item in result["diagnostics"] if item["label"] == label), None)


class ChanceTests(SimpleTestCase):
    @staticmethod
    def unrelated(rng, rows, trend=False):
        values = rng.normal(size=(2, rows))
        if trend:
            values = values.cumsum(axis=1)
        return pd.DataFrame({"when": pd.date_range("2020-01-01", periods=rows), "A": values[0], "B": values[1]})

    def share_supported(self, rows, trend=False, repeats=100):
        rng = np.random.default_rng(5)
        found = [analyse(self.unrelated(rng, rows, trend))["edge_stability"][0]["status"] for _ in range(repeats)]
        return found.count("supported") / repeats

    def test_noise_is_rarely_supported(self):
        # The strongest of three lags in a short window is rarely small: 23% with 12 rows and
        # 18% with 48 rows were "supported". The limit leaves room around the intended 5%.
        for rows in (12, 48):
            with self.subTest(rows=rows):
                self.assertLessEqual(self.share_supported(rows), 0.10)

    def test_two_unrelated_trends_are_not_supported(self):
        self.assertLessEqual(self.share_supported(48, trend=True), 0.05)

    def test_a_real_relation_is_still_found(self):
        rng = np.random.default_rng(6)
        a_values = rng.normal(size=100)
        frame = pd.DataFrame({"when": pd.date_range("2020-01-01", periods=100), "A": a_values})
        frame["B"] = np.r_[0.0, a_values[:-1]] + rng.normal(size=100)
        edge = analyse(frame)["edge_stability"][0]
        self.assertEqual((edge["status"], edge["best_lag"]), ("supported", 1))
        self.assertLess(edge["chance_p"], 0.001)


class LagTests(SimpleTestCase):
    @staticmethod
    def yearly(count=60):
        rng = np.random.default_rng(2)
        a_values = rng.normal(size=count)
        return pd.DataFrame({
            "when": np.arange(1900, 1900 + count), "A": a_values,
            "B": np.r_[0.0, a_values[:-1]] + 0.2 * rng.normal(size=count),
        })

    def test_a_missing_year_does_not_shorten_the_lag(self):
        # Lagged by rows, the value of two years ago passed for the value of last year.
        frame = self.yearly()
        gaps = frame[np.random.default_rng(3).random(len(frame)) < 0.6]
        result = analyse(gaps, windows=2)
        self.assertEqual(result["time_step"], "1 year")
        edge = result["edge_stability"][0]
        self.assertEqual((edge["status"], edge["best_lag"]), ("supported", 1))
        self.assertGreater(edge["mean_strength"], 0.9)

    def test_the_length_of_a_lag_is_stated(self):
        self.assertEqual(analyse(self.yearly()[::2], windows=2)["time_step"], "2 years")
        for dates, step in (
            (pd.date_range("2015-01-31", periods=60, freq="ME"), "1 month"),
            (pd.date_range("2015-01-01", periods=60, freq="QS"), "3 months"),
            (pd.date_range("2024-01-01", periods=60, freq="B"), "1 business day"),
            (pd.date_range("2024-01-01", periods=60, freq="W"), "7 days"),
            (pd.date_range("2024-01-01", periods=60, freq="h"), "1 hour"),
        ):
            with self.subTest(step=step):
                result = analyse(self.yearly().assign(when=dates), windows=2)
                self.assertEqual(result["time_step"], step)
                self.assertEqual(result["edge_stability"][0]["best_lag"], 1)
                self.assertEqual([w["edges"][0]["pairs"] for w in result["dynamic_graphs"]], [29, 30])

    def test_irregular_times_fall_back_to_rows_and_say_so(self):
        start = pd.Timestamp("2024-01-01")
        offsets = np.sort(np.random.default_rng(4).integers(0, 10**7, size=60))
        result = analyse(self.yearly().assign(when=[start + pd.Timedelta(seconds=int(s)) for s in offsets]), windows=2)
        self.assertEqual(result["time_step"], "1 row")
        self.assertEqual(diagnostic(result, "Time step")["status"], "watch")

    def test_day_first_dates_are_accepted_and_ordered(self):
        days = pd.date_range("2024-01-01", periods=60)
        for pattern in ("%d.%m.%Y", "%d/%m/%Y"):
            result = analyse(self.yearly().assign(when=days.strftime(pattern)), windows=2)
            self.assertEqual(result["dynamic_graphs"][1]["end"][:10], "2024-02-29")
            self.assertEqual(result["time_step"], "1 day")

    def test_dates_in_two_orders_are_refused(self):
        days = list(pd.date_range("2024-01-01", periods=60))
        mixed = [day.strftime("%d/%m/%Y" if row % 2 else "%m/%d/%Y") for row, day in enumerate(days)]
        with self.assertRaisesMessage(ValueError, "Write them as YYYY-MM-DD"):
            analyse(self.yearly().assign(when=mixed))


class SeriesTests(SimpleTestCase):
    def panel(self, entities=3):
        parts = []
        for number in range(entities):
            rng = np.random.default_rng(number)
            a_values = rng.normal(size=30)
            parts.append(pd.DataFrame({
                "when": np.arange(1990, 2020), "who": f"u{number}", "A": a_values, "B": np.r_[0.0, a_values[:-1]],
            }))
        return pd.concat(parts, ignore_index=True)

    def test_several_series_without_an_entity_column_are_refused(self):
        with self.assertRaisesMessage(ValueError, "as the entity column"):
            analyse(self.panel())
        self.assertEqual(analyse(self.panel(), entity="who")["edge_stability"][0]["status"], "supported")

    def test_rows_without_an_entity_do_not_form_a_series(self):
        frame = self.panel()
        frame.loc[[3, 40], "who"] = None
        result = analyse(frame, entity="who")
        self.assertEqual(diagnostic(result, "Entities")["value"], 3)
        left_out = diagnostic(result, "Rows left out")
        self.assertEqual(left_out["value"], 2)
        self.assertIn("without a value in 'who'", left_out["details"])

    def test_unordered_categories_are_not_assessed_whatever_they_are_called(self):
        # Strength 0.457 for low/mid/high and 0.943 for the same data with other names.
        levels = np.random.default_rng(1).integers(0, 3, size=60)
        for names in (["low", "mid", "high"], ["a", "b", "c"]):
            frame = pd.DataFrame({
                "when": pd.date_range("2024-01-01", periods=60),
                "A": [names[level] for level in levels], "B": np.r_[0, levels[:-1]],
            })
            edge = analyse(frame)["edge_stability"][0]
            self.assertEqual((edge["status"], edge["mean_strength"]), ("not_assessed", None))
            self.assertIn("A has three or more categories", edge["note"])
