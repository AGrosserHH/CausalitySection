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

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def get_causal_model_class():
    from dowhy import CausalModel

    return CausalModel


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


def normalize_binary_outcome(data_frame: pd.DataFrame, outcome_name: str) -> pd.DataFrame:
    unique_values = data_frame[outcome_name].dropna().unique()
    if len(unique_values) > 2:
        # Continuous or multi-valued outcome: collapsing it to 0/1 around the mode
        # would destroy the signal (e.g. a 186-value mortality rate becomes 185x"1"
        # and 1x"0"). Only genuinely binary outcomes are normalized.
        return data_frame

    outcome_values = sorted(unique_values.tolist())
    if outcome_values == [0, 1]:
        return data_frame

    most_common_value = data_frame[outcome_name].mode()[0]
    data_frame[outcome_name] = data_frame[outcome_name].apply(
        lambda value: 0 if value == most_common_value else 1
    )
    return data_frame


def preprocess_data_frame_for_causal(data_frame: pd.DataFrame, impute: bool = True) -> pd.DataFrame:
    """Turn every column into numbers.

    With ``impute`` a missing value is replaced by the column's median, or by its most
    frequent value for categories and yes/no columns. Without it, missing stays missing,
    which is what an analysis needs that counts observations, such as the time-series mode.
    """
    processed = data_frame.copy()

    true_tokens = {"true", "t", "yes", "y", "1", "on"}
    false_tokens = {"false", "f", "no", "n", "0", "off"}
    boolean_tokens = true_tokens | false_tokens
    # How each column became numbers: numeric, boolean, datetime or category. Category
    # codes follow the alphabetical order of the labels and carry no meaning of their own,
    # so anything that measures association must not treat them as quantities.
    kinds: dict[str, str] = {}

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

        numeric_series = pd.to_numeric(series, errors="coerce")
        numeric_ratio = float(numeric_series.notna().mean())
        if numeric_ratio >= 0.8:
            processed[column] = numeric_series.astype("float")
            kinds[column] = "numeric"
            continue

        datetime_series = pd.to_datetime(series, errors="coerce", utc=True, format="mixed")
        datetime_ratio = float(datetime_series.notna().mean())
        if datetime_ratio >= 0.8:
            epoch_seconds = (
                (datetime_series - pd.Timestamp("1970-01-01", tz="UTC")) / pd.Timedelta(seconds=1)
            )
            processed[column] = epoch_seconds.astype("float")
            kinds[column] = "datetime"
            continue

        cleaned = normalized_text.replace({"": pd.NA, "nan": pd.NA, "none": pd.NA, "null": pd.NA})
        categories = cleaned.astype("category")
        # cat.codes marks a missing value with -1. It stays missing: it is not a category.
        # (Replacing -1 by pd.NA and converting to float raised a TypeError, so any text
        # column with one missing value stopped the whole analysis.)
        category_codes = categories.cat.codes.astype("float")
        processed[column] = category_codes.where(category_codes >= 0)
        kinds[column] = "category"

    processed = processed.replace([float("inf"), float("-inf")], np.nan)

    for column in processed.columns:
        series = processed[column]
        if not pd.api.types.is_numeric_dtype(series):
            continue

        numeric_series = pd.to_numeric(series, errors="coerce")
        if not impute:
            processed[column] = numeric_series
        elif not numeric_series.notna().any():
            processed[column] = numeric_series.fillna(0.0)
        elif kinds.get(column) in {"category", "boolean"}:
            # The median of category codes can fall between two categories. The most
            # frequent category is a value the column really takes.
            processed[column] = numeric_series.fillna(float(numeric_series.mode().iloc[0]))
        else:
            processed[column] = numeric_series.fillna(float(numeric_series.median()))

    processed.attrs["column_kinds"] = kinds
    return processed


CATEGORY_LEVEL_LIMIT = 12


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
    raw_frame: pd.DataFrame, encoded_frame: pd.DataFrame, treatment_name: str, outcome_name: str
) -> list[dict[str, Any]]:
    """Say how a text treatment or outcome was turned into numbers, and warn where the coding
    decides what the estimate means: more than two categories are placed on one evenly spaced
    scale, which the data may not support."""
    notes: list[dict[str, Any]] = []
    for name, role in ((treatment_name, "treatment"), (outcome_name, "outcome")):
        if name not in raw_frame.columns or name not in encoded_frame.columns:
            continue
        levels = describe_category_coding(raw_frame[name], encoded_frame[name])
        if not levels:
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
        notes.append({"variable": name, "role": role, "levels": levels, "severity": severity, "message": message})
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


def estimate_effect(
    data_frame: pd.DataFrame,
    treatment_name: str,
    outcome_name: str,
    dot_graph: str,
    requested_method: str | None,
) -> dict[str, Any]:
    """Legacy DoWhy entry point: fail explicitly; never silently switch estimators.

    For reviewed encoding, explicit contrasts and uncertainty use the reviewed-comparison path (causal_app.analysis).
    """
    causal_model_class = get_causal_model_class()
    model = causal_model_class(data=data_frame, treatment=treatment_name,
                               outcome=outcome_name, graph=dot_graph)
    identified_estimand = model.identify_effect()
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
            "estimand_string": str(identified_estimand)}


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
            value = float(value) if value is not None else None
            results.append(
                {
                    "method_name": method_name,
                    "estimated_effect": value,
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


@suppress_numeric_estimation_warnings
def run_refutations_and_sensitivity(
    model: Any,
    identified_estimand: Any,
    baseline_estimate: Any,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    baseline_value = _extract_estimate_value(baseline_estimate)
    refutations: dict[str, dict[str, Any]] = {}
    refuter_map = {
        "placebo_treatment": ("placebo_treatment_refuter", {}),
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
    try:
        backdoor_variables = sorted(identified_estimand.get_backdoor_variables() or [])
    except Exception:
        backdoor_variables = []

    if not backdoor_variables:
        sensitivity["partial_r2"] = {
            "status": "unavailable",
            "summary": (
                "Partial-R2 sensitivity needs at least one observed adjustment variable "
                "to benchmark against; this graph has none."
            ),
            "p_value": None,
            "estimated_effect": None,
            "delta": None,
        }
        return refutations, sensitivity

    last_error: Exception | None = None
    for fractions in ([0.1, 0.2, 0.3], [0.02, 0.05, 0.1], [0.002, 0.005, 0.01]):
        try:
            output = model.refute_estimate(
                identified_estimand,
                baseline_estimate,
                method_name="add_unobserved_common_cause",
                simulation_method="linear-partial-R2",
                benchmark_common_causes=backdoor_variables[:1],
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
    """
    result: dict[str, Any] = {"points": [], "robustness_value": None, "t_value": None, "note": ""}
    if baseline_estimate is None:
        result["note"] = "No baseline estimate; sensitivity sweep not computed."
        return result

    try:
        import statsmodels.api as sm

        columns = [treatment_name] + [name for name in adjustment_set if name in data_frame.columns]
        frame = data_frame[columns + [outcome_name]].apply(pd.to_numeric, errors="coerce").dropna()
        if len(frame.index) <= len(columns) + 2:
            result["note"] = "Too few complete rows to fit the adjusted regression."
            return result
        design = sm.add_constant(frame[columns])
        fit = sm.OLS(frame[outcome_name], design).fit()
        standard_error = float(fit.bse[treatment_name])
        degrees_of_freedom = float(fit.df_resid)
        t_value = float(fit.tvalues[treatment_name])
    except Exception as exc:
        result["note"] = f"Sensitivity sweep unavailable: {exc}"
        return result

    if not np.isfinite(standard_error) or standard_error <= 0 or degrees_of_freedom <= 0:
        result["note"] = "Degenerate regression (zero standard error); sweep not computed."
        return result

    sign = 1.0 if baseline_estimate >= 0 else -1.0
    for strength in strengths:
        bias = standard_error * strength * float(np.sqrt(degrees_of_freedom / (1.0 - strength)))
        result["points"].append(
            {
                "confounder_strength": float(strength),
                "adjusted_effect": float(baseline_estimate - sign * bias),
                "bias": float(bias),
            }
        )

    f_squared = (t_value ** 2) / degrees_of_freedom
    result["robustness_value"] = float(0.5 * (np.sqrt(f_squared ** 2 + 4.0 * f_squared) - f_squared))
    result["t_value"] = t_value
    result["note"] = (
        "Bias bound for an unobserved confounder explaining the given share of residual "
        "variance of both treatment and outcome (Cinelli & Hazlett 2020)."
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
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float]:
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
        estimator_spread = float(max(valid_estimates) - min(valid_estimates))
        largest = max(abs(value) for value in valid_estimates)
        # Relative to the size of the effect: 0.05 apart is nothing for an effect of 2 and
        # everything for an effect of 0.1.
        relative_spread = estimator_spread / largest if largest > 0 else 0.0
        agree = relative_spread <= ESTIMATOR_AGREEMENT_LIMIT
        diagnostics.append(
            {
                "label": "Estimator spread",
                "value": round(estimator_spread, 4),
                "relative": round(relative_spread, 4),
                "status": "good" if agree else "watch",
                "details": (
                    f"The estimators agree within {relative_spread:.0%} of the largest estimate."
                    if agree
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

    successful_refuters = sum(1 for item in refutations.values() if item.get("status") == "ok")
    successful_sensitivity = sum(1 for item in sensitivity.values() if item.get("status") == "ok")
    diagnostics.append(
        {
            "label": "Refuter coverage",
            "value": successful_refuters,
            "status": "good" if successful_refuters >= 2 else "watch",
            "details": "Number of refuters that completed successfully.",
        }
    )
    diagnostics.append(
        {
            "label": "Sensitivity coverage",
            "value": successful_sensitivity,
            "status": "good" if successful_sensitivity >= 1 else "watch",
            "details": "Number of sensitivity analyses that completed successfully.",
        }
    )

    # The sweep is computed by compute_confounder_sensitivity_sweep from the
    # adjusted regression; it is never synthesized from a fixed formula here.
    sensitivity_points = list(sensitivity_points or [])

    score_parts = []
    if relative_spread is not None:
        score_parts.append(_clamp_unit(1.0 - relative_spread))
    if refutations:
        score_parts.append(successful_refuters / max(len(refutations), 1))
    if sensitivity:
        score_parts.append(successful_sensitivity / max(len(sensitivity), 1))
    robustness_score = round(sum(score_parts) / len(score_parts), 4) if score_parts else 0.0

    return diagnostics, sensitivity_points, robustness_score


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


def _read_time_column(values: pd.Series):
    """The order values of a time column, what they are, and how to show one of them.

    pd.to_datetime reads a number as nanoseconds since 1970, which turned the year 2000
    into two microseconds past midnight on 1 January 1970. Numbers are therefore never
    passed to it. Whole numbers from 1800 to 2200 are calendar years; any other numeric
    column is an ordered time index and is shown as it is, not as a date.
    """
    if not pd.api.types.is_bool_dtype(values):
        as_numbers = pd.to_numeric(values, errors="coerce").astype("float")
        observed = as_numbers[values.notna()]
        if len(observed) and bool(np.isfinite(observed).all()):
            whole = bool((observed % 1 == 0).all())
            if whole and bool(observed.between(1800, 2200).all()):
                return as_numbers, "calendar_year", lambda value: str(int(value))
            if pd.api.types.is_numeric_dtype(values):
                return as_numbers, "numeric_index", (
                    lambda value: str(int(value)) if float(value).is_integer() else repr(float(value))
                )
    return pd.to_datetime(values, errors="coerce", utc=True), "timestamp", lambda value: value.isoformat()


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
    parsed_time, time_kind, time_label = _read_time_column(working[time_column])
    if float(parsed_time.notna().mean()) < 0.8:
        raise ValueError("Time-series mode requires a parsable timestamp column for most rows.")

    entity_series = None
    if entity_column:
        if entity_column not in working.columns:
            raise ValueError(f"Entity column '{entity_column}' was not found in the dataset.")
        entity_series = working[entity_column].astype("string").fillna("unknown")
    else:
        entity_series = pd.Series(["global"] * len(working), index=working.index, dtype="string")

    # Missing values stay missing. Filled with the median of all periods, a value would
    # be shaped by later observations and would count as an observed lagged pair.
    numeric = preprocess_data_frame_for_causal(working, impute=False)
    numeric["__time__"] = parsed_time
    numeric["__entity__"] = entity_series
    # Rows without a parsable timestamp cannot be placed in a window or lagged.
    numeric = numeric[numeric["__time__"].notna()]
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

        # One entry per window. None means the window did not hold enough observations to
        # measure anything, which is different from measuring an association of zero.
        window_strengths: list[float | None] = []
        lag_choices: list[int | None] = []
        lag_signs: list[float] = []

        # Lag each entity's full history before windowing, so a window keeps
        # the earlier source values its first targets depend on. A row belongs
        # to the window in which its target is observed.
        source_values = pd.to_numeric(numeric[source], errors="coerce")
        target_values = pd.to_numeric(numeric[target], errors="coerce")
        lagged_sources = {
            lag: source_values.groupby(numeric["__entity__"]).shift(lag)
            for lag in range(1, max_lag + 1)
        }

        for window_index, window in enumerate(window_edges):
            rows = window["rows"]
            best_strength: float | None = None
            best_lag = None
            best_sign = 0.0
            best_pairs = 0

            for lag in range(1, max_lag + 1):
                correlations: list[float] = []
                pairs = 0
                window_pairs = pd.DataFrame(
                    {
                        "source": lagged_sources[lag].loc[rows],
                        "target": target_values.loc[rows],
                        "entity": numeric.loc[rows, "__entity__"],
                    }
                )
                for _entity, entity_pairs in window_pairs.groupby("entity"):
                    aligned = entity_pairs[["source", "target"]].dropna()
                    if len(aligned.index) < 3:
                        continue
                    corr = aligned["source"].corr(aligned["target"])
                    if corr is None or pd.isna(corr):
                        continue
                    correlations.append(float(corr))
                    pairs += len(aligned.index)

                if not correlations:
                    continue

                mean_corr = float(np.mean(correlations))
                strength = float(abs(mean_corr))
                if best_strength is None or strength > best_strength:
                    best_strength = strength
                    best_lag = lag
                    best_sign = 1.0 if mean_corr >= 0 else -1.0
                    best_pairs = pairs

            window_strengths.append(best_strength)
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
                    "status": (
                        TIME_SERIES_INSUFFICIENT if best_strength is None
                        else "supported" if best_strength >= TIME_SERIES_CLEAR
                        else "weak" if best_strength >= 0.08
                        else "rejected"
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
        if enough:
            stability = _clamp_unit(1.0 - (float(np.std(valid)) / (mean_strength + 1e-6)))
            signs = [direction for direction in window_directions if direction is not None]
            direction_consistency = float(abs(np.mean(signs)))
            # Strength is the size of the association, whatever its sign. An association that
            # is clear in two windows but positive in one and negative in the other has a high
            # and steady strength, and is still not one stable relationship.
            clear_directions = {
                direction for direction, value in zip(window_directions, window_strengths)
                if value is not None and value >= TIME_SERIES_CLEAR
            }
            if len(clear_directions) > 1:
                status = TIME_SERIES_DIRECTION_UNSTABLE
            else:
                status = (
                    "supported" if mean_strength >= TIME_SERIES_CLEAR and stability >= 0.45
                    else "weak" if mean_strength >= 0.08 else "rejected"
                )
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
                "status": status,
            }
        )
        if enough and status != TIME_SERIES_DIRECTION_UNSTABLE:
            temporal_hints[(source, target)] = {
                "strength": round(mean_strength, 4),
                "best_lag": best_lag,
                "details": (
                    f"Average lagged association across the {len(valid)} of {len(window_strengths)} "
                    "windows with enough observations."
                ),
            }

    assessed = sum(1 for edge in edge_stability if edge["status"] != TIME_SERIES_INSUFFICIENT)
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
            "value": int(numeric["__entity__"].nunique()),
            "status": "good",
            "details": "Distinct entity streams used in the lag analysis.",
        },
        {
            "label": "Time coverage",
            "value": f"{time_label(parsed_time.min())} to {time_label(parsed_time.max())}",
            "status": "good",
            "details": coverage_details,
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

    return {
        "mode": "time-series",
        "time_column": time_column,
        "time_kind": time_kind,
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


def compute_root_cause_attributions(
    data_frame: pd.DataFrame,
    outcome_name: str,
    top_k: int = 5,
) -> dict[str, list[dict[str, Any]]]:
    if outcome_name not in data_frame.columns:
        return {
            "anomaly_attribution": [],
            "distribution_change_attribution": [],
        }

    numeric = data_frame.apply(pd.to_numeric, errors="coerce")
    numeric = numeric.dropna(axis=1, how="all")
    if outcome_name not in numeric.columns:
        return {
            "anomaly_attribution": [],
            "distribution_change_attribution": [],
        }

    y = numeric[outcome_name].dropna()
    if y.empty:
        return {
            "anomaly_attribution": [],
            "distribution_change_attribution": [],
        }

    aligned = numeric.loc[y.index]
    threshold = y.quantile(0.9)
    anomaly_index = y[y >= threshold].index
    normal_index = y[y < threshold].index

    anomaly_scores = []
    dist_change_scores = []
    half = max(1, len(aligned) // 2)
    first_half = aligned.iloc[:half]
    second_half = aligned.iloc[half:]

    for column in aligned.columns:
        if column == outcome_name:
            continue
        series = aligned[column]
        corr = series.corr(y)
        corr = 0.0 if corr is None or pd.isna(corr) else float(abs(corr))

        anomaly_shift = 0.0
        if len(anomaly_index) > 0 and len(normal_index) > 0:
            anomaly_mean = aligned.loc[anomaly_index, column].mean()
            normal_mean = aligned.loc[normal_index, column].mean()
            if pd.notna(anomaly_mean) and pd.notna(normal_mean):
                anomaly_shift = float(abs(anomaly_mean - normal_mean))

        dist_shift = 0.0
        if not second_half.empty:
            first_mean = first_half[column].mean()
            second_mean = second_half[column].mean()
            if pd.notna(first_mean) and pd.notna(second_mean):
                dist_shift = float(abs(second_mean - first_mean))

        anomaly_scores.append(
            {
                "variable": column,
                "score": anomaly_shift * corr,
                "details": "Anomaly mean shift x |corr(var, outcome)|",
            }
        )
        dist_change_scores.append(
            {
                "variable": column,
                "score": dist_shift * corr,
                "details": "Temporal distribution shift x |corr(var, outcome)|",
            }
        )

    anomaly_scores.sort(key=lambda item: item["score"], reverse=True)
    dist_change_scores.sort(key=lambda item: item["score"], reverse=True)

    return {
        "anomaly_attribution": anomaly_scores[:top_k],
        "distribution_change_attribution": dist_change_scores[:top_k],
    }
