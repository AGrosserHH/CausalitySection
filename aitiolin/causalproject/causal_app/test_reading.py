"""Reading a CSV, and the numbers and dates written in it as text."""

import numpy as np
import pandas as pd
from django.test import SimpleTestCase

from .agent_service import apply_cleaning_plan, profile_data_frame, suggest_cleaning_plan
from .reading import ColumnCountError, read_csv_text, read_dates, read_numbers
from .services import preprocess_data_frame_for_causal, variable_coding_notes


class CsvColumnTests(SimpleTestCase):
    def test_a_trailing_comma_does_not_move_values_to_another_column(self):
        # pandas took the first column as row labels: T held the values of Y, and X was empty.
        for rows in ("0,100,7,\n1,101,8,\n", "0,100,7\n1,101,8,\n"):
            frame = read_csv_text("T,Y,X\n" + rows)
            self.assertEqual(list(frame.columns), ["T", "Y", "X"])
            self.assertEqual(frame.to_numpy().tolist(), [[0, 100, 7], [1, 101, 8]])

    def test_a_surplus_value_is_refused_with_its_line(self):
        with self.assertRaisesMessage(ColumnCountError, "Line 3 has 3 values, but the header names 2 columns"):
            read_csv_text("a,b\n1,2\n1,5,2\n")

    def test_spaces_around_column_names_are_removed(self):
        self.assertEqual(list(read_csv_text("T, Y ,X\n0,1,2\n").columns), ["T", "Y", "X"])

    def test_a_short_row_and_a_quoted_comma_are_fine(self):
        frame = read_csv_text('a,b\n"x,y",2\nz\n')
        self.assertEqual(frame["a"].tolist(), ["x,y", "z"])
        self.assertTrue(np.isnan(frame["b"].iloc[1]))


class NumberTextTests(SimpleTestCase):
    def read(self, *entries):
        return read_numbers(pd.Series(list(entries), dtype=object))

    def test_decimal_commas(self):
        reading = self.read("58,8", "88,9", "14,1", "1.234,5")
        self.assertEqual(reading.values.tolist(), [58.8, 88.9, 14.1, 1234.5])
        self.assertEqual(reading.style, "decimal_comma")

    def test_thousands_separators(self):
        reading = self.read("1,234.5", "12", "2,000")
        self.assertEqual(reading.values.tolist(), [1234.5, 12.0, 2000.0])
        self.assertEqual((reading.style, reading.ambiguous), ("thousands_comma", False))

    def test_a_comma_that_could_be_either_is_reported(self):
        reading = self.read("1,234", "56,789")
        self.assertEqual(reading.values.tolist(), [1234.0, 56789.0])
        self.assertTrue(reading.ambiguous)

    def test_a_word_for_a_missing_number_does_not_turn_the_column_into_text(self):
        reading = self.read("1", "2", "unknown", "3")
        self.assertTrue(reading.is_numeric)
        self.assertEqual(reading.values.dropna().tolist(), [1.0, 2.0, 3.0])

    def test_categories_are_not_numbers(self):
        self.assertFalse(self.read("a", "b", "unknown").is_numeric)
        self.assertFalse(self.read("18-24", "25-34").is_numeric)


class DateTextTests(SimpleTestCase):
    DAYS = pd.date_range("2024-01-01", periods=60, freq="D")

    def test_the_order_of_day_and_month_is_decided_for_the_whole_column(self):
        for pattern, order in (("%d.%m.%Y", "day_first"), ("%d/%m/%Y", "day_first"), ("%m/%d/%Y", "month_first"),
                               ("%d.%m.%y", "day_first"), ("%Y-%m-%d", "")):
            with self.subTest(pattern=pattern):
                reading = read_dates(pd.Series(self.DAYS.strftime(pattern)))
                # Read one by one, 22 of these 60 days got day and month swapped.
                self.assertEqual(reading.values.dt.tz_localize(None).tolist(), list(self.DAYS))
                self.assertEqual((reading.order, reading.ambiguous), (order, False))

    def test_monthly_data_shows_its_order_by_the_day_that_never_changes(self):
        months = pd.date_range("2023-01-01", periods=24, freq="MS") + pd.Timedelta(days=4)
        reading = read_dates(pd.Series(months.strftime("%d/%m/%Y")))
        self.assertEqual(reading.values.dt.month.tolist(), list(months.month))
        self.assertFalse(reading.ambiguous)

    def test_an_undecidable_order_is_reported_and_a_mixture_is_not_read(self):
        self.assertTrue(read_dates(pd.Series(["03/04/2024", "05/06/2024"])).ambiguous)
        mixed = read_dates(pd.Series(["31/01/2024", "01/31/2024"]))
        self.assertEqual((mixed.order, mixed.read), ("mixed", 0))

    def test_numbers_and_ranges_are_not_dates(self):
        for entries in (["58,8", "88,9"], ["18-24", "25-34"], ["Marketing 2020", "May"]):
            self.assertEqual(read_dates(pd.Series(entries)).read, 0, entries)


class PreprocessingOfTextTests(SimpleTestCase):
    def test_decimal_commas_are_numbers_not_dates(self):
        frame = preprocess_data_frame_for_causal(pd.DataFrame({"x": ["58,8", "88,9", "14,1"]}))
        self.assertEqual(frame["x"].tolist(), [58.8, 88.9, 14.1])
        self.assertEqual(frame.attrs["column_kinds"], {"x": "numeric"})

    def test_a_quarter_of_unknown_entries_keeps_the_numbers(self):
        # These became alphabetical codes: "10" before "9", correlation 0.44 with the real value.
        values = [str(number) if number % 4 else "unknown" for number in range(200)]
        frame = pd.DataFrame({"x": values, "y": range(200)})
        encoded = preprocess_data_frame_for_causal(frame)
        known = frame["x"] != "unknown"
        self.assertEqual(encoded["x"][known].tolist(), [float(value) for value in frame["x"][known]])
        note = variable_coding_notes(frame, encoded, "x", "y")[0]
        self.assertEqual(note["severity"], "warning")
        self.assertIn("50 of 200 entries of x are not numbers", note["message"])

    def test_what_is_still_coded_alphabetically_is_said(self):
        values = [str(number) if number % 3 else f"text {number}" for number in range(60)]
        frame = pd.DataFrame({"x": values, "y": range(60)})
        note = variable_coding_notes(frame, preprocess_data_frame_for_causal(frame), "x", "y")[0]
        self.assertEqual(note["severity"], "warning")
        self.assertIn("coded in alphabetical order", note["message"])

    def test_the_reading_of_dates_is_noted(self):
        days = pd.date_range("2024-01-01", periods=60, freq="D")
        frame = pd.DataFrame({"day": days.strftime("%d.%m.%Y"), "y": range(60)})
        encoded = preprocess_data_frame_for_causal(frame)
        self.assertTrue(encoded["day"].is_monotonic_increasing)
        self.assertIn("day/month/year", variable_coding_notes(frame, encoded, "day", "y")[0]["message"])


class ProfileAndCleaningTests(SimpleTestCase):
    @staticmethod
    def issues(frame):
        profile = profile_data_frame(frame)
        return profile, {(issue["issue_type"], issue.get("column")) for issue in profile["issues"]}

    def test_a_name_that_only_ends_in_id_is_no_identifier(self):
        numbers = np.arange(40)
        frame = pd.DataFrame({name: numbers + 1000 for name in ("amount_paid", "bid", "humid", "grid")})
        _profile, issues = self.issues(frame)
        self.assertFalse([item for item in issues if item[0] == "id_like_column"])

    def test_identifiers_are_still_recognised(self):
        names = ("id", "customer_id", "customerID", "CustomerId", "id_number", "customerid", "uuid")
        frame = pd.DataFrame({name: np.arange(40) + 1000 for name in names})
        _profile, issues = self.issues(frame)
        self.assertEqual({column for kind, column in issues if kind == "id_like_column"}, set(names))

    def test_infinite_values_are_reported_and_left_out(self):
        profile, issues = self.issues(pd.DataFrame({"x": [1.0, 2.0, np.inf, 3.0], "y": [1, 2, 3, 4]}))
        self.assertIn(("infinite_values", "x"), issues)
        statistics = next(column for column in profile["columns"] if column["name"] == "x")
        self.assertNotIn(np.inf, [value for value in statistics.values() if isinstance(value, float)])

    def test_a_median_recorded_for_true_and_false_still_fills_the_gap(self):
        # Plans recorded before the most frequent value was suggested must give the same file.
        frame = pd.DataFrame({"a": [True, None, False, True]})
        self.assertEqual(self.clean(frame, "impute_missing", "a", strategy="median")[0]["a"].tolist(), [1.0, 1.0, 0.0, 1.0])

    def test_a_logarithm_never_empties_a_column_without_numbers(self):
        for values in (["a", "b", "c"], [True, None, False]):
            cleaned, step = self.clean(pd.DataFrame({"a": values}), "log_transform", "a")
            self.assertEqual(cleaned["a"].tolist(), values)
            self.assertIn("skipped", step["detail"])

    def clean(self, frame, step_type, column, **params):
        cleaned, applied = apply_cleaning_plan(frame, [{"step_type": step_type, "column": column, "params": params}])
        return cleaned, applied[0]

    def test_coercing_a_decimal_comma_does_not_multiply_by_ten(self):
        # "1,5" became 15.
        cleaned, step = self.clean(pd.DataFrame({"x": ["1,5", "2,25", "n/a"]}), "coerce_numeric", "x")
        self.assertEqual(cleaned["x"].dropna().tolist(), [1.5, 2.25])
        self.assertIn("decimal comma", str(step))

    def test_normalising_dates_keeps_day_and_month(self):
        cleaned, _step = self.clean(pd.DataFrame({"d": ["13.02.2024", "03.02.2024"]}), "normalize_datetime", "d")
        self.assertEqual([value[:10] for value in cleaned["d"]], ["2024-02-13", "2024-02-03"])

    def test_missing_values_get_a_suggestion_that_does_something(self):
        days = pd.date_range("2024-01-01", periods=40, freq="D").strftime("%Y-%m-%d")
        frame = pd.DataFrame({
            "answer": ["yes", "no", "yes", None] * 10,
            "day": [None if row % 10 == 0 else day for row, day in enumerate(days)],
            "amount": [None if row % 10 == 0 else float(row) for row in range(40)],
        })
        plan = suggest_cleaning_plan(profile_data_frame(frame))
        fills = {step["column"]: step for step in plan if step["step_type"] == "impute_missing"}
        # The median of yes and no, and of text dates, did nothing. No date is made up instead.
        self.assertEqual(set(fills), {"answer", "amount"})
        self.assertEqual(fills["answer"]["params"]["strategy"], "mode")
        cleaned, _applied = apply_cleaning_plan(frame, list(fills.values()))
        self.assertEqual(int(cleaned[["answer", "amount"]].isna().sum().sum()), 0)
        self.assertEqual(cleaned["answer"].tolist()[3], "yes")
