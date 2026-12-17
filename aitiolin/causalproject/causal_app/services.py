import functools
import itertools
import math
import os
import warnings
from typing import Any

import matplotlib
import networkx as nx
import numpy as np
import pandas as pd
from django.conf import settings
from scipy.stats import chi2, norm, t as student_t

from .analysis.checks import _robustness_value
from .analysis.engine import AnalysisError, propensity
from .reading import READABLE_SHARE, date_note, normalized_text, number_note, read_dates, read_numbers

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def get_causal_model_class():
    from dowhy import CausalModel

    return CausalModel


LINEAR_REGRESSION = "backdoor.linear_regression"


def suppress_numeric_estimation_warnings(func):
    """Silence numpy/statsmodels RuntimeWarnings raised during estimation.

    A singular regression design matrix (constant or perfectly collinear
    columns) makes statsmodels' condition-number check divide by zero. The
    estimate is still returned; the underlying data problem is surfaced to the
    user through the agent profiler (constant_column / collinear_pair issues)
    rather than as console spam on every run.
    """

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            return func(*args, **kwargs)

    return wrapper


def preprocess_data_frame_for_causal(
    data_frame: pd.DataFrame, impute: bool = True, required: tuple[str, ...] = ()
) -> pd.DataFrame:
    """Turn every column into numbers.

    Rows without a value in one of the ``required`` columns are left out, never filled in.

    With ``impute`` a missing value is replaced by the column's median, or by its most
    frequent value for categories and columns with two values. Without it, missing stays
    missing, which is what an analysis needs that counts observations, such as the
    time-series mode.
    """
    processed = data_frame.copy()

    true_tokens = {"true", "t", "yes", "y", "1", "on"}
    false_tokens = {"false", "f", "no", "n", "0", "off"}
    boolean_tokens = true_tokens | false_tokens
    # How each column became numbers: numeric, boolean, datetime or category. Category
    # codes follow the alphabetical order of the labels and carry no meaning of their own,
    # so anything that measures association must not treat them as quantities.
    kinds: dict[str, str] = {}
    # What a reader should know about how the text in a column was read.
    notes: dict[str, dict[str, str]] = {}

    for column in processed.columns:
        series = processed[column]

        if pd.api.types.is_bool_dtype(series):
            processed[column] = series.astype("Int64").astype("float")
            kinds[column] = "boolean"
            continue

        if pd.api.types.is_numeric_dtype(series):
            kinds[column] = "numeric"
            continue

        normalized_text = series.astype("string").str.strip()
        normalized_lower = normalized_text.str.lower()
        non_empty = normalized_lower[normalized_lower.notna() & (normalized_lower != "")]

        if not non_empty.empty and non_empty.isin(boolean_tokens).all():
            # A mapping, unlike a function, is never asked about a missing value: it stays missing.
            as_numbers = normalized_lower.map(
                {**dict.fromkeys(true_tokens, 1.0), **dict.fromkeys(false_tokens, 0.0)}
            )
            processed[column] = pd.to_numeric(as_numbers, errors="coerce").astype("float")
            kinds[column] = "boolean"
            continue

        numbers = read_numbers(series)
        if numbers.is_numeric:
            processed[column] = numbers.values
            kinds[column] = "numeric"
            notes[column] = number_note(str(column), numbers)
            continue

        dates = read_dates(series)
        if dates.read and dates.share >= READABLE_SHARE:
            epoch_seconds = (dates.values - pd.Timestamp("1970-01-01", tz="UTC")) / pd.Timedelta(seconds=1)
            processed[column] = epoch_seconds.astype("float")
            kinds[column] = "datetime"
            notes[column] = date_note(str(column), dates)
            continue

        if dates.order == "mixed":
            notes[column] = date_note(str(column), dates)
        elif numbers.share >= 0.5:
            notes[column] = {
                "severity": "warning",
                "message": (
                    f"Only {numbers.share:.0%} of the entries of {column} are numbers, so it was treated as "
                    "text and coded in alphabetical order. Those codes mean nothing as numbers. Convert the "
                    "column with the cleaning step \"coerce numeric\" first."
                ),
            }

        cleaned = normalized_text.replace({"": pd.NA, "nan": pd.NA, "none": pd.NA, "null": pd.NA})
        categories = cleaned.astype("category")
        # cat.codes marks a missing value with -1. It stays missing: it is not a category.
        # (Replacing -1 by pd.NA and converting to float raised a TypeError, so any text
        # column with one missing value stopped the whole analysis.)
        category_codes = categories.cat.codes.astype("float")
        processed[column] = category_codes.where(category_codes >= 0)
        kinds[column] = "category"

    processed = processed.replace([float("inf"), float("-inf")], np.nan)

    needed = [name for name in required if name in processed.columns]
    if needed:
        processed = processed[processed[needed].notna().all(axis=1)]

    # How many values of each column were missing and have been filled in.
    filled: dict[str, int] = {}
    for column in processed.columns:
        series = processed[column]
        if not pd.api.types.is_numeric_dtype(series):
            continue

        numeric_series = pd.to_numeric(series, errors="coerce")
        if not impute:
            processed[column] = numeric_series
        elif not numeric_series.notna().any():
            processed[column] = numeric_series.fillna(0.0)
        elif numeric_series.notna().all():
            processed[column] = numeric_series
        else:
            filled[column] = int(numeric_series.isna().sum())
            if kinds.get(column) in {"category", "boolean"} or numeric_series.nunique() == 2:
                # The median of category codes, or of 0 and 1, can fall between two of them. The
                # most frequent value is one the column really takes.
                processed[column] = numeric_series.fillna(float(numeric_series.mode().iloc[0]))
            else:
                processed[column] = numeric_series.fillna(float(numeric_series.median()))

    processed.attrs["column_kinds"] = kinds
    processed.attrs["filled"] = filled
    processed.attrs["reading_notes"] = {name: note for name, note in notes.items() if note}
    return processed


CATEGORY_LEVEL_LIMIT = 12

# Leaving out, or filling in, more than this share of the rows is worth a warning. A judgement call.
MISSING_SHARE_LIMIT = 0.05


def prepare_query_data(
    raw_frame: pd.DataFrame, required: tuple[str, ...]
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """The rows a question about ``required`` (treatment and outcome) can be answered from.

    Returns these rows as loaded, the same rows as numbers, and what was left out. A missing
    treatment or outcome is never filled in: the median of 0 and 1 is a third treatment value,
    and any filled value pulls the estimate towards zero. Raises ValueError if no row is left.
    """
    encoded = preprocess_data_frame_for_causal(raw_frame, required=required)
    attrs = dict(encoded.attrs)
    total, used = len(raw_frame.index), len(encoded.index)
    names = " and ".join(required)
    if not used:
        raise ValueError(f"No row has a usable value of {names}, so there is nothing to analyse.")
    usable = raw_frame.loc[encoded.index].reset_index(drop=True)
    encoded = encoded.reset_index(drop=True)
    encoded.attrs = attrs

    excluded = total - used
    missing: dict[str, int] = {}
    if excluded:
        present = [name for name in dict.fromkeys(required) if name in raw_frame.columns]
        as_numbers = preprocess_data_frame_for_causal(raw_frame[present], impute=False)
        missing = {name: int(as_numbers[name].isna().sum()) for name in as_numbers.columns}
        missing = {name: count for name, count in missing.items() if count}
    notes = []
    if excluded:
        listing = ", ".join(f"{name} in {count}" for name, count in missing.items())
        notes.append(
            f"{excluded} of {total} rows ({excluded / total:.1%}) were left out because they have no usable value of "
            f"{names} ({listing}). The result describes the other {used} rows. It holds for all rows only if the "
            "missing values have nothing to do with the outcome, apart from what is adjusted for."
        )
    sample = {
        "rows": total, "used": used, "excluded": excluded, "missing": missing, "notes": notes,
        "large_exclusion": bool(excluded > MISSING_SHARE_LIMIT * total),
    }
    return usable, encoded, sample


def describe_category_coding(raw: pd.Series, encoded: pd.Series) -> list[dict[str, Any]] | None:
    """How a text column became numbers: [{'value': 'One year', 'code': 1.0}, ...] in code order.

    Read off the encoded column itself, so it cannot drift from what the estimators see.
    None for a column that was numeric already, that only held numbers written as text,
    or that has too many distinct values to be a set of categories.
    """
    if pd.api.types.is_numeric_dtype(raw) or pd.api.types.is_bool_dtype(raw):
        return None
    text = raw.astype("string").str.strip()
    observed = text.notna() & ~text.str.lower().isin({"", "nan", "none", "null"})
    pairs = pd.DataFrame({"value": text[observed], "code": pd.to_numeric(encoded[observed], errors="coerce")})
    pairs = pairs.dropna().drop_duplicates()
    if pairs.empty or len(pairs) > CATEGORY_LEVEL_LIMIT or pairs["value"].duplicated().any():
        return None
    as_numbers = pd.to_numeric(pairs["value"], errors="coerce")
    if as_numbers.notna().all() and (as_numbers == pairs["code"]).all():
        return None
    pairs = pairs.sort_values("code")
    return [{"value": str(row.value), "code": float(row.code)} for row in pairs.itertuples()]


def variable_coding_notes(
    raw_frame: pd.DataFrame,
    encoded_frame: pd.DataFrame,
    treatment_name: str,
    outcome_name: str,
    other_names: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Say how a text treatment or outcome was turned into numbers, and warn where the coding
    decides what the estimate means: more than two categories are placed on one evenly spaced
    scale, which the data may not support. For these two and for the other variables of the graph
    it also says what reading the column involved: decimal commas, dates, unreadable entries."""
    notes: list[dict[str, Any]] = []
    kinds = encoded_frame.attrs.get("column_kinds", {})
    reading_notes = encoded_frame.attrs.get("reading_notes", {})

    def add(name, role, severity, message, levels=()):
        notes.append({"variable": name, "role": role, "levels": list(levels), "severity": severity, "message": message})

    for name, role in ((treatment_name, "treatment"), (outcome_name, "outcome")):
        if name not in raw_frame.columns or name not in encoded_frame.columns:
            continue
        if name in reading_notes:
            add(name, role, reading_notes[name]["severity"], reading_notes[name]["message"])
        if kinds.get(name) in {"numeric", "datetime"}:
            values = sorted(pd.Series(encoded_frame[name]).dropna().unique().tolist())
            if role == "outcome" and len(values) == 2 and values != [0, 1]:
                low, high = values
                gap = high - low
                add(name, role, "info", (
                    f"{name} takes the two values {low:g} and {high:g}. The estimate is a change in the average "
                    f"of {name}"
                    + (f", which here equals the change in the share of {high:g}." if gap == 1
                       else f". Divided by {gap:g} it is the change in the share of {high:g}.")
                ))
            continue
        levels = describe_category_coding(raw_frame[name], encoded_frame[name])
        if not levels:
            count = int(pd.Series(encoded_frame[name]).nunique())
            if kinds.get(name) == "category" and count > CATEGORY_LEVEL_LIMIT and name not in reading_notes:
                add(name, role, "warning", (
                    f"{name} holds {count} different texts, coded in alphabetical order. The code means nothing "
                    "as a number, and neither does an estimate that uses it."
                ))
            continue
        listing = ", ".join(f"{level['value']} = {level['code']:g}" for level in levels)
        if len(levels) == 2:
            low, high = levels[0]["value"], levels[1]["value"]
            message = (
                f"{name} is coded {listing}. The estimate compares {high} with {low}."
                if role == "treatment"
                else f"{name} is coded {listing}. The estimate is a change in the share of {high}."
            )
            severity = "info"
        elif role == "treatment":
            message = (
                f"{name} has {len(levels)} categories, coded in alphabetical order: {listing}. "
                "The estimate is the change in the outcome for one step up this code. That treats "
                "the categories as ordered and equally far apart, which the data may not support. "
                "To compare two specific categories, use Reviewed comparison."
            )
            severity = "warning"
        else:
            message = (
                f"{name} has {len(levels)} categories, coded in alphabetical order: {listing}. "
                "The estimate is a change in this code, which has a clear meaning only if the "
                "categories are ordered and equally far apart."
            )
            severity = "warning"
        add(name, role, severity, message, levels)

    filled = encoded_frame.attrs.get("filled", {})
    for name in sorted(set(other_names or []) - {treatment_name, outcome_name}):
        if name in reading_notes:
            add(name, "other", reading_notes[name]["severity"], reading_notes[name]["message"])
        if filled.get(name):
            share = filled[name] / max(len(encoded_frame.index), 1)
            add(name, "other", "warning" if share > MISSING_SHARE_LIMIT else "info", (
                f"{filled[name]} missing values of {name} ({share:.1%}) were filled in with its middle or most frequent "
                f"value. Where {name} is adjusted for, the adjustment does not work in these rows."
            ))
    return notes


def _escape_gml_label(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def build_dot_graph(edges: list[tuple[str, str]]) -> tuple[str, nx.DiGraph, set[str]]:
    graph = nx.DiGraph()
    graph.add_edges_from(edges)
    nodes = sorted(set(graph.nodes()))

    node_index = {name: index for index, name in enumerate(nodes)}
    gml_lines = ["graph[", "  directed 1"]

    for name in nodes:
        gml_lines.append(f'  node[ id {node_index[name]} label "{_escape_gml_label(name)}" ]')

    for source, target in edges:
        if source in node_index and target in node_index:
            gml_lines.append(
                f"  edge[ source {node_index[source]} target {node_index[target]} ]"
            )

    gml_lines.append("]")
    gml_graph = "\n".join(gml_lines)
    return gml_graph, graph, set(nodes)


def select_estimation_method(identified_estimand: Any, requested_method: str | None) -> str | None:
    if requested_method:
        return requested_method

    try:
        if identified_estimand.get_backdoor_variables() is not None:
            return "backdoor.linear_regression"
        if identified_estimand.get_instrumental_variables() is not None:
            return "iv.instrumental_variable"
        if identified_estimand.get_frontdoor_variables() is not None:
            return "frontdoor.two_stage_regression"
    except Exception:
        return "backdoor.linear_regression"

    return None


def identify_query(data_frame: pd.DataFrame, treatment_name: str, outcome_name: str, dot_graph: str) -> dict[str, Any]:
    """DoWhy's model and estimand for a query, with the variables the estimate will use."""
    model = get_causal_model_class()(data=data_frame, treatment=treatment_name, outcome=outcome_name, graph=dot_graph)
    return {"model": model, "estimand": model.identify_effect()}


def adjustment_variables(identified_estimand: Any) -> list[str]:
    """Sorted, so the same graph always reports its set in the same order."""
    try:
        return sorted(identified_estimand.get_backdoor_variables() or [])
    except Exception:
        return []


def outcome_causes_beside(model: Any) -> list[str]:
    """Causes of the outcome that are not adjusted for. DoWhy lets the effect vary with them."""
    try:
        return sorted(model.get_effect_modifiers() or [])
    except Exception:
        return []


def rejection_reasons(
    data_frame: pd.DataFrame,
    directed_graph: nx.DiGraph,
    treatment_name: str,
    outcome_name: str,
    adjustment_set: list[str],
    overlap: dict[str, Any] | None = None,
) -> list[str]:
    """Why an effect should not be calculated from this graph and these data; empty if nothing speaks
    against it. The badge of the Identification panel and every estimate use this one rule."""
    if not nx.has_path(directed_graph, treatment_name, outcome_name):
        return [
            f"The graph has no directed path from {treatment_name} to {outcome_name}. It states that "
            "there is no effect, so an estimate of zero comes from the graph and not from the data."
        ]
    overlap = overlap or assess_overlap(data_frame, treatment_name, adjustment_set)
    if overlap["status"] == "none":
        return ["Overlap check failed.", *overlap["warnings"]]
    return []


def estimate_effect(
    data_frame: pd.DataFrame,
    treatment_name: str,
    outcome_name: str,
    dot_graph: str,
    requested_method: str | None,
    identified: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Legacy DoWhy entry point: fail explicitly; never silently switch estimators.

    For reviewed encoding, explicit contrasts and uncertainty use the reviewed-comparison path (causal_app.analysis).
    """
    identified = identified or identify_query(data_frame, treatment_name, outcome_name, dot_graph)
    model, identified_estimand = identified["model"], identified["estimand"]
    if identified_estimand is None:
        raise ValueError("Causal effect not identifiable from the given graph.")
    method_name = select_estimation_method(identified_estimand, requested_method)
    if method_name is None or method_name == "backdoor.diff_in_means_fallback":
        raise ValueError("No supported identified method selected. Use an explicitly labelled descriptive comparison separately.")
    try:
        causal_estimate = model.estimate_effect(identified_estimand, method_name=method_name)
        value = getattr(causal_estimate, "value", getattr(causal_estimate, "estimate", None))
        if np.ndim(value) != 0 or value is None or not np.isfinite(float(value)):
            raise ValueError("Estimator did not return a finite scalar effect.")
    except Exception as exc:
        # Say why: the chained exception reaches the log, never the person running the analysis.
        cause = (str(exc).strip().splitlines() or [type(exc).__name__])[0][:200].rstrip(".")
        raise ValueError(
            f"The requested estimator ({method_name}) failed: {cause}. "
            "No other method or unadjusted mean difference was substituted. "
            "Review encoding, identification and method compatibility."
        ) from exc
    return {"estimated_effect": float(value), "method_name": method_name,
            "adjustment_set": adjustment_variables(identified_estimand),
            "effect_modifiers": outcome_causes_beside(model), "estimand_string": str(identified_estimand)}


def _layered_positions(graph: nx.DiGraph) -> tuple[dict[str, tuple[float, float]], int, int]:
    """Left-to-right layered layout: column = topological generation, rows ordered
    by the mean row of each node's parents (a one-pass barycenter heuristic that
    keeps most arrows short and reduces crossings)."""
    if nx.is_directed_acyclic_graph(graph):
        generations = [list(layer) for layer in nx.topological_generations(graph)]
    else:  # cyclic graphs cannot be layered; fall back to a single column per node
        generations = [[node] for node in graph.nodes()]

    positions: dict[str, tuple[float, float]] = {}
    x_gap, y_gap = 3.2, 1.25
    for column, layer in enumerate(generations):
        def sort_key(node: str) -> tuple[float, str]:
            parent_rows = [positions[p][1] for p in graph.predecessors(node) if p in positions]
            return (-float(np.mean(parent_rows)) if parent_rows else 0.0, node)

        ordered = sorted(layer, key=sort_key)
        for row, node in enumerate(ordered):
            positions[node] = (column * x_gap, ((len(ordered) - 1) / 2 - row) * y_gap)
    max_rows = max(len(layer) for layer in generations) if generations else 1
    return positions, len(generations), max_rows


def arrow_clearance(positions: dict[str, tuple[float, float]], edges: list[tuple[str, str]]) -> float:
    """Smallest distance between an arrow and a node that is not one of its two ends."""
    smallest = float("inf")
    for source, target in edges:
        (ax, ay), (bx, by) = positions[source], positions[target]
        dx, dy = bx - ax, by - ay
        length_squared = dx * dx + dy * dy
        if length_squared == 0:
            continue
        for node, (px, py) in positions.items():
            if node in (source, target):
                continue
            along = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_squared))
            smallest = min(smallest, math.hypot(px - (ax + along * dx), py - (ay + along * dy)))
    return smallest


# Canvas nodes are 54 px wide. An arrow this far from a node's centre clears it visibly.
CANVAS_ARROW_ROOM = 60.0


def canvas_positions(edge_list: list[tuple[str, str]]) -> dict[str, dict[str, int]]:
    """Canvas coordinates for a preset graph: causes on the left, effects on the right.

    Columns follow the causal order, each centred on the same line. If that leaves an
    arrow too close to a node it does not touch, columns are shifted up or down until
    every arrow has room, so none is hidden behind a node, as happened when nodes were
    laid out in a grid by name.
    """
    edges = [(str(source), str(target)) for source, target in edge_list]
    graph = nx.DiGraph(edges)
    if nx.is_directed_acyclic_graph(graph):
        layers = [sorted(layer) for layer in nx.topological_generations(graph)]
    else:
        layers = [[node] for node in sorted(graph.nodes)]

    column_gap, layer_height = 240, 280

    def place(shifts: tuple[int, ...]) -> dict[str, tuple[float, float]]:
        placed: dict[str, tuple[float, float]] = {}
        for column, (layer, shift) in enumerate(zip(layers, shifts)):
            for row, node in enumerate(layer):
                offset = 0.0 if len(layer) == 1 else -layer_height / 2 + row * layer_height / (len(layer) - 1)
                placed[node] = (column * column_gap, offset + shift)
        return placed

    best = place((0,) * len(layers))
    best_clearance = arrow_clearance(best, edges)
    if best_clearance < CANVAS_ARROW_ROOM and 1 < len(layers) <= 6:  # 3^6 arrangements at most
        # Fewest shifted columns first, so the result stays as close to centred as it can.
        arrangements = sorted(
            itertools.product((0, -90, 90), repeat=len(layers)),
            key=lambda shifts: sum(1 for shift in shifts if shift),
        )
        for shifts in arrangements:
            candidate = place(shifts)
            clearance = arrow_clearance(candidate, edges)
            if clearance >= CANVAS_ARROW_ROOM:
                best = candidate
                break
            if clearance > best_clearance + 1e-9:
                best, best_clearance = candidate, clearance

    top = min((y for _, y in best.values()), default=0.0)
    return {node: {"x": int(round(140 + x)), "y": int(round(80 + y - top))} for node, (x, y) in best.items()}


def draw_dag_figure(
    graph: nx.DiGraph,
    image_path: str,
    treatment_name: str | None = None,
    outcome_name: str | None = None,
) -> None:
    """Render the causal graph as a proper DAG: layered left-to-right, full node
    labels in boxes, arrowheads that stop at the box border, treatment and outcome
    highlighted."""
    positions, n_columns, max_rows = _layered_positions(graph)
    font_size = 9
    fig_width = max(6.0, 2.6 * n_columns)
    fig_height = max(3.5, 0.75 * max_rows + 1.0)
    fig, ax = plt.subplots(figsize=(fig_width, fig_height), dpi=150)
    ax.set_xlim(-1.6, 3.2 * max(n_columns - 1, 0) + 1.6)
    ax.set_ylim(-(max_rows - 1) / 2 * 1.25 - 0.9, (max_rows - 1) / 2 * 1.25 + 0.9)
    ax.axis("off")

    def half_extent_points(label: str) -> tuple[float, float]:
        pad = 7.0
        return 0.5 * len(label) * font_size * 0.62 + pad, 0.5 * font_size * 1.35 + pad

    def shrink_for(source: str, target: str, node: str, radius: float, at_end: bool) -> float:
        """Distance (in points) from a node's centre to its box border along the
        arrow's direction, so arrowheads end exactly at the box. For curved
        (arc3) edges the direction is the arc's tangent at that end, taken from
        matplotlib's control point: midpoint + radius * (dy, -dx)."""
        a = ax.transData.transform(positions[source])
        b = ax.transData.transform(positions[target])
        dx, dy = b[0] - a[0], b[1] - a[1]
        control = ((a[0] + b[0]) / 2 + radius * dy, (a[1] + b[1]) / 2 - radius * dx)
        if at_end:
            tx, ty = b[0] - control[0], b[1] - control[1]
        else:
            tx, ty = control[0] - a[0], control[1] - a[1]
        norm = float(np.hypot(tx, ty)) or 1.0
        cos_x, cos_y = abs(tx) / norm, abs(ty) / norm
        half_w, half_h = half_extent_points(node)
        candidates = []
        if cos_x > 1e-6:
            candidates.append(half_w / cos_x)
        if cos_y > 1e-6:
            candidates.append(half_h / cos_y)
        return min(candidates) if candidates else half_h

    column_of = {node: round(x / 3.2) for node, (x, _) in positions.items()}
    for index, (source, target) in enumerate(graph.edges()):
        # Edges that skip layers would run straight through intermediate boxes;
        # bend them, alternating above/below, in proportion to the layers skipped.
        span = column_of[target] - column_of[source]
        same_row = abs(positions[source][1] - positions[target][1]) < 1e-9
        if span > 1 and same_row:
            radius = min(0.18 * span, 0.5) * (1 if index % 2 else -1)
        else:
            radius = 0.06
        ax.annotate(
            "",
            xy=positions[target],
            xytext=positions[source],
            arrowprops=dict(
                arrowstyle="-|>",
                color="#64748b",
                lw=1.3,
                mutation_scale=16,
                shrinkA=shrink_for(source, target, source, radius, at_end=False),
                shrinkB=shrink_for(source, target, target, radius, at_end=True),
                connectionstyle=f"arc3,rad={radius}",
            ),
            zorder=1,
        )

    for node, (x, y) in positions.items():
        if node == treatment_name:
            face, edge = "#fde68a", "#b45309"
        elif node == outcome_name:
            face, edge = "#bbf7d0", "#047857"
        else:
            face, edge = "#dbeafe", "#1e3a5f"
        ax.text(
            x, y, node, ha="center", va="center", fontsize=font_size, zorder=3,
            bbox=dict(boxstyle="round,pad=0.45", facecolor=face, edgecolor=edge, linewidth=1.2),
        )

    if treatment_name or outcome_name:
        legend = []
        if treatment_name:
            legend.append(f"treatment: {treatment_name}")
        if outcome_name:
            legend.append(f"outcome: {outcome_name}")
        ax.text(0.0, 1.0, " | ".join(legend), transform=ax.transAxes, fontsize=8,
                color="#475569", ha="left", va="bottom")

    fig.savefig(image_path, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def generate_graph_image(
    graph_id: int,
    graph: nx.DiGraph,
    treatment_name: str | None = None,
    outcome_name: str | None = None,
) -> str:
    graph_directory = os.path.join(settings.MEDIA_ROOT, "causal_graphs")
    os.makedirs(graph_directory, exist_ok=True)

    image_name = f"causal_graph_{graph_id}.png"
    image_path = os.path.join(graph_directory, image_name)
    draw_dag_figure(graph, image_path, treatment_name, outcome_name)
    return settings.MEDIA_URL.rstrip("/") + f"/causal_graphs/{image_name}"


_MISSING_TEXT_TOKENS = {"", "nan", "none", "null"}


def _observed_mask(series: pd.Series) -> pd.Series:
    """True where a cell holds a value. Text counts as observed; blanks and null words do not."""
    if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
        return series.notna()
    text = series.astype("string").str.strip().str.lower()
    return text.notna() & ~text.isin(_MISSING_TEXT_TOKENS)


def _safe_pair_coverage(data_frame: pd.DataFrame, source: str, target: str) -> float | None:
    if source not in data_frame.columns or target not in data_frame.columns or data_frame.empty:
        return None

    try:
        observed = _observed_mask(data_frame[source]) & _observed_mask(data_frame[target])
    except Exception:
        return None

    return float(observed.mean())


ASSOCIATION_DETAILS = {
    "abs_pearson": "Absolute Pearson correlation between source and target.",
    "correlation_ratio": (
        "Correlation ratio between source and target: how much of the numeric variable the "
        "categories explain. It does not depend on what the categories are called."
    ),
    "cramers_v": (
        "Cramér's V between source and target, both categorical. It does not depend on what "
        "the categories are called."
    ),
    "not_assessed": (
        "Not assessed: a variable is missing, constant, or text with too many distinct values "
        "to compare as categories."
    ),
}


def _association_block(
    raw: pd.Series, encoded: pd.Series, kind: str, as_control: bool = False
) -> tuple[np.ndarray | None, np.ndarray, bool]:
    """One variable as columns for an association measure.

    Returns the columns (or None when the variable cannot be assessed), the rows that hold
    a value, and whether the variable is categorical. A number, a yes/no or a date is one
    column. A text column with a few categories becomes one indicator column per category
    after the first, so nothing depends on the labels or their alphabetical order. Text
    with more distinct values than CATEGORY_LEVEL_LIMIT (an identifier, free text) is not
    assessed. Used as a control, missing categories get an indicator of their own.
    """
    observed = _observed_mask(raw)
    if kind != "category":
        values = pd.to_numeric(encoded, errors="coerce").to_numpy(dtype=float)
        return values.reshape(-1, 1), observed.to_numpy(dtype=bool), False
    labels = raw.astype("string").str.strip()
    levels = sorted(labels[observed].unique())
    if not 2 <= len(levels) <= CATEGORY_LEVEL_LIMIT:
        return None, observed.to_numpy(dtype=bool), True
    columns = [(labels == level).fillna(False).to_numpy(dtype=float) for level in levels[1:]]
    if as_control and not observed.all():
        columns.append((~observed).to_numpy(dtype=float))
    return np.column_stack(columns), observed.to_numpy(dtype=bool), True


def _residual_basis(block: np.ndarray, design: np.ndarray) -> np.ndarray:
    """Orthonormal basis of what is left of the columns after the design explains what it can."""
    coefficients, *_ = np.linalg.lstsq(design, block, rcond=None)
    left, singular, _ = np.linalg.svd(block - design @ coefficients, full_matrices=False)
    if not singular.size or singular.max() <= 1e-10:
        return left[:, :0]
    return left[:, singular > singular.max() * 1e-8]


def _association(x: np.ndarray, y: np.ndarray, controls: np.ndarray | None = None) -> float | None:
    """Strength of association between two sets of columns, from 0 to 1.

    The root mean square of the canonical correlations, after removing what the control
    columns explain. For two numbers that is the absolute Pearson (or partial)
    correlation; for categories against a number the correlation ratio; for two sets of
    categories Cramér's V. One definition covers every combination, and indicator columns
    make it independent of category names.
    """
    rows = len(x)
    design = np.ones((rows, 1)) if controls is None else np.column_stack([np.ones(rows), controls])
    if rows < 5 or rows <= design.shape[1] + x.shape[1] + y.shape[1]:
        return None
    basis_x, basis_y = _residual_basis(x, design), _residual_basis(y, design)
    if not basis_x.shape[1] or not basis_y.shape[1]:
        return None
    canonical = np.clip(np.linalg.svd(basis_x.T @ basis_y, compute_uv=False), 0.0, 1.0)
    return float(np.sqrt(np.sum(canonical ** 2) / min(basis_x.shape[1], basis_y.shape[1])))


def pair_association(
    raw_frame: pd.DataFrame,
    encoded_frame: pd.DataFrame,
    source: str,
    target: str,
    control_names: list[str] | tuple[str, ...] = (),
) -> tuple[float | None, str, list[str]]:
    """Association between two variables on the rows where both are observed, optionally
    after controlling for others. Returns the score, the name of the measure, and the
    controls that could be used (text with too many distinct values is left out)."""
    kinds = encoded_frame.attrs.get("column_kinds", {})

    def block(name: str, as_control: bool = False):
        if name not in raw_frame.columns or name not in encoded_frame.columns:
            return None, None, False
        return _association_block(raw_frame[name], encoded_frame[name], kinds.get(name, "numeric"), as_control)

    x, x_observed, x_categorical = block(source)
    y, y_observed, y_categorical = block(target)
    if x is None or y is None:
        return None, "not_assessed", []
    metric = "cramers_v" if x_categorical and y_categorical else "correlation_ratio" if x_categorical or y_categorical else "abs_pearson"
    rows = x_observed & y_observed
    control_blocks, used = [], []
    for name in control_names:
        z, _observed, _categorical = block(name, as_control=True)
        if z is not None:
            control_blocks.append(z[rows])
            used.append(name)
    controls = np.column_stack(control_blocks) if control_blocks else None
    try:
        score = _association(x[rows], y[rows], controls)
    except np.linalg.LinAlgError:
        score = None
    return score, metric if score is not None else "not_assessed", used


def association_matrix(raw_frame: pd.DataFrame) -> pd.DataFrame:
    """Pairwise association between all columns, NaN where a pair cannot be assessed.
    The same measures as pair_association, so ranking variable pairs does not depend on
    category names either."""
    encoded = preprocess_data_frame_for_causal(raw_frame)
    names = list(raw_frame.columns)
    result = pd.DataFrame(np.nan, index=names, columns=names, dtype=float)
    for position, left in enumerate(names):
        for right in names[position + 1:]:
            score, _metric, _used = pair_association(raw_frame, encoded, left, right)
            if score is not None:
                result.at[left, right] = result.at[right, left] = score
    return result


def _strength_to_status(strength: float | None, strong_threshold: float, weak_threshold: float) -> str:
    if strength is None:
        return "weak"
    if strength >= strong_threshold:
        return "supported"
    if strength >= weak_threshold:
        return "weak"
    return "rejected"


def _status_weight(status: str) -> float:
    normalized = str(status).lower()
    if normalized == "supported":
        return 1.0
    if normalized == "weak":
        return 0.55
    if normalized == "conflict":
        return 0.25
    return 0.0


def _clamp_unit(value: float) -> float:
    return float(max(0.0, min(1.0, value)))


def verify_proposed_edges(
    data_frame: pd.DataFrame,
    proposed_edges: list[dict],
    temporal_hints: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> list[dict]:
    verified_edges: list[dict] = []
    temporal_hints = temporal_hints or {}

    # The association checks need numbers. Encode text columns here, the way the
    # estimators do, so no caller can hand over a raw upload and have every edge
    # that touches a text column rejected. Coverage is measured on the data as
    # supplied, before encoding fills in missing values.
    encoded_frame = preprocess_data_frame_for_causal(data_frame)

    for item in proposed_edges:
        source = str(item.get("source", "")).strip()
        target = str(item.get("target", "")).strip()
        directed = bool(item.get("directed", True))
        reason = str(item.get("reason", "")).strip()

        if not source or not target or source == target:
            continue

        verifier_breakdown = [
            {
                "name": "llm_prior",
                "status": "supported",
                "score": 1.0,
                "weight": 0.15,
                "details": reason or "LLM-proposed edge",
            }
        ]
        evidence = [
            {
                "evidence_type": "llm",
                "status": "supported",
                "details": {"reason": reason or "LLM-proposed edge"},
            }
        ]

        support_score, support_metric, _ = pair_association(data_frame, encoded_frame, source, target)
        support_status = _strength_to_status(support_score, strong_threshold=0.2, weak_threshold=0.1)
        verifier_breakdown.append(
            {
                "name": "marginal_correlation",
                "status": "conflict" if support_status == "rejected" else support_status,
                "score": support_score,
                "weight": 0.35,
                "metric": support_metric,
                "details": ASSOCIATION_DETAILS[support_metric],
            }
        )
        evidence.append(
            {
                "evidence_type": "score_search",
                "status": "rejected" if support_status == "rejected" else support_status,
                "score": support_score,
                "details": {
                    "metric": support_metric,
                    "note": "Pairwise association check.",
                },
            }
        )

        control_names = [name for name in encoded_frame.columns if name not in {source, target}][:4]
        partial_score, _partial_metric, controls_used = pair_association(
            data_frame, encoded_frame, source, target, control_names
        )
        partial_status = _strength_to_status(partial_score, strong_threshold=0.12, weak_threshold=0.05)
        verifier_breakdown.append(
            {
                "name": "partial_correlation",
                "status": "conflict" if partial_status == "rejected" else partial_status,
                "score": partial_score,
                "weight": 0.25,
                "controls": controls_used,
                "details": (
                    "Association left after controlling for " + ", ".join(controls_used) + "."
                    if controls_used
                    else "No other variable could be controlled for; this repeats the check above."
                ),
            }
        )
        evidence.append(
            {
                "evidence_type": "ci_test",
                "status": "rejected" if partial_status == "rejected" else partial_status,
                "score": partial_score,
                "details": {
                    "metric": "partial_association",
                    "controls": controls_used,
                    "note": "Approximate conditional independence screen.",
                },
            }
        )

        coverage_score = _safe_pair_coverage(data_frame, source, target)
        coverage_status = _strength_to_status(coverage_score, strong_threshold=0.8, weak_threshold=0.5)
        verifier_breakdown.append(
            {
                "name": "pair_coverage",
                "status": coverage_status,
                "score": coverage_score,
                "weight": 0.15,
                "details": "Fraction of rows where both variables are observed.",
            }
        )
        evidence.append(
            {
                "evidence_type": "score_search",
                "status": coverage_status,
                "score": coverage_score,
                "details": {
                    "metric": "pair_coverage",
                },
            }
        )

        temporal_hint = temporal_hints.get((source, target))
        if temporal_hint is not None:
            temporal_status = _strength_to_status(
                float(temporal_hint.get("strength", 0.0) or 0.0),
                strong_threshold=0.2,
                weak_threshold=0.08,
            )
            verifier_breakdown.append(
                {
                    "name": "temporal_precedence",
                    "status": temporal_status,
                    "score": temporal_hint.get("strength"),
                    "weight": 0.25,
                    "details": temporal_hint.get("details") or "Lagged precedence check.",
                }
            )
            evidence.append(
                {
                    "evidence_type": "temporal_prior",
                    "status": temporal_status,
                    "score": temporal_hint.get("strength"),
                    "details": {
                        "lag": temporal_hint.get("best_lag"),
                        "note": temporal_hint.get("details") or "Temporal precedence evidence.",
                    },
                }
            )

        total_weight = 0.0
        weighted_score = 0.0
        has_rejection = False
        for item_breakdown in verifier_breakdown:
            weight = float(item_breakdown.get("weight", 0.0) or 0.0)
            total_weight += weight
            weighted_score += weight * _status_weight(item_breakdown.get("status", "weak"))
            if item_breakdown.get("status") in {"rejected", "conflict"}:
                has_rejection = True

        confidence = _clamp_unit(weighted_score / total_weight) if total_weight else 0.0
        if confidence >= 0.72 and not has_rejection:
            verification_status = "supported"
            recommended_action = "accept"
        elif confidence >= 0.48:
            verification_status = "weak" if not has_rejection else "conflict"
            recommended_action = "review"
        else:
            verification_status = "rejected" if not has_rejection else "conflict"
            recommended_action = "reject"

        verified_edges.append(
            {
                "source": source,
                "target": target,
                "directed": directed,
                "reason": reason,
                "verification_status": verification_status,
                "verification_score": support_score,
                "confidence": confidence,
                "recommended_action": recommended_action,
                "verifier_breakdown": verifier_breakdown,
                "evidence": evidence,
            }
        )

    return verified_edges


def summarize_graph_copilot(verified_edges: list[dict[str, Any]]) -> dict[str, Any]:
    status_counts = {"supported": 0, "weak": 0, "conflict": 0, "rejected": 0}
    accept_count = 0
    review_count = 0
    mean_confidence = 0.0
    for edge in verified_edges:
        status = str(edge.get("verification_status", "weak"))
        status_counts[status] = status_counts.get(status, 0) + 1
        if edge.get("recommended_action") == "accept":
            accept_count += 1
        elif edge.get("recommended_action") == "review":
            review_count += 1
        mean_confidence += float(edge.get("confidence", 0.0) or 0.0)

    edge_count = len(verified_edges)
    mean_confidence = mean_confidence / edge_count if edge_count else 0.0
    return {
        "edge_count": edge_count,
        "accept_count": accept_count,
        "review_count": review_count,
        "status_counts": status_counts,
        "mean_confidence": round(mean_confidence, 4),
    }


def derive_graph_hypotheses(variable_names: list[str], verified_edges: list[dict]) -> dict[str, list[str]]:
    outgoing_counts: dict[str, int] = {name: 0 for name in variable_names}
    incoming_counts: dict[str, int] = {name: 0 for name in variable_names}

    for edge in verified_edges:
        if edge.get("verification_status") in {"supported", "weak"}:
            source = edge["source"]
            target = edge["target"]
            if source in outgoing_counts:
                outgoing_counts[source] += 1
            if target in incoming_counts:
                incoming_counts[target] += 1

    confounders = [
        name
        for name in variable_names
        if outgoing_counts.get(name, 0) >= 2 and incoming_counts.get(name, 0) >= 1
    ]
    iv_candidates = [
        name
        for name in variable_names
        if outgoing_counts.get(name, 0) >= 1 and incoming_counts.get(name, 0) == 0
    ]

    conflict_edges = [
        edge
        for edge in verified_edges
        if edge.get("verification_status") in {"conflict", "rejected"}
    ]
    missing_confounders = []
    if conflict_edges:
        missing_confounders.append(
            "Several LLM-proposed edges conflict with data evidence; latent confounding may exist."
        )

    return {
        "confounder_candidates": confounders[:8],
        "iv_candidates": iv_candidates[:8],
        "missing_confounder_hypotheses": missing_confounders,
    }


def edge_status_from_evidence(evidences: list[dict]) -> str:
    statuses = [str(item.get("status", "")).lower() for item in evidences]
    if any(status in {"conflict", "rejected"} for status in statuses):
        return "conflict"
    if any(status == "weak" for status in statuses):
        return "weak"
    return "supported"


def _extract_estimate_value(result: Any) -> float | None:
    if result is None:
        return None

    for attribute in ("new_effect", "estimated_effect", "effect_estimate", "value"):
        value = getattr(result, attribute, None)
        if value is None:
            continue
        try:
            return float(value)
        except Exception:
            continue

    return None


def _format_refutation_result(result: Any, baseline_value: float | None = None) -> dict[str, Any]:
    # Some refuters (e.g. dummy_outcome) return a list of refutation objects;
    # unwrap it so the summary is readable text instead of a Python list repr.
    if isinstance(result, (list, tuple)):
        result = result[0] if result else None

    if result is None:
        return {"status": "unavailable", "summary": "No refutation output."}

    p_value = getattr(result, "p_value", None)
    if p_value is not None:
        try:
            p_value = float(p_value)
        except Exception:
            p_value = None

    estimated_effect = _extract_estimate_value(result)
    delta = None
    if estimated_effect is not None and baseline_value is not None:
        delta = float(abs(estimated_effect - baseline_value))

    return {
        "status": "ok",
        "summary": str(result),
        "p_value": p_value,
        "estimated_effect": estimated_effect,
        "delta": delta,
    }


@suppress_numeric_estimation_warnings
def run_estimator_comparison(
    model: Any,
    identified_estimand: Any,
    method_names: list[str],
    treatment_name: str = "",
    treatment_values: int | None = None,
) -> list[dict[str, Any]]:
    """Run each estimator. Each result says whether it ran (ok), failed (error) or does not
    fit the treatment at all (not_applicable), which is not a failed check."""
    results = []
    for method_name in method_names:
        if "propensity_score" in method_name and treatment_values is not None and treatment_values != 2:
            results.append(
                {
                    "method_name": method_name,
                    "estimated_effect": None,
                    "error": "",
                    "status": "not_applicable",
                    "note": (
                        f"Propensity methods compare two groups, and {treatment_name or 'the treatment'} "
                        f"takes {treatment_values} values. Use Reviewed comparison to compare two of them."
                    ),
                }
            )
            continue
        try:
            estimate = model.estimate_effect(identified_estimand, method_name=method_name)
            value = getattr(estimate, "value", None)
            if value is None:
                value = getattr(estimate, "estimate", None)
            if value is None or np.ndim(value) != 0 or not np.isfinite(float(value)):
                raise ValueError("The method did not return a finite number.")
            results.append(
                {
                    "method_name": method_name,
                    "estimated_effect": float(value),
                    "error": "",
                    "status": "ok",
                    "note": "",
                }
            )
        except Exception as exc:
            results.append(
                {
                    "method_name": method_name,
                    "estimated_effect": None,
                    "error": str(exc),
                    "status": "error",
                    "note": "",
                }
            )
    return results


def select_baseline(estimator_comparison: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first estimator, in the order asked for, that ran and returned a finite number.

    A method that does not fit the treatment has no error message either, so the absence of
    one does not show that a method worked.
    """
    for item in estimator_comparison:
        value = item.get("estimated_effect")
        if item.get("status") == "ok" and value is not None and np.isfinite(value):
            return item
    return None


def _strongest_confounder(
    data_frame: pd.DataFrame | None, names: list[str], treatment_name: str, outcome_name: str
) -> str:
    """The adjustment variable most strongly associated with both treatment and outcome."""
    if data_frame is None or not {treatment_name, outcome_name} <= set(data_frame.columns):
        return names[0]

    def strength(name: str) -> float:
        if name not in data_frame.columns or data_frame[name].nunique() < 2:
            return -1.0
        product = data_frame[name].corr(data_frame[treatment_name]) * data_frame[name].corr(data_frame[outcome_name])
        return float(abs(product)) if np.isfinite(product) else -1.0

    return max(names, key=strength)


def judge_refutations(
    refutations: dict[str, dict[str, Any]],
    baseline_estimate: float | None,
    standard_error: float | None,
    unit_standard_error: float | None,
) -> None:
    """Add to each refutation what it should show and whether it did (``passed``).

    The standard error is that of the linear regression on the same rows. For another baseline,
    such as matching, it serves as a yardstick for the size of a difference.

    That a refuter ran says nothing about the estimate. A placebo treatment and a random
    outcome should have no effect; an added random variable and a smaller sample should leave
    the estimate where it is. "No effect" and "where it is" mean within one standard error, or
    within 15% of the estimate if that is more. The random outcome has a standard deviation of
    1 whatever the outcome's own scale, so its margin is the standard error for such an outcome.
    """
    def usable(value):
        return value is not None and np.isfinite(value)

    share = ESTIMATOR_AGREEMENT_LIMIT * abs(baseline_estimate) if usable(baseline_estimate) else 0.0
    margin = max(standard_error if usable(standard_error) else 0.0, share, 1e-9)
    rules = {
        "placebo_treatment": (0.0, margin, "A shuffled treatment should have no effect"),
        "dummy_outcome": (
            0.0, unit_standard_error if usable(unit_standard_error) else None,
            "The treatment should have no effect on a random outcome",
        ),
        "random_common_cause": (baseline_estimate, margin, "Adjusting for a random variable should not move the estimate"),
        "data_subsample": (baseline_estimate, margin, "80% of the rows should give about the same estimate"),
    }
    for name, item in refutations.items():
        expected, allowed, rule = rules.get(name, (None, None, ""))
        effect = item.get("estimated_effect")
        item["passed"] = None
        item["expectation"] = rule
        if item.get("status") != "ok" or not usable(effect) or not usable(expected) or allowed is None:
            item["verdict"] = "Could not be judged." if rule else ""
            continue
        allowed = max(allowed, 1e-9)
        distance = abs(effect - expected)
        item["passed"] = bool(distance <= allowed)
        item["allowed_difference"] = float(allowed)
        item["verdict"] = (
            f"{rule}: expected about {expected:.4g}, found {effect:.4g} "
            f"({'within' if item['passed'] else 'outside'} the allowed {allowed:.2g})."
        )


@suppress_numeric_estimation_warnings
def run_refutations_and_sensitivity(
    model: Any,
    identified_estimand: Any,
    baseline_estimate: Any,
    data_frame: pd.DataFrame | None = None,
    treatment_name: str = "",
    outcome_name: str = "",
    baseline_method: str = LINEAR_REGRESSION,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    baseline_value = _extract_estimate_value(baseline_estimate)
    refutations: dict[str, dict[str, Any]] = {}
    refuter_map = {
        # Shuffled, so the placebo keeps the scale of the treatment. DoWhy's default draws a
        # standard normal variable, whose effect per unit cannot be compared with the estimate.
        "placebo_treatment": ("placebo_treatment_refuter", {"placebo_type": "permute"}),
        "dummy_outcome": ("dummy_outcome_refuter", {}),
        "random_common_cause": ("random_common_cause", {}),
        "data_subsample": (
            "data_subset_refuter",
            {
                "subset_fraction": 0.8,
                "num_simulations": 5,
            },
        ),
    }

    for key, (method_name, kwargs) in refuter_map.items():
        try:
            output = model.refute_estimate(
                identified_estimand,
                baseline_estimate,
                method_name=method_name,
                **kwargs,
            )
            refutations[key] = _format_refutation_result(output, baseline_value)
        except Exception as exc:
            refutations[key] = {
                "status": "error",
                "summary": str(exc),
                "p_value": None,
                "estimated_effect": None,
                "delta": None,
            }

    # Partial-R2 (Cinelli-Hazlett) sensitivity needs an observed covariate to
    # benchmark the hypothetical unobserved confounder against; without one the
    # DoWhy call crashes on unset strength parameters. Use the strongest
    # available backdoor variable, and back off to weaker assumed fractions when
    # the benchmark implies an impossible partial R2 (>= 1).
    sensitivity: dict[str, dict[str, Any]] = {}
    backdoor_variables = adjustment_variables(identified_estimand)
    other_causes = outcome_causes_beside(model)

    problem = ""
    if baseline_method != LINEAR_REGRESSION:
        problem = f"Partial-R2 sensitivity is defined for a linear regression, and the baseline is {baseline_method}."
    elif not backdoor_variables:
        problem = (
            "Partial-R2 sensitivity needs at least one observed adjustment variable "
            "to benchmark against; this graph has none."
        )
    elif other_causes:
        problem = (
            "DoWhy's partial-R2 routine does not support a graph with further causes of the outcome "
            f"({', '.join(other_causes)}). The confounder sweep answers the same question with the model of the baseline."
        )
    if problem:
        sensitivity["partial_r2"] = {
            "status": "unavailable",
            "summary": problem,
            "p_value": None,
            "estimated_effect": None,
            "delta": None,
        }
        return refutations, sensitivity

    benchmark = _strongest_confounder(data_frame, backdoor_variables, treatment_name, outcome_name)
    last_error: Exception | None = None
    for fractions in ([0.1, 0.2, 0.3], [0.02, 0.05, 0.1], [0.002, 0.005, 0.01]):
        try:
            output = model.refute_estimate(
                identified_estimand,
                baseline_estimate,
                method_name="add_unobserved_common_cause",
                simulation_method="linear-partial-R2",
                benchmark_common_causes=[benchmark],
                effect_fraction_on_treatment=fractions,
            )
            sensitivity["partial_r2"] = _format_refutation_result(output, baseline_value)
            last_error = None
            break
        except Exception as exc:
            last_error = exc

    if last_error is not None:
        sensitivity["partial_r2"] = {
            "status": "error",
            "summary": str(last_error),
            "p_value": None,
            "estimated_effect": None,
            "delta": None,
        }

    return refutations, sensitivity


@suppress_numeric_estimation_warnings
def compute_confounder_sensitivity_sweep(
    data_frame: pd.DataFrame,
    treatment_name: str,
    outcome_name: str,
    adjustment_set: list[str],
    baseline_estimate: float | None,
    strengths: tuple[float, ...] = (0.1, 0.2, 0.3, 0.4, 0.5),
    effect_modifiers: list[str] | None = None,
    baseline_method: str = LINEAR_REGRESSION,
) -> dict[str, Any]:
    """Omitted-variable-bias sensitivity sweep (Cinelli & Hazlett, 2020).

    For a hypothetical unobserved confounder that explains a share ``s`` of the
    residual variance of BOTH the treatment and the outcome (equal partial R2),
    the maximal bias of the adjusted estimate is

        |bias| = se(tau) * s * sqrt(df / (1 - s))

    which needs only the standard error and residual degrees of freedom of the
    adjusted regression of the outcome on the treatment and adjustment set.
    The robustness value ``rv`` is the confounder strength at which the bias
    equals the estimate itself (would bring it to zero). Unlike a fixed formula,
    this is a genuine analysis: it is scale-free and reproduces DoWhy's
    linear-partial-R2 robustness value when that runs.

    Estimate, standard error, curve and robustness value all come from one regression: the one
    behind the baseline estimate. It includes the treatment, the adjustment set and, as DoWhy
    does, the products of the treatment with the other causes of the outcome. These are centred,
    so that the coefficient of the treatment is the average effect. The bias formula belongs to a
    regression coefficient; for an estimate from matching or weighting there is no curve.
    """
    result: dict[str, Any] = {
        "points": [], "robustness_value": None, "t_value": None, "note": "", "model": None,
        # Of the treatment coefficient, and what it would be for an outcome with residual SD 1.
        "standard_error": None, "unit_standard_error": None,
    }
    if baseline_estimate is None:
        result["note"] = "No baseline estimate; sensitivity sweep not computed."
        return result

    try:
        import statsmodels.api as sm

        adjusted = [name for name in adjustment_set if name in data_frame.columns]
        modifiers = [
            name for name in effect_modifiers or []
            if name in data_frame.columns and name not in {treatment_name, outcome_name, *adjusted}
        ]
        columns = [treatment_name, *adjusted]
        frame = data_frame[[*columns, *modifiers, outcome_name]].apply(pd.to_numeric, errors="coerce").dropna()
        if len(frame.index) <= len(columns) + len(modifiers) + 2:
            result["note"] = "Too few complete rows to fit the adjusted regression."
            return result
        design = frame[columns].astype(float).copy()
        for name in modifiers:
            design[f"{treatment_name} x {name}"] = frame[treatment_name] * (frame[name] - frame[name].mean())
        fit = sm.OLS(frame[outcome_name], sm.add_constant(design)).fit()
        coefficient = float(fit.params[treatment_name])
        standard_error = float(fit.bse[treatment_name])
        degrees_of_freedom = float(fit.df_resid)
        t_value = float(fit.tvalues[treatment_name])
        residual_deviation = float(np.sqrt(fit.mse_resid))
    except Exception as exc:
        result["note"] = f"Sensitivity sweep unavailable: {exc}"
        return result

    if not np.isfinite(standard_error) or standard_error <= 0 or degrees_of_freedom <= 0:
        result["note"] = "Degenerate regression (zero standard error); sweep not computed."
        return result

    result["standard_error"] = standard_error
    if np.isfinite(residual_deviation) and residual_deviation > 0:
        result["unit_standard_error"] = standard_error / residual_deviation

    if baseline_method != LINEAR_REGRESSION:
        result["note"] = (
            f"This analysis is defined for the coefficient of a linear regression, and the baseline estimate comes from "
            f"{baseline_method}. To see it, ask for {LINEAR_REGRESSION} first."
        )
        return result
    if abs(coefficient - baseline_estimate) > max(0.01 * abs(baseline_estimate), 0.01 * standard_error):
        result["note"] = (
            f"The regression gives {coefficient:.4g} and the baseline estimate is {baseline_estimate:.4g}. A curve "
            "for one of them would not describe the other."
        )
        return result

    result["model"] = {
        "method_name": LINEAR_REGRESSION,
        "outcome": outcome_name,
        "treatment": treatment_name,
        "adjusted_for": adjusted,
        "effect_varies_with": modifiers,
        "estimate": coefficient,
        "standard_error": standard_error,
        "degrees_of_freedom": degrees_of_freedom,
        "rows": int(len(frame.index)),
    }
    sign = 1.0 if coefficient >= 0 else -1.0
    for strength in strengths:
        bias = standard_error * strength * float(np.sqrt(degrees_of_freedom / (1.0 - strength)))
        result["points"].append(
            {
                "confounder_strength": float(strength),
                "adjusted_effect": float(coefficient - sign * bias),
                "bias": float(bias),
            }
        )

    f_squared = (t_value ** 2) / degrees_of_freedom
    # The same function the checks of a reviewed comparison use. Written out as a difference, the
    # formula loses all its digits for an almost exact fit and reported 0% instead of 100%.
    result["robustness_value"] = _robustness_value(f_squared)
    result["t_value"] = t_value
    result["note"] = (
        f"Linear regression of {outcome_name} on {treatment_name}"
        + (f", adjusted for {', '.join(adjusted)}" if adjusted else ", adjusted for nothing")
        + (f", with an effect that may vary with {', '.join(modifiers)}" if modifiers else "")
        + f": {coefficient:.4g}, standard error {standard_error:.2g}. Bias bound for an unobserved confounder explaining "
        "the given share of residual variance of both treatment and outcome (Cinelli & Hazlett 2020)."
    )
    return result


# Estimators that differ by more than this share of the largest estimate are reported as
# disagreeing. A judgement call, stated in the diagnostic itself.
ESTIMATOR_AGREEMENT_LIMIT = 0.15


def summarize_robustness(
    estimator_comparison: list[dict[str, Any]],
    refutations: dict[str, dict[str, Any]],
    sensitivity: dict[str, dict[str, Any]],
    baseline_estimate: float | None,
    sensitivity_points: list[dict[str, Any]] | None = None,
    standard_error: float | None = None,
    baseline_method: str = LINEAR_REGRESSION,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float | None]:
    """Diagnostics and a composite score of what the checks found, not of how many ran.

    The score is the mean of up to three shares: how closely the estimators agree, how many
    refuters found what they should, and at how many of the assumed confounder strengths the
    estimate keeps its sign. Without a sensitivity curve for the baseline the third is left out,
    and without a baseline estimate there is no score.
    """
    valid_estimates = [
        float(item["estimated_effect"])
        for item in estimator_comparison
        if item.get("estimated_effect") is not None and not item.get("error")
    ]

    diagnostics: list[dict[str, Any]] = []
    estimator_spread = None
    relative_spread = None
    attempted = [item for item in estimator_comparison if item.get("status") != "not_applicable"]
    if len(valid_estimates) >= 2:
        within_error = False
        estimator_spread = float(max(valid_estimates) - min(valid_estimates))
        largest = max(abs(value) for value in valid_estimates)
        # Relative to the size of the effect: 0.05 apart is nothing for an effect of 2 and
        # everything for an effect of 0.1.
        relative_spread = estimator_spread / largest if largest > 0 else 0.0
        # Near zero, a share of the estimate is a tiny number that any two methods exceed. A gap
        # of less than one standard error is not a disagreement.
        within_error = bool(standard_error and estimator_spread <= standard_error)
        agree = within_error or relative_spread <= ESTIMATOR_AGREEMENT_LIMIT
        diagnostics.append(
            {
                "label": "Estimator spread",
                "value": round(estimator_spread, 4),
                "relative": round(relative_spread, 4),
                "status": "good" if agree else "watch",
                "details": (
                    f"The estimators agree within {relative_spread:.0%} of the largest estimate."
                    if relative_spread <= ESTIMATOR_AGREEMENT_LIMIT
                    else (
                        f"The estimators lie {estimator_spread:.3g} apart, less than one standard error "
                        f"({standard_error:.3g})."
                    )
                    if within_error
                    else (
                        f"The estimators disagree by {relative_spread:.0%} of the largest estimate "
                        f"(more than {ESTIMATOR_AGREEMENT_LIMIT:.0%}), so the choice of method is "
                        "moving the answer. Check overlap and balance, and report the range."
                    )
                ),
            }
        )
    elif len(valid_estimates) == 1:
        diagnostics.append(
            {
                "label": "Estimator spread",
                "value": "not assessed",
                "status": "watch",
                "details": (
                    "Only one estimator produced an estimate"
                    + (" and no other method fits this treatment" if len(attempted) <= 1 else "")
                    + ", so agreement between methods could not be checked."
                ),
            }
        )

    if baseline_estimate is not None and standard_error and baseline_method != LINEAR_REGRESSION:
        diagnostics.append(
            {
                "label": "Estimate against its standard error",
                "value": "not assessed",
                "status": "watch",
                "details": (
                    f"{baseline_method} comes without a standard error here. Reviewed comparison reports an interval "
                    "for the methods that have one."
                ),
            }
        )
    elif baseline_estimate is not None and standard_error:
        distance = abs(baseline_estimate) / standard_error
        clear = distance >= 2.0
        diagnostics.append(
            {
                "label": "Estimate against its standard error",
                "value": round(float(distance), 2),
                "status": "good" if clear else "watch",
                "details": (
                    f"The estimate is {distance:.1f} standard errors away from zero."
                    if clear
                    else (
                        f"The estimate is only {distance:.1f} standard errors away from zero, so these data do "
                        "not distinguish it from no effect. Passing the other checks does not change that."
                    )
                ),
            }
        )

    judged = {name: item for name, item in refutations.items() if item.get("passed") is not None}
    passed = [name for name, item in judged.items() if item["passed"]]
    failed = [name for name in judged if name not in passed]
    diagnostics.append(
        {
            "label": "Refuters passed",
            "value": f"{len(passed)} of {len(refutations)}",
            "status": "good" if refutations and len(passed) == len(refutations) else "watch",
            "details": (
                "Every refuter found what it should if the estimate is not an artefact of the procedure. "
                "None of them can detect a missing confounder."
                if refutations and len(passed) == len(refutations)
                else " ".join(
                    part for part in (
                        "Did not find what they should: " + ", ".join(name.replace("_", " ") for name in failed) + "."
                        if failed else "",
                        f"{len(refutations) - len(judged)} could not be run or judged."
                        if len(judged) < len(refutations) else "",
                    ) if part
                ) or "No refuter was run."
            ),
        }
    )
    sensitivity_points = list(sensitivity_points or [])
    kept = None
    if sensitivity_points and baseline_estimate:
        kept = sum(1 for point in sensitivity_points if point["adjusted_effect"] * baseline_estimate > 0)
        weakest = next(
            (point["confounder_strength"] for point in sensitivity_points
             if point["adjusted_effect"] * baseline_estimate <= 0), None,
        )
        diagnostics.append(
            {
                "label": "Sign kept under a hidden confounder",
                "value": f"{kept} of {len(sensitivity_points)}",
                "status": "good" if kept else "watch",
                "details": (
                    "The estimate keeps its sign at every assumed strength of an unobserved confounder."
                    if weakest is None
                    else (
                        f"An unobserved confounder that explains {weakest:.0%} of the remaining variance of both "
                        "treatment and outcome could bring the estimate to zero or reverse it."
                    )
                ),
            }
        )

    # The sweep is computed by compute_confounder_sensitivity_sweep from the
    # adjusted regression; it is never synthesized from a fixed formula here.
    score_parts = []
    if relative_spread is not None:
        score_parts.append(1.0 if within_error else _clamp_unit(1.0 - relative_spread))
    if refutations:
        score_parts.append(len(passed) / len(refutations))
    if kept is not None:
        score_parts.append(kept / len(sensitivity_points))
    robustness_score = round(sum(score_parts) / len(score_parts), 4) if score_parts else None
    if baseline_estimate is None:
        robustness_score = None

    return diagnostics, sensitivity_points, robustness_score


# Overlap is called weak when more than this share of the observations lies outside the range
# of propensities both groups reach, or more than OVERLAP_EXTREME_SHARE of them is almost
# certain to be in one group. The first limit is the one Reviewed comparison uses.
OVERLAP_OUTSIDE_SHARE = 0.10
OVERLAP_EXTREME_SHARE = 0.01
# For a numeric treatment: the least share of its variance that must be left once the
# adjustment variables are known.
OVERLAP_MIN_VARIATION = 0.05


def assess_overlap(data_frame: pd.DataFrame, treatment_name: str, adjustment_set: list[str]) -> dict[str, Any]:
    """Whether comparable observations with other treatment values exist (status ok, warning,
    none or not_assessed), given the variables that are adjusted for.

    Categories, two or more: for each one a propensity model for being in it, and the share of
    observations outside the range both sides reach. A numeric treatment: how much it still
    varies once the adjustment variables are known.
    """
    kinds = data_frame.attrs.get("column_kinds", {})

    def result(status: str, warnings_found=(), note: str = "") -> dict[str, Any]:
        return {"status": status, "warnings": list(warnings_found), "note": note}

    treatment = pd.to_numeric(data_frame[treatment_name], errors="coerce")
    frame = data_frame[treatment.notna()]
    treatment = treatment.dropna().astype(float)
    if treatment.empty:
        return result("none", ["The treatment has no usable values."])
    if treatment.nunique() < 2 or float(treatment.std()) < 1e-12:
        return result("none", [f"{treatment_name} takes only one value, so there is nothing to compare."])

    names = [name for name in adjustment_set if name in frame.columns and name != treatment_name]
    blocks, used, skipped = [], [], []
    for name in names:
        values = frame[name]
        if kinds.get(name) == "category" and values.nunique() > 2:
            if values.nunique() > CATEGORY_LEVEL_LIMIT:
                skipped.append(name)
                continue
            blocks.append(pd.get_dummies(values, drop_first=True).to_numpy(dtype=float))
        else:
            blocks.append(values.to_numpy(dtype=float).reshape(-1, 1))
        used.append(name)
    left_out = f" {', '.join(skipped)} could not be included (too many categories)." if skipped else ""
    if not used:
        if skipped:
            return result("not_assessed", note=f"Overlap was not assessed.{left_out}")
        return result("ok", note="No variable is adjusted for, so overlap is not at issue.")
    covariates = np.column_stack(blocks)
    if len(treatment) < covariates.shape[1] + 10:
        return result("not_assessed", note=f"Too few rows ({len(treatment)}) to assess overlap.")

    levels = sorted(treatment.unique())
    if len(levels) > 2 and kinds.get(treatment_name) != "category":
        design = np.column_stack([np.ones(len(treatment)), covariates])
        fitted = design @ np.linalg.lstsq(design, treatment.to_numpy(), rcond=None)[0]
        left = float(np.mean((treatment.to_numpy() - fitted) ** 2) / np.var(treatment.to_numpy()))
        text = f"{left:.1%} of the variance of {treatment_name} is left once {', '.join(used)} are known"
        if left < OVERLAP_MIN_VARIATION:
            return result("warning", [
                f"Only {text} (less than {OVERLAP_MIN_VARIATION:.0%}), so the estimate rests on very little "
                "independent variation of the treatment."
            ], left_out.strip())
        return result("ok", note=(
            f"{text}. For a numeric treatment this is the only thing checked; whether every value of it occurs "
            f"among comparable observations is not.{left_out}"
        ))
    if len(levels) > CATEGORY_LEVEL_LIMIT:
        return result("not_assessed", note=f"{treatment_name} has {len(levels)} categories, too many to assess overlap.")

    found, outside_shares = [], []
    groups = levels[1:] if len(levels) == 2 else levels
    for level in groups:
        member = (treatment == level).to_numpy()
        label = "" if len(levels) == 2 else f" for the category coded {level:g}"
        try:
            chance = propensity(member.astype(float), covariates)
        except AnalysisError as exc:
            return result("not_assessed", note=f"Overlap was not assessed: {exc}")
        low = max(chance[member].min(), chance[~member].min())
        high = min(chance[member].max(), chance[~member].max())
        if low > high:
            return result("none", [
                f"No overlap{label}: every observation in one group is unlike all observations in the other, "
                f"judged by {', '.join(used)}."
            ])
        outside = float(np.mean((chance < low) | (chance > high)))
        extreme = float(np.mean((chance < 0.01) | (chance > 0.99)))
        outside_shares.append(outside)
        if outside > OVERLAP_OUTSIDE_SHARE:
            found.append(
                f"{outside:.0%} of the observations{label} have no comparable observation in the other group "
                f"(propensity outside the common range)."
            )
        if extreme > OVERLAP_EXTREME_SHARE:
            found.append(
                f"{extreme:.0%} of the observations are almost certain to be in one group{label} "
                "(propensity below 0.01 or above 0.99)."
            )
    if found:
        return result("warning", found, left_out.strip())
    return result("ok", note=(
        f"At most {max(outside_shares):.0%} of the observations lie outside the range of propensities both groups "
        f"reach, given {', '.join(used)}.{left_out}"
    ))


PATH_LENGTH_LIMIT = 6
PATHS_EXAMINED_LIMIT = 500
PATHS_LISTED_LIMIT = 10


def _format_path(directed_graph: nx.DiGraph, path: list[str]) -> str:
    """Write a path with the arrows the graph actually has, e.g. 'T <- C -> Y'."""
    parts = [str(path[0])]
    for left, right in zip(path, path[1:]):
        parts.append("->" if directed_graph.has_edge(left, right) else "<-")
        parts.append(str(right))
    return " ".join(parts)


def _path_is_blocked(directed_graph: nx.DiGraph, path: list[str], adjusted: set[str]) -> bool:
    """d-separation along one path. A chain or fork node blocks the path when it is adjusted
    for. A collider blocks it unless the collider, or one of its descendants, is adjusted for."""
    for previous, node, following in zip(path, path[1:], path[2:]):
        if directed_graph.has_edge(previous, node) and directed_graph.has_edge(following, node):
            if node not in adjusted and not (nx.descendants(directed_graph, node) & adjusted):
                return True
        elif node in adjusted:
            return True
    return False


def classify_paths(
    directed_graph: nx.DiGraph, treatment_name: str, outcome_name: str, adjustment_set: list[str]
) -> dict[str, Any]:
    """Sort the paths between treatment and outcome into the ones that carry the causal
    effect and the non-causal ones, and say whether the adjustment set blocks the latter.

    A causal path follows the arrows from treatment to outcome. Every other path is
    non-causal: a backdoor path if it starts with an arrow into the treatment, otherwise
    a path through a collider. Non-causal paths must be blocked for the estimate to be
    the causal effect.
    """
    empty = {"causal_paths": [], "open_paths": [], "blocked_paths": [], "valid": False,
             "post_treatment": [], "minimal_set": None}
    if treatment_name not in directed_graph or outcome_name not in directed_graph:
        return empty

    adjusted = set(adjustment_set) & set(directed_graph.nodes)
    causal: list[str] = []
    open_paths: list[str] = []
    blocked: list[str] = []
    skeleton = directed_graph.to_undirected(as_view=True)
    candidates = itertools.islice(
        nx.all_simple_paths(skeleton, treatment_name, outcome_name, cutoff=PATH_LENGTH_LIMIT),
        PATHS_EXAMINED_LIMIT,
    )
    for path in candidates:
        text = _format_path(directed_graph, path)
        if all(directed_graph.has_edge(left, right) for left, right in zip(path, path[1:])):
            causal.append(text)
        elif _path_is_blocked(directed_graph, path, adjusted):
            blocked.append(text)
        else:
            open_paths.append(text)

    # The listing above is capped. The verdict is not: it comes from d-separation in the
    # graph without the treatment's outgoing edges, which covers every backdoor path, plus
    # a direct look at whether a variable caused by the treatment is being adjusted for.
    treatment_descendants = nx.descendants(directed_graph, treatment_name)
    post_treatment = sorted(adjusted & treatment_descendants)
    backdoor_graph = directed_graph.copy()
    backdoor_graph.remove_edges_from(list(backdoor_graph.out_edges(treatment_name)))
    separator = adjusted - {treatment_name, outcome_name}
    backdoor_blocked = bool(nx.is_d_separator(backdoor_graph, {treatment_name}, {outcome_name}, separator))

    # One smallest set that would do, drawn only from variables the treatment does not cause.
    allowed = set(directed_graph.nodes) - treatment_descendants - {treatment_name, outcome_name}
    found = nx.find_minimal_d_separator(backdoor_graph, treatment_name, outcome_name, restricted=allowed)

    def shortest_first(items: list[str]) -> list[str]:
        return sorted(items, key=lambda text: (len(text), text))[:PATHS_LISTED_LIMIT]

    return {
        "causal_paths": shortest_first(causal),
        "open_paths": shortest_first(open_paths),
        "blocked_paths": shortest_first(blocked),
        "valid": backdoor_blocked and not post_treatment,
        "post_treatment": post_treatment,
        "minimal_set": sorted(found) if found is not None else None,
    }


def build_admissibility_summary(
    directed_graph: nx.DiGraph,
    identified_estimand: Any,
    treatment_name: str,
    outcome_name: str,
    data_frame: pd.DataFrame,
) -> dict[str, Any]:
    graph_issues: list[str] = []

    dag_valid = nx.is_directed_acyclic_graph(directed_graph)
    if not dag_valid:
        graph_issues.append("Graph contains a directed cycle.")

    adjustment_set = sorted(identified_estimand.get_backdoor_variables() or [])
    if dag_valid:
        paths = classify_paths(directed_graph, treatment_name, outcome_name, adjustment_set)
    else:
        # Blocking is only defined for an acyclic graph.
        paths = {"causal_paths": [], "open_paths": [], "blocked_paths": [], "valid": False,
                 "post_treatment": [], "minimal_set": None}
    open_backdoor_paths = paths["open_paths"]
    blocked_paths = paths["blocked_paths"]
    if paths["post_treatment"]:
        graph_issues.append(
            "The adjustment set contains variables caused by the treatment ("
            + ", ".join(paths["post_treatment"])
            + "). Adjusting for them removes part of the effect or opens a non-causal path."
        )

    treatment_series = pd.to_numeric(data_frame[treatment_name], errors="coerce")
    outcome_series = pd.to_numeric(data_frame[outcome_name], errors="coerce")
    treatment_variation = float(treatment_series.std()) if treatment_series.notna().any() else None
    outcome_variation = float(outcome_series.std()) if outcome_series.notna().any() else None

    if paths["minimal_set"] is not None:
        minimal_adjustment_sets = [paths["minimal_set"]]
    else:
        minimal_adjustment_sets = [adjustment_set] if adjustment_set else []

    if not dag_valid:
        path_status, path_details = "fail", "Paths cannot be assessed while the graph contains a cycle."
    elif paths["valid"]:
        path_status = "pass"
        path_details = (
            "The adjustment set blocks every non-causal path between treatment and outcome."
            if blocked_paths
            else "The graph has no non-causal path between treatment and outcome."
        )
    else:
        path_status = "warn"
        path_details = (
            "A non-causal path between treatment and outcome stays open under the adjustment set, "
            "so the estimate mixes the causal effect with other association."
        )
    checklist = [
        {
            "label": "Graph is a DAG",
            "status": "pass" if dag_valid else "fail",
            "details": "Identification assumes an acyclic causal graph.",
        },
        {
            "label": "Treatment variation",
            "status": "pass" if (treatment_variation or 0.0) > 0 else "fail",
            "details": "Treatment must vary to support estimation.",
        },
        {
            "label": "Outcome variation",
            "status": "pass" if (outcome_variation or 0.0) > 0 else "warn",
            "details": "Low outcome variation weakens the analysis.",
        },
        {
            "label": "Backdoor path review",
            "status": path_status,
            "details": path_details,
        },
    ]

    return {
        "dag_valid": dag_valid,
        "graph_issues": graph_issues,
        "adjustment_valid": paths["valid"],
        "causal_paths": paths["causal_paths"],
        "open_backdoor_paths": open_backdoor_paths,
        "blocked_paths": blocked_paths,
        "sample_size": int(len(data_frame.index)),
        "treatment_variation": treatment_variation,
        "outcome_variation": outcome_variation,
        "minimal_adjustment_sets": minimal_adjustment_sets,
        "admissibility_checklist": checklist,
    }


# Stability compares windows with each other, so an edge needs at least this many windows
# with a measurable lagged association before it gets a strength, stability and status.
TIME_SERIES_MIN_WINDOWS = 2
TIME_SERIES_INSUFFICIENT = "insufficient_evidence"
# A lagged association of at least this size counts as clear, in one window or on average.
TIME_SERIES_CLEAR = 0.2
# Clear in two or more windows, but positive in one and negative in another.
TIME_SERIES_DIRECTION_UNSTABLE = "direction_unstable"
# Strong enough to look like something, but unrelated series give as much often enough.
TIME_SERIES_WITHIN_CHANCE = "within_chance"
TIME_SERIES_CHANCE_LIMIT = 0.05
# A correlation has no meaning for a variable with three or more unordered categories.
TIME_SERIES_NOT_ASSESSED = "not_assessed"
# Rows sharing their time (and entity) with another row: up to this share they are left out,
# beyond it the rows are no series at all.
TIME_SERIES_DUPLICATE_LIMIT = 0.10


def _read_time_column(values: pd.Series):
    """The order values of a time column, what they are, how to show one, and a remark on them.

    pd.to_datetime reads a number as nanoseconds since 1970, which turned the year 2000
    into two microseconds past midnight on 1 January 1970. Numbers are therefore never
    passed to it. Whole numbers from 1800 to 2200 are calendar years; any other numeric
    column is an ordered time index and is shown as it is, not as a date.
    """
    if not pd.api.types.is_bool_dtype(values):
        numbers = read_numbers(values)
        observed = numbers.values.dropna()
        if numbers.is_numeric and len(observed) and bool(np.isfinite(observed).all()):
            whole = bool((observed % 1 == 0).all())
            if whole and bool(observed.between(1800, 2200).all()):
                return numbers.values, "calendar_year", (lambda value: str(int(value))), None
            return numbers.values, "numeric_index", (
                lambda value: str(int(value)) if float(value).is_integer() else repr(float(value))
            ), None
    dates = read_dates(values)
    note = date_note("the time column", dates)
    if dates.order == "mixed":
        raise ValueError(note["message"][0].upper() + note["message"][1:])
    return dates.values, "timestamp", (lambda value: value.isoformat()), note


def _usual_gap(gaps: np.ndarray) -> float | None:
    """The time step of evenly spaced data: the smallest common gap that (nearly) all gaps are
    a multiple of. None where the spacing is irregular."""
    gaps = gaps[gaps > 0]
    if not len(gaps):
        return None
    candidates, counts = np.unique(np.round(gaps, 9), return_counts=True)
    for candidate in candidates[counts >= 0.2 * len(gaps)]:
        ratio = gaps / candidate
        if np.mean(np.abs(ratio - np.round(ratio)) < 1e-3) >= 0.95:
            return float(candidate)
    return None


def _step_text(step: float, time_kind: str) -> str:
    if time_kind == "numeric_index":
        return f"{step:g} on the time index"
    if time_kind == "calendar_year":
        size, unit = step, "year"
    else:
        size, unit = next(
            ((step / seconds, unit) for seconds, unit in ((86400, "day"), (3600, "hour"), (60, "minute"))
             if step >= seconds and step % seconds == 0), (step, "second"),
        )
    return f"{size:g} {unit}{'' if size == 1 else 's'}"


def _time_positions(times: pd.Series, entities: pd.Series, time_kind: str) -> tuple[pd.Series, str]:
    """The position of each row on its entity's time scale, in steps, and what one step is.

    Expects rows sorted by entity and time, without two rows for the same entity and time. A
    missing period leaves a gap in the positions: the year after next stays two steps away, even
    if the year between has no row. Where the spacing is irregular the positions count rows, and
    the text returned is "1 row".
    """
    same_entity = entities.eq(entities.shift())
    break_gap = 1_000_000  # more than any lag, so nothing is paired across it

    def along(gaps: pd.Series) -> pd.Series:
        return gaps.where(same_entity, 0).astype("int64").groupby(entities).cumsum()

    if time_kind == "timestamp":
        local = times.dt.tz_localize(None)
        months = local.dt.year * 12 + local.dt.month
        month_gaps = months.diff().where(same_entity)
        usual_day = local.dt.day.groupby(entities).transform("max")
        if (month_gaps.dropna() >= 1).all() and month_gaps.notna().any() and (
            (local.dt.day == usual_day) | local.dt.is_month_end
        ).all():
            # Months differ in length; counted in days, monthly data would look irregular.
            step = _usual_gap(month_gaps.dropna().to_numpy(dtype=float))
            if step:
                text = (f"{step / 12:g} year" if step % 12 == 0 else f"{step:g} month") + (
                    "" if step in (1, 12) else "s"
                )
                ratio = month_gaps / step
                whole = (ratio - ratio.round()).abs() < 1e-3
                return along(ratio.round().where(whole | ratio.isna(), break_gap)), text
        scale = (times - times.min()) / pd.Timedelta(seconds=1)
    else:
        scale = times.astype(float)

    gaps = scale.diff().where(same_entity)
    step = _usual_gap(gaps.dropna().to_numpy(dtype=float))
    if step is None:
        return entities.groupby(entities).cumcount(), "1 row"
    if time_kind == "timestamp" and step == 86400:
        weekdays = times.dt.dayofweek
        over_weekend = (gaps == 3 * 86400) & (weekdays == 0)
        if (weekdays < 5).all() and over_weekend.any():
            # Monday follows Friday: without this, one pair in five would be lost.
            dates = times.dt.tz_localize(None).to_numpy().astype("datetime64[D]")
            business = pd.Series(0, index=times.index)
            business.iloc[1:] = np.busday_count(dates[:-1], dates[1:])
            return along(business), "1 business day"
    ratio = gaps / step
    whole = (ratio - ratio.round()).abs() < 1e-3
    return along(ratio.round().where(whole | ratio.isna(), break_gap)), _step_text(step, time_kind)


def _autocorrelation(values: pd.Series, entities: pd.Series, positions: pd.Series) -> pd.Series:
    """Correlation of each entity's series with itself one step earlier, between 0 and 0.99."""
    keys = pd.MultiIndex.from_arrays([entities, positions])
    earlier = pd.Series(values.to_numpy(), index=keys).reindex(
        pd.MultiIndex.from_arrays([entities, positions - 1])
    ).to_numpy()
    result = {}
    for entity, rows in pd.DataFrame({"now": values.to_numpy(), "before": earlier, "entity": entities.to_numpy()}).groupby("entity"):
        pairs = rows[["now", "before"]].dropna()
        if len(pairs) >= 4 and pairs["now"].nunique() > 1 and pairs["before"].nunique() > 1:
            result[entity] = float(np.clip(pairs["now"].corr(pairs["before"]), 0.0, 0.99))
        else:
            result[entity] = 0.0
    return pd.Series(result)


def _chance_probability(correlations: list[tuple[float, int, float]], lags_tried: int) -> float:
    """How often unrelated series give correlations at least this strong, all taken together.

    Each entry is a correlation, its number of pairs, and the product of the two series' own
    autocorrelations. Neighbouring values of a slowly moving series repeat each other, so it
    holds less information than its length suggests (Bartlett's correction); without that, two
    unrelated trends look related. The entities are combined with Stouffer's method, and the
    result is corrected for having picked the best of several lags. It assumes that the entities
    are independent of each other.
    """
    scores = []
    for value, pairs, dependence in correlations:
        effective = pairs * (1.0 - dependence) / (1.0 + dependence)
        freedom = max(effective - 2.0, 0.5)
        bounded = float(np.clip(value, -1.0 + 1e-15, 1.0 - 1e-15))
        tail = float(student_t.sf(abs(bounded) * np.sqrt(freedom / (1.0 - bounded ** 2)), freedom))
        scores.append(np.sign(bounded) * float(norm.isf(np.clip(tail, 1e-15, 0.5))))
    probability = 2.0 * float(norm.sf(abs(np.sum(scores)) / np.sqrt(len(scores))))
    return float(1.0 - (1.0 - min(probability, 1.0)) ** lags_tried)


def analyze_time_series_graph(
    raw_data_frame: pd.DataFrame,
    edges: list[tuple[str, str]],
    time_column: str,
    entity_column: str = "",
    window_count: int = 4,
    max_lag: int = 3,
) -> dict[str, Any]:
    if time_column not in raw_data_frame.columns:
        raise ValueError(f"Time column '{time_column}' was not found in the dataset.")

    working = raw_data_frame.copy()
    parsed_time, time_kind, time_label, time_note = _read_time_column(working[time_column])
    if float(parsed_time.notna().mean()) < 0.8:
        raise ValueError(
            "Time-series mode requires a parsable timestamp column for most rows: dates such as 2024-01-31, "
            "calendar years or an increasing number."
        )

    entity_series = None
    if entity_column:
        if entity_column not in working.columns:
            raise ValueError(f"Entity column '{entity_column}' was not found in the dataset.")
        entity_series = normalized_text(working[entity_column])
    else:
        entity_series = pd.Series(["global"] * len(working), index=working.index, dtype="string")

    # Missing values stay missing. Filled with the median of all periods, a value would
    # be shaped by later observations and would count as an observed lagged pair.
    numeric = preprocess_data_frame_for_causal(working, impute=False)
    kinds = numeric.attrs.get("column_kinds", {})
    numeric["__time__"] = parsed_time
    numeric["__entity__"] = entity_series
    # Rows without a parsable timestamp cannot be placed in a window or lagged.
    without_time = int(numeric["__time__"].isna().sum())
    # Rows of unknown origin do not form one series together.
    without_entity = int((numeric["__time__"].notna() & numeric["__entity__"].isna()).sum())
    numeric = numeric[numeric["__time__"].notna() & numeric["__entity__"].notna()]

    # Two rows for the same time: which of them comes first is not in the data.
    repeated = numeric.duplicated(["__entity__", "__time__"], keep=False)
    if len(numeric) and float(repeated.mean()) > TIME_SERIES_DUPLICATE_LIMIT:
        if entity_column:
            raise ValueError(
                f"{float(repeated.mean()):.0%} of the rows share their '{entity_column}' and '{time_column}' with "
                "another row, so the rows of an entity do not form a series. Use one row per entity and time."
            )
        raise ValueError(
            f"{float(repeated.mean()):.0%} of the rows share their '{time_column}' with another row, so the file "
            "holds several series. Name the column that tells them apart as the entity column."
        )
    numeric = numeric[~repeated]
    numeric = numeric.sort_values(["__entity__", "__time__"]).reset_index(drop=True)

    # Require enough rows for rolling windows without rejecting compact datasets.
    if len(numeric.index) < max(window_count * 2, 6):
        raise ValueError("Time-series mode requires more rows to compute stable rolling windows.")

    # Windows are consecutive periods shared by every entity. Splitting the
    # distinct timestamps (not the rows) keeps each timestamp, and therefore
    # every entity's observation at that time, inside exactly one window.
    time_rank = numeric["__time__"].rank(method="dense")
    distinct_times = int(time_rank.max())
    if distinct_times < 2:
        raise ValueError("Time-series mode requires at least two distinct timestamps.")
    # Each window covers about the same number of distinct timestamps. With at
    # least as many timestamps as windows, every window is non-empty.
    effective_windows = min(window_count, distinct_times)
    numeric["__window__"] = ((time_rank - 1) * effective_windows // distinct_times).astype(int)

    # A lag is a distance in time, not in rows: a period without a row must not turn the value
    # of two years ago into the value of last year.
    entities = numeric["__entity__"]
    positions, time_step = _time_positions(numeric["__time__"], entities, time_kind)
    keys = pd.MultiIndex.from_arrays([entities, positions])
    earlier_keys = {
        lag: pd.MultiIndex.from_arrays([entities, positions - lag]) for lag in range(1, max_lag + 1)
    }

    window_edges: list[dict[str, Any]] = []
    for index, window_id in enumerate(sorted(numeric["__window__"].unique())):
        rows = numeric.index[numeric["__window__"] == window_id]
        window_times = numeric.loc[rows, "__time__"]
        window_edges.append(
            {
                "label": f"Window {index + 1}",
                "start": time_label(window_times.min()),
                "end": time_label(window_times.max()),
                "rows": rows,
            }
        )

    edge_stability: list[dict[str, Any]] = []
    dynamic_graphs: list[dict[str, Any]] = []
    temporal_hints: dict[tuple[str, str], dict[str, Any]] = {}
    own_correlation: dict[str, pd.Series] = {}

    for window in window_edges:
        dynamic_graphs.append(
            {
                "label": window["label"],
                "start": window["start"],
                "end": window["end"],
                "edges": [],
            }
        )

    for source, target in edges:
        if source not in numeric.columns or target not in numeric.columns:
            continue

        unordered = [
            name for name in (source, target) if kinds.get(name) == "category" and numeric[name].nunique() > 2
        ]
        if unordered:
            # Coded 0, 1, 2 in alphabetical order, the correlation would depend on what the
            # categories are called.
            empty = [None] * len(window_edges)
            edge_stability.append({
                "source": source, "target": target, "best_lag": None, "best_lag_tied": [], "lag_counts": {},
                "window_lags": empty, "window_directions": empty, "mean_strength": None, "stability": None,
                "direction_consistency": None, "window_strengths": empty, "valid_windows": 0, "chance_p": None,
                "status": TIME_SERIES_NOT_ASSESSED,
                "note": f"{' and '.join(unordered)} has three or more categories without an order, which a "
                        "correlation cannot describe.",
            })
            for window_graph in dynamic_graphs:
                window_graph["edges"].append({
                    "source": source, "target": target, "strength": None, "best_lag": None, "pairs": 0,
                    "direction": None, "chance_p": None, "status": TIME_SERIES_NOT_ASSESSED,
                })
            continue

        # One entry per window. None means the window did not hold enough observations to
        # measure anything, which is different from measuring an association of zero.
        window_strengths: list[float | None] = []
        window_chances: list[float | None] = []
        lag_choices: list[int | None] = []
        lag_signs: list[float] = []

        # Lag each entity's full history before windowing, so a window keeps
        # the earlier source values its first targets depend on. A row belongs
        # to the window in which its target is observed.
        source_values = pd.to_numeric(numeric[source], errors="coerce")
        target_values = pd.to_numeric(numeric[target], errors="coerce")
        history = pd.Series(source_values.to_numpy(), index=keys)
        lagged_sources = {
            lag: pd.Series(history.reindex(earlier).to_numpy(), index=numeric.index)
            for lag, earlier in earlier_keys.items()
        }
        for name, values in ((source, source_values), (target, target_values)):
            if name not in own_correlation:
                own_correlation[name] = _autocorrelation(values, entities, positions)
        dependence = own_correlation[source] * own_correlation[target]

        for window_index, window in enumerate(window_edges):
            rows = window["rows"]
            best_strength: float | None = None
            best_lag = None
            best_sign = 0.0
            best_pairs = 0
            best_evidence: list[tuple[float, int, float]] = []
            lags_tried = 0

            for lag in range(1, max_lag + 1):
                evidence: list[tuple[float, int, float]] = []
                window_pairs = pd.DataFrame(
                    {
                        "source": lagged_sources[lag].loc[rows],
                        "target": target_values.loc[rows],
                        "entity": entities.loc[rows],
                    }
                )
                for entity, entity_pairs in window_pairs.groupby("entity"):
                    aligned = entity_pairs[["source", "target"]].dropna()
                    if len(aligned.index) < 3:
                        continue
                    corr = aligned["source"].corr(aligned["target"])
                    if corr is None or pd.isna(corr):
                        continue
                    evidence.append((float(corr), len(aligned.index), float(dependence[entity])))

                if not evidence:
                    continue

                lags_tried += 1
                mean_corr = float(np.mean([value for value, _pairs, _dependence in evidence]))
                strength = float(abs(mean_corr))
                if best_strength is None or strength > best_strength:
                    best_strength = strength
                    best_lag = lag
                    best_sign = 1.0 if mean_corr >= 0 else -1.0
                    best_pairs = sum(pairs for _value, pairs, _dependence in evidence)
                    best_evidence = evidence

            chance = None if best_strength is None else _chance_probability(best_evidence, lags_tried)
            window_strengths.append(best_strength)
            window_chances.append(chance)
            lag_choices.append(best_lag)
            lag_signs.append(best_sign)
            dynamic_graphs[window_index]["edges"].append(
                {
                    "source": source,
                    "target": target,
                    "strength": None if best_strength is None else round(best_strength, 4),
                    "best_lag": best_lag,
                    # Observed lagged pairs behind this strength. Missing values are not filled in.
                    "pairs": best_pairs,
                    "direction": None if best_strength is None else int(best_sign),
                    "chance_p": None if chance is None else round(chance, 4),
                    "status": (
                        TIME_SERIES_INSUFFICIENT if best_strength is None
                        else "rejected" if best_strength < 0.08
                        else TIME_SERIES_WITHIN_CHANCE if chance > TIME_SERIES_CHANCE_LIMIT
                        else "supported" if best_strength >= TIME_SERIES_CLEAR
                        else "weak"
                    ),
                }
            )

        # Strength and stability describe the windows that could be measured. Stability
        # compares windows with each other, so it needs at least two of them.
        valid = [value for value in window_strengths if value is not None]
        enough = len(valid) >= TIME_SERIES_MIN_WINDOWS
        mean_strength = float(np.mean(valid)) if valid else None
        valid_lags = [lag for lag in lag_choices if lag is not None]
        # The lag most windows chose. The average of the lags can name one that no window
        # chose: lag 1 in one window and lag 3 in the other gave "lag 2".
        lag_counts = {lag: valid_lags.count(lag) for lag in sorted(set(valid_lags))}
        most = max(lag_counts.values(), default=0)
        leading = [lag for lag, count in lag_counts.items() if count == most]
        best_lag = leading[0] if len(leading) == 1 else None
        window_directions = [
            None if value is None else int(sign) for sign, value in zip(lag_signs, window_strengths)
        ]
        chance_p = None
        if enough:
            # Fisher's method over the windows.
            measured = [max(value, 1e-300) for value in window_chances if value is not None]
            chance_p = float(chi2.sf(-2.0 * np.sum(np.log(measured)), 2 * len(measured)))
            stability = _clamp_unit(1.0 - (float(np.std(valid)) / (mean_strength + 1e-6)))
            signs = [direction for direction in window_directions if direction is not None]
            direction_consistency = float(abs(np.mean(signs)))
            # Strength is the size of the association, whatever its sign. An association that
            # is clear in two windows but positive in one and negative in the other has a high
            # and steady strength, and is still not one stable relationship.
            clear_directions = {
                direction for direction, value, chance in zip(window_directions, window_strengths, window_chances)
                if value is not None and value >= TIME_SERIES_CLEAR and chance <= TIME_SERIES_CHANCE_LIMIT
            }
            if len(clear_directions) > 1:
                status = TIME_SERIES_DIRECTION_UNSTABLE
            elif mean_strength < 0.08:
                status = "rejected"
            elif chance_p > TIME_SERIES_CHANCE_LIMIT:
                # The strongest of several lags is rarely near zero, least of all in a short
                # window: unrelated series used to be "supported" in up to one case in four.
                status = TIME_SERIES_WITHIN_CHANCE
            else:
                status = "supported" if mean_strength >= TIME_SERIES_CLEAR and stability >= 0.45 else "weak"
        else:
            stability = direction_consistency = None
            status = TIME_SERIES_INSUFFICIENT

        edge_stability.append(
            {
                "source": source,
                "target": target,
                "best_lag": best_lag,
                # More than one entry: these lags were chosen equally often, and none is "the" lag.
                "best_lag_tied": leading if len(leading) > 1 else [],
                "lag_counts": {str(lag): count for lag, count in lag_counts.items()},
                "window_lags": lag_choices,
                "window_directions": window_directions,
                "mean_strength": None if mean_strength is None else round(mean_strength, 4),
                "stability": None if stability is None else round(stability, 4),
                "direction_consistency": None if direction_consistency is None else round(direction_consistency, 4),
                "window_strengths": [None if value is None else round(value, 4) for value in window_strengths],
                "valid_windows": len(valid),
                "chance_p": None if chance_p is None else round(chance_p, 4),
                "status": status,
                "note": "",
            }
        )
        if status in {"supported", "weak", "rejected"}:
            temporal_hints[(source, target)] = {
                "strength": round(mean_strength, 4),
                "best_lag": best_lag,
                "details": (
                    f"Average lagged association across the {len(valid)} of {len(window_strengths)} "
                    "windows with enough observations."
                ),
            }

    assessed = sum(
        1 for edge in edge_stability if edge["status"] not in {TIME_SERIES_INSUFFICIENT, TIME_SERIES_NOT_ASSESSED}
    )
    reversing = sum(1 for edge in edge_stability if edge["status"] == TIME_SERIES_DIRECTION_UNSTABLE)
    analysed_columns = sorted({name for edge in edges for name in edge if name in numeric.columns})
    missing_values = int(numeric[analysed_columns].isna().sum().sum()) if analysed_columns else 0
    coverage_details = {
        "timestamp": "Observed timestamp range across the dataset.",
        "calendar_year": "The time column holds whole numbers from 1800 to 2200 and is read as calendar years.",
        "numeric_index": (
            "The time column is numeric. It is used as an ordered time index and is not "
            "converted to dates."
        ),
    }[time_kind]

    diagnostics = [
        {
            "label": "Rows analysed",
            "value": int(len(numeric.index)),
            "status": "good",
            "details": "Rows retained after timestamp parsing and ordering.",
        },
        {
            "label": "Entities",
            "value": int(entities.nunique()),
            "status": "good",
            "details": "Distinct entity streams used in the lag analysis.",
        },
        {
            "label": "Time coverage",
            "value": f"{time_label(numeric['__time__'].min())} to {time_label(numeric['__time__'].max())}",
            "status": "watch" if time_note and time_note["severity"] == "warning" else "good",
            "details": f"{coverage_details} {time_note['message'] if time_note else ''}".strip(),
        },
        {
            "label": "Time step",
            "value": time_step,
            "status": "watch" if time_step == "1 row" else "good",
            "details": (
                "The times are not evenly spaced, so a lag of 1 is the previous row of the same entity, "
                "however long ago that was."
                if time_step == "1 row"
                else (
                    f"A lag of 1 is {time_step}. A value is paired only with the value exactly that much "
                    "earlier; where a period is missing there is no pair."
                )
            ),
        },
        {
            "label": "Missing values",
            "value": missing_values,
            "status": "good" if missing_values == 0 else "watch",
            "details": (
                "Missing values in the variables of the graph. They are not filled in: a lagged "
                "pair counts only when both of its values were observed."
            ),
        },
        {
            "label": "Windows",
            "value": len(window_edges),
            "status": "good" if len(window_edges) == window_count else "watch",
            "details": (
                "Consecutive periods with about the same number of distinct "
                "timestamps, shared by all entities."
                if len(window_edges) == window_count
                else f"Only {distinct_times} distinct timestamps, so fewer windows than the "
                f"{window_count} requested could be formed."
            ),
        },
        {
            "label": "Edges with enough evidence",
            "value": f"{assessed} of {len(edge_stability)}",
            "status": "good" if assessed == len(edge_stability) else "watch",
            "details": (
                f"An edge is assessed when at least {TIME_SERIES_MIN_WINDOWS} windows hold three or more "
                "lagged pairs for some entity. Windows without that are left out of strength and "
                "stability; they are not counted as an association of zero."
            ),
        },
        {
            "label": "Edges that change direction",
            "value": reversing,
            "status": "good" if reversing == 0 else "watch",
            "details": (
                f"Edges whose lagged association is at least {TIME_SERIES_CLEAR} in two or more windows "
                "but positive in one and negative in another. Strength ignores the sign, so "
                "these are not classified as supported."
            ),
        },
    ]
    left_out = [
        (without_time, "without a readable time"),
        (without_entity, f"without a value in '{entity_column}'"),
        (int(repeated.sum()), "that share their time with another row of the same series"),
    ]
    if any(count for count, _reason in left_out):
        diagnostics.insert(1, {
            "label": "Rows left out",
            "value": sum(count for count, _reason in left_out),
            "status": "watch",
            "details": "; ".join(f"{count} {reason}" for count, reason in left_out if count) + ".",
        })

    return {
        "mode": "time-series",
        "time_column": time_column,
        "time_kind": time_kind,
        "time_step": time_step,
        "entity_column": entity_column,
        "window_count": len(window_edges),
        "requested_window_count": window_count,
        "max_lag": max_lag,
        "edge_stability": edge_stability,
        "dynamic_graphs": dynamic_graphs,
        "diagnostics": diagnostics,
        "temporal_hints": temporal_hints,
    }


def compute_simple_counterfactual(
    data_frame: pd.DataFrame,
    treatment_name: str,
    outcome_name: str,
    estimated_ate: float | None,
    treatment_value: float,
) -> dict[str, float | str | None]:
    baseline_outcome_mean = float(pd.to_numeric(data_frame[outcome_name], errors="coerce").dropna().mean())
    baseline_treatment_mean = float(
        pd.to_numeric(data_frame[treatment_name], errors="coerce").dropna().mean()
    )

    if estimated_ate is None:
        return {
            "baseline_outcome_mean": baseline_outcome_mean,
            "baseline_treatment_mean": baseline_treatment_mean,
            "estimated_ate": None,
            "counterfactual_outcome_mean": None,
            "note": "ATE unavailable; counterfactual mean could not be computed.",
        }

    counterfactual_outcome_mean = baseline_outcome_mean + estimated_ate * (
        float(treatment_value) - baseline_treatment_mean
    )
    return {
        "baseline_outcome_mean": baseline_outcome_mean,
        "baseline_treatment_mean": baseline_treatment_mean,
        "estimated_ate": float(estimated_ate),
        "counterfactual_outcome_mean": float(counterfactual_outcome_mean),
        "note": "Counterfactual computed from estimated ATE and treatment shift.",
    }


def _unusual_outcomes(y: pd.Series, outcome_name: str, kind: str, levels: dict[float, str]):
    """Which rows count as unusual for this outcome: (mask, comparison in words, note). The mask is
    None, and the note says why, where no comparison makes sense."""
    values = sorted(y.unique())
    if len(values) < 2:
        return None, "", f"{outcome_name} has the same value in every row, so there is nothing to explain."
    if kind == "category" and len(values) > 2:
        return None, "", (
            f"{outcome_name} has {len(values)} categories without a numeric order, so no group of rows stands out as "
            "unusual. Choose a numeric outcome or one with two values."
        )
    if len(values) == 2:
        # The 90th percentile of a rare event is the other value, which put every row into the
        # unusual group and left nothing to compare it with. The score is the same whichever of
        # the two values is called the event.
        event = min(reversed(values), key=lambda value: int((y == value).sum()))
        other = next(value for value in values if value != event)
        unusual = y == event
        text = (
            f"the {int(unusual.sum())} rows with {outcome_name} = {levels.get(event, f'{event:g}')} and the "
            f"{int((~unusual).sum())} rows with {outcome_name} = {levels.get(other, f'{other:g}')}"
        )
    else:
        threshold = float(y.quantile(0.9))
        unusual = y >= threshold
        wording = f"of {threshold:.4g} or more"
        if unusual.all():
            # Most rows share the lowest value, such as no claim or no rain.
            unusual = y > threshold
            wording = f"above {threshold:.4g}"
        text = f"the {int(unusual.sum())} rows with {outcome_name} {wording} and the {int((~unusual).sum())} others"
    smaller = int(min(unusual.sum(), (~unusual).sum()))
    note = (
        f"The smaller group has only {smaller} {'row' if smaller == 1 else 'rows'}, so the order of the variables is uncertain."
        if smaller < ROOT_CAUSE_SMALL_GROUP else ""
    )
    return unusual, text, note


ROOT_CAUSE_SMALL_GROUP = 10


def compute_root_cause_attributions(
    data_frame: pd.DataFrame,
    outcome_name: str,
    top_k: int = 5,
    raw_frame: pd.DataFrame | None = None,
) -> dict[str, Any]:
    def unavailable(reason: str) -> dict[str, Any]:
        return {
            "status": "unavailable", "note": reason, "comparison": "",
            "anomaly_attribution": [], "distribution_change_attribution": [],
        }

    kinds = data_frame.attrs.get("column_kinds", {})
    numeric = data_frame.apply(pd.to_numeric, errors="coerce").dropna(axis=1, how="all")
    y = numeric[outcome_name].dropna() if outcome_name in numeric.columns else pd.Series(dtype=float)
    if y.empty:
        return unavailable(f"{outcome_name} has no usable values.")

    levels: dict[float, str] = {}
    if raw_frame is not None and outcome_name in raw_frame.columns:
        levels = {item["code"]: item["value"] for item in
                  describe_category_coding(raw_frame[outcome_name], data_frame[outcome_name]) or []}
    unusual, comparison, note = _unusual_outcomes(y, outcome_name, kinds.get(outcome_name, ""), levels)
    if unusual is None:
        return unavailable(note)

    aligned = numeric.loc[y.index]
    anomaly_index = y[unusual].index
    normal_index = y[~unusual].index

    anomaly_scores = []
    dist_change_scores = []
    half = max(1, len(aligned) // 2)
    first_half = aligned.iloc[:half]
    second_half = aligned.iloc[half:]

    def score(column: str, inside: pd.DataFrame, outside: pd.DataFrame) -> float:
        """Difference of the means in standard deviations, times |correlation with the outcome|.

        In the variable's own unit, a weak cause measured in millimetres came before a strong one
        measured in metres. A variable with three or more categories is scored by the category
        that stands out most; its code has no mean that would say anything.
        """
        series = aligned[column]
        if kinds.get(column) == "category" and series.nunique() > 2:
            parts = [(inside[column] == level, outside[column] == level, series == level) for level in series.unique()]
        else:
            parts = [(inside[column], outside[column], series)]
        best = 0.0
        for part_inside, part_outside, whole in parts:
            whole = whole.astype(float)
            deviation = float(whole.std(ddof=0))
            if not np.isfinite(deviation) or deviation <= 1e-12 or part_inside.empty or part_outside.empty:
                continue
            shift = abs(float(part_inside.astype(float).mean()) - float(part_outside.astype(float).mean())) / deviation
            association = whole.corr(y)
            if np.isfinite(shift) and pd.notna(association):
                best = max(best, shift * abs(float(association)))
        return best

    for column in aligned.columns:
        if column == outcome_name:
            continue
        if kinds.get(column) == "category" and aligned[column].nunique() > CATEGORY_LEVEL_LIMIT:
            continue  # an identifier or free text
        anomaly_scores.append(
            {
                "variable": column,
                "score": score(column, aligned.loc[anomaly_index], aligned.loc[normal_index]),
                "details": (
                    f"Difference between {comparison}, in standard deviations, times |correlation with the outcome|"
                ),
            }
        )
        dist_change_scores.append(
            {
                "variable": column,
                "score": score(column, second_half, first_half),
                "details": (
                    "Difference between the first and the second half of the rows, in the order of the file and in "
                    "standard deviations, times |correlation with the outcome|"
                ),
            }
        )

    anomaly_scores.sort(key=lambda item: item["score"], reverse=True)
    dist_change_scores.sort(key=lambda item: item["score"], reverse=True)

    return {
        "status": "ok",
        "note": note,
        "comparison": comparison,
        "anomaly_attribution": anomaly_scores[:top_k],
        "distribution_change_attribution": dist_change_scores[:top_k],
    }
