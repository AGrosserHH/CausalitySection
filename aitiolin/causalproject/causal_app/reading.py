"""How a CSV file and the text in it become numbers and dates.

Upload, profiling, cleaning, estimation and time-series mode all read through this module, so
one value cannot be a number in one place and a date or a category in another.
"""

import csv
import io
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

MISSING_TEXT = {"", "nan", "none", "null", "na", "n/a", "<na>"}
# Words people write where a number is missing. They only count as missing in a column that
# otherwise holds numbers: among categories, "unknown" is a category.
NUMBER_PLACEHOLDERS = {
    "unknown", "missing", "not available", "not reported", "not known", "n.a.", "n.a", "#n/a",
    "unbekannt", "keine angabe", "k.a.", "k. a.", "-", "--", "---", ".", "..", "...", "?",
}
# A text column counts as numbers (or dates) from this share of its entries on.
READABLE_SHARE = 0.8


class ColumnCountError(ValueError):
    """A data row holds more values than the header has columns."""


def read_csv_file(path) -> pd.DataFrame:
    """Read a stored CSV file. See read_csv_text."""
    with open(path, encoding="utf-8-sig", newline="") as stream:
        return read_csv_text(stream.read())


def read_csv_text(text: str, nrows: int | None = None) -> pd.DataFrame:
    """Read CSV text so that every value stays in the column its header names.

    Left to itself, pandas takes the first column as row labels when the data rows have one
    field more than the header, which a trailing comma is enough to cause: every value then
    appears under the name of the column before it. Surplus fields that are empty are ignored
    here; a surplus value is refused, because nothing says which column it belongs to.

    Column names are stripped, so "T, Y" names the columns T and Y.
    """
    rows = csv.reader(io.StringIO(text))
    try:
        width = len(next(rows))
    except StopIteration:
        raise pd.errors.EmptyDataError("The file is empty.") from None
    for row in rows:
        if len(row) > width and any(value.strip() for value in row[width:]):
            raise ColumnCountError(
                f"Line {rows.line_num} has {len(row)} values, but the header names {width} columns. "
                "Put values that contain a comma in quotation marks."
            )
    frame = pd.read_csv(io.StringIO(text), index_col=False, usecols=range(width), nrows=nrows)
    frame.columns = [str(name).strip() for name in frame.columns]
    return frame


def normalized_text(series: pd.Series) -> pd.Series:
    """Stripped text, with the usual spellings of a missing value as missing."""
    text = series.astype("string").str.strip()
    return text.mask(text.str.lower().isin(MISSING_TEXT))


# ---------------------------------------------------------------------------------- numbers

_POINT_NUMBER = r"[+-]?(?:\d+|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d+)?(?:[eE][+-]?\d+)?"
_COMMA_NUMBER = r"[+-]?(?:\d+|[1-9]\d{0,2}(?:\.\d{3})+)(?:,\d+)?(?:[eE][+-]?\d+)?"
_POINTS_AS_THOUSANDS = r"[+-]?[1-9]\d{0,2}(?:\.\d{3}){2,}"


@dataclass
class NumberReading:
    values: pd.Series  # floats; missing where the entry is missing or not a number
    style: str = "plain"  # plain, decimal_comma or thousands_comma
    ambiguous: bool = False  # the commas could be decimal commas as well as thousands separators
    observed: int = 0  # entries that are not missing
    read: int = 0  # entries that are numbers
    placeholders: int = 0  # entries such as "unknown"
    unread: list = field(default_factory=list)  # examples of entries that are not numbers

    @property
    def share(self) -> float:
        """Share of numbers among all entries that are not missing."""
        return self.read / self.observed if self.observed else 0.0

    @property
    def is_numeric(self) -> bool:
        """Numbers, apart from a few other entries and from words for a missing value."""
        entries = self.observed - self.placeholders
        return self.share >= 0.5 and self.read >= READABLE_SHARE * entries


def read_numbers(series: pd.Series) -> NumberReading:
    """Read a column as numbers, including "1,5" and "1.234,5" or "1,234.5".

    Whether a comma is a decimal comma or a thousands separator is decided once for the whole
    column, by the reading that fits more of its entries. Where both fit all of them ("1,234"),
    the comma is a thousands separator and the reading says that it is ambiguous.
    """
    if pd.api.types.is_bool_dtype(series):
        values = series.astype("Int64").astype("float")
        count = int(values.notna().sum())
        return NumberReading(values, observed=count, read=count)
    if pd.api.types.is_numeric_dtype(series):
        values = series.astype("float")
        count = int(values.notna().sum())
        return NumberReading(values, observed=count, read=count)

    text = normalized_text(series)
    observed = text.notna()
    values = pd.to_numeric(text, errors="coerce").astype("float")
    values = pd.Series(values.to_numpy(dtype=float, na_value=np.nan), index=series.index)
    open_entries = observed & values.isna()
    reading = NumberReading(values, observed=int(observed.sum()))

    if open_entries.any():
        placeholder = open_entries & text.str.lower().isin(NUMBER_PLACEHOLDERS).fillna(False)
        reading.placeholders = int(placeholder.sum())
        remaining = text[open_entries & ~placeholder]
        if (remaining.str.contains(",", regex=False) | remaining.str.fullmatch(_POINTS_AS_THOUSANDS)).any():
            entries = text[observed & ~placeholder]
            as_point = entries.str.fullmatch(_POINT_NUMBER).astype(bool)
            as_comma = entries.str.fullmatch(_COMMA_NUMBER).astype(bool)
            if as_comma.sum() > as_point.sum():
                written = entries[as_comma].str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
                reading.style = "decimal_comma"
            elif as_point.any():
                written = entries[as_point].str.replace(",", "", regex=False)
                reading.style = "thousands_comma"
                with_comma = entries.str.contains(",", regex=False).astype(bool)
                reading.ambiguous = bool(as_comma[with_comma & as_point].all() and as_comma.sum() == as_point.sum())
            else:
                written = None
            if written is not None:
                values.loc[written.index] = pd.to_numeric(written, errors="coerce").to_numpy(dtype=float, na_value=np.nan)
                if not (written.index.isin(remaining.index)).any():
                    reading.style, reading.ambiguous = "plain", False
        rest = text[observed & values.isna()]
        reading.unread = list(dict.fromkeys(rest.tolist()))[:3]

    reading.read = int(values.notna().sum())
    return reading


# ------------------------------------------------------------------------------------ dates

_DAY_AND_MONTH = r"^(\d{1,2})([./-])(\d{1,2})[./-](\d{4}|\d{2})(?:[ T,]+(\S.*))?$"
_YEAR_FIRST = r"^\d{4}[-/.]\d{1,2}(?:[-/.]\d{1,2})?(?:[ T].*)?$"
_QUARTER = r"^\d{4}[- ]?[qQ][1-4]$"
_TIME_OF_DAY = r"^\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?$"
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_MONTH_NAME = rf"(?i)^(?=.*\b{_MONTH}\b)(?:.*\b\d{{4}}\b.*|\d{{1,2}}[-\s./]+{_MONTH}[-\s./,]+\d{{2}})$"
# Two orders in one column: up to this share of contradicting entries is read as typing errors.
_ORDER_ERROR_SHARE = 0.02


@dataclass
class DateReading:
    values: pd.Series  # UTC timestamps; missing where the entry is missing or not a date
    order: str = ""  # day_first, month_first or mixed, for dates such as 03/04/2024
    ambiguous: bool = False  # no entry shows whether the day or the month comes first
    observed: int = 0
    read: int = 0

    @property
    def share(self) -> float:
        return self.read / self.observed if self.observed else 0.0


def _day_month_order(first: pd.Series, second: pd.Series, years: pd.Series, separators: pd.Series):
    """Which of two numbers is the day, decided for the column as a whole."""
    day_first = int(((first > 12) & (second <= 12)).sum())
    month_first = int(((second > 12) & (first <= 12)).sum())
    if day_first or month_first:
        smaller, larger = sorted((day_first, month_first))
        if smaller > _ORDER_ERROR_SHARE * (smaller + larger):
            return "mixed", False
        return ("day_first" if day_first > month_first else "month_first"), False
    if (separators == ".").all():
        return "day_first", False  # 03.04.2024 is written day first wherever points are used
    if years.nunique() > 1:
        # Over several years, the number that never changes is the day: monthly or yearly data.
        if first.nunique() == 1 and second.nunique() > 1:
            return "day_first", False
        if second.nunique() == 1 and first.nunique() > 1:
            return "month_first", False
    return "month_first", True


def read_dates(series: pd.Series) -> DateReading:
    """Read a column as dates, with the order of day and month decided once per column.

    Read entry by entry, 13/02/2024 is the 13th of February and 03/02/2024 the 2nd of March,
    which scrambles the order of time without an error. Only entries written like a date are
    read: a lenient parser also finds dates in "58,8" or "18-24".
    """
    if pd.api.types.is_datetime64_any_dtype(series):
        values = pd.to_datetime(series, utc=True)
        count = int(values.notna().sum())
        return DateReading(values, observed=count, read=count)

    text = normalized_text(series)
    observed = text.notna()
    reading = DateReading(pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns, UTC]"), observed=int(observed.sum()))
    entries = text[observed]
    if entries.empty:
        return reading

    written = pd.Series(pd.NA, index=entries.index, dtype="string")
    year_first = entries.str.match(_YEAR_FIRST).astype(bool)
    written[year_first] = entries[year_first].str.replace(
        r"^(\d{4})[./](\d{1,2})(?:[./](\d{1,2}))?", lambda m: "-".join(part for part in m.groups() if part), regex=True,
    )
    as_is = (entries.str.match(_QUARTER) | entries.str.match(_MONTH_NAME)).astype(bool)
    written[as_is] = entries[as_is]
    clock = entries.str.match(_TIME_OF_DAY).astype(bool)
    written[clock] = "1970-01-01 " + entries[clock]

    parts = entries.str.extract(_DAY_AND_MONTH)
    parts = parts[parts[0].notna()]
    if len(parts):
        first, second = parts[0].astype(int), parts[2].astype(int)
        years = parts[3].astype(int)
        short = parts[3].str.len() == 2
        years = years.where(~short, years + np.where(years < 70, 2000, 1900))
        reading.order, reading.ambiguous = _day_month_order(first, second, years, parts[1])
        if reading.order != "mixed":
            day, month = (first, second) if reading.order == "day_first" else (second, first)
            written[parts.index] = (
                years.astype(str) + "-" + month.astype(str).str.zfill(2) + "-" + day.astype(str).str.zfill(2)
                + (" " + parts[4]).fillna("")
            )

    written = written.dropna()
    if len(written):
        parsed = pd.to_datetime(written, errors="coerce", utc=True, format="mixed")
        reading.values.loc[parsed.index] = parsed.astype("datetime64[ns, UTC]")
    reading.read = int(reading.values.notna().sum())
    return reading


DATE_ORDER_TEXT = {"day_first": "day/month/year", "month_first": "month/day/year"}


def _quoted(values: list) -> str:
    return ", ".join(f"'{value}'" for value in values)


def number_note(name: str, reading: NumberReading) -> dict | None:
    """What a reader should know about a text column that was read as numbers."""
    parts, severity = [], "info"
    if reading.style == "decimal_comma":
        parts.append(f"{name} is written with a decimal comma (1.234,5) and was read as numbers.")
    elif reading.style == "thousands_comma":
        if reading.ambiguous:
            severity = "warning"
            parts.append(
                f"The commas in {name} were read as thousands separators (1,234 is 1234). If they are "
                "decimal commas, replace them by points in the file."
            )
        else:
            parts.append(f"The commas in {name} were read as thousands separators.")
    left = reading.observed - reading.read
    if left:
        severity = "warning"
        parts.append(
            f"{left} of {reading.observed} entries of {name} are not numbers (for example {_quoted(reading.unread)}) "
            "and count as missing."
        )
    return {"severity": severity, "message": " ".join(parts)} if parts else None


def date_note(name: str, reading: DateReading) -> dict | None:
    """What a reader should know about a text column that was read as dates."""
    parts, severity = [], "info"
    if reading.order == "mixed":
        return {"severity": "warning", "message": (
            f"{name} mixes dates with the day first and dates with the month first, so they cannot be read "
            "reliably. Write them as YYYY-MM-DD."
        )}
    if reading.order:
        parts.append(f"The dates in {name} were read as {DATE_ORDER_TEXT[reading.order]}.")
        if reading.ambiguous:
            severity = "warning"
            parts.append(
                "No entry shows whether the day or the month comes first. If this is wrong, write them as YYYY-MM-DD."
            )
    left = reading.observed - reading.read
    if left:
        severity = "warning"
        parts.append(f"{left} of {reading.observed} entries of {name} are not dates and count as missing.")
    return {"severity": severity, "message": " ".join(parts)} if parts else None
