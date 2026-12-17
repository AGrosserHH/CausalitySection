from .workspace.llm import ConsentRequired, llm_configured, llm_problem
import logging
import math
import os
import re

import networkx as nx
import pandas as pd
from django.core.files.base import ContentFile
from django.db import transaction
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from .agent_service import (
    apply_cleaning_plan,
    build_profile_summary_for_prompt,
    check_identifiability,
    compare_model_variants,
    profile_data_frame,
    recommend_estimator,
    suggest_causal_model,
    suggest_cleaning_plan,
)
from .models import CausalEdge, CausalGraph, EdgeEvidence, Variable
from .openai_service import suggest_edges_with_openai, suggest_model_with_openai
from .reading import read_csv_file
from .serializers import (
    AgentApplyCleaningRequestSerializer,
    AgentApplyCleaningResponseSerializer,
    AgentCompareModelsRequestSerializer,
    AgentCompareModelsResponseSerializer,
    AgentEstimatePlanRequestSerializer,
    AgentEstimatePlanResponseSerializer,
    AgentProfileRequestSerializer,
    AgentProfileResponseSerializer,
    AgentSuggestCleaningRequestSerializer,
    AgentSuggestCleaningResponseSerializer,
    AgentSuggestModelRequestSerializer,
    AgentSuggestModelResponseSerializer,
    AssessQueryRequestSerializer,
    AssessQueryResponseSerializer,
    CausalInferenceRequestSerializer,
    CausalInferenceResponseSerializer,
    GraphDetailsResponseSerializer,
    OpenAIDraftGraphRequestSerializer,
    OpenAIDraftGraphResponseSerializer,
    OpenAISuggestEdgesRequestSerializer,
    OpenAISuggestEdgesResponseSerializer,
    RobustnessDashboardRequestSerializer,
    RobustnessDashboardResponseSerializer,
    RootCauseRequestSerializer,
    RootCauseResponseSerializer,
    SaveGraphRequestSerializer,
    SaveGraphResponseSerializer,
    TimeSeriesAnalysisRequestSerializer,
    TimeSeriesAnalysisResponseSerializer,
    UploadCsvResponseSerializer,
    WhatIfRequestSerializer,
    WhatIfResponseSerializer,
)
from .services import (
    analyze_time_series_graph,
    assess_overlap,
    build_admissibility_summary,
    build_dot_graph,
    compute_confounder_sensitivity_sweep,
    compute_root_cause_attributions,
    compute_simple_counterfactual,
    derive_graph_hypotheses,
    edge_status_from_evidence,
    estimate_effect,
    get_causal_model_class,
    generate_graph_image,
    judge_refutations,
    adjustment_variables,
    identify_query,
    outcome_causes_beside,
    prepare_query_data,
    rejection_reasons,
    select_baseline,
    run_estimator_comparison,
    run_refutations_and_sensitivity,
    select_estimation_method,
    summarize_graph_copilot,
    summarize_robustness,
    variable_coding_notes,
    verify_proposed_edges,
)
from .workspace.core import json_ready

logger = logging.getLogger("causal")


def _effective_dataset_path(graph):
    """Prefer the agent-cleaned dataset when one exists; fall back to the raw upload."""
    if graph.cleaned_file:
        cleaned_path = graph.cleaned_file.path
        if os.path.exists(cleaned_path):
            return cleaned_path, "cleaned"
    if graph.data_file:
        return graph.data_file.path, "raw"
    return None, None


def _read_effective_dataframe(graph):
    """Load the graph's dataset (cleaned copy preferred). Returns (df, source, error_response)."""
    dataset_path, source = _effective_dataset_path(graph)
    if dataset_path is None:
        return None, None, Response({"error": "No dataset file linked to graph."}, status=400)
    if not os.path.exists(dataset_path):
        return None, None, Response(
            {"error": f"Dataset file not found: {os.path.basename(dataset_path)}"},
            status=400,
        )
    try:
        data_frame = read_csv_file(dataset_path)
    except ConsentRequired:
        raise
    except Exception as exc:
        return None, None, Response({"error": f"Failed to read dataset: {exc}"}, status=400)
    return data_frame, source, None


CYCLE_MESSAGE = "The causal graph contains cycles (must be a DAG)."


def _query_rows(graph, raw_data_frame, *names):
    """The rows that have a value for the variables asked about: (as loaded, as numbers, what was
    left out, error response)."""
    try:
        usable, data_frame, sample = prepare_query_data(raw_data_frame, names)
    except ValueError as exc:
        return None, None, None, Response({"error": str(exc)}, status=400)
    for step in graph.cleaning_plan or []:
        filled = re.match(r"Imputed (\d+) value", str(step.get("detail") or ""))
        if step.get("column") in names and filled and int(filled[1]):
            sample["notes"].append(
                f"{filled[1]} missing values of {step['column']} were filled in by a cleaning step and count as observed. "
                "Filled values of a treatment or outcome pull the estimate towards zero; without that step these rows "
                "would be left out."
            )
    return usable, data_frame, sample, None


def _rejected(serializer, reasons):
    """The answer to a question the identification checks reject, unless it was asked as exploratory."""
    if not reasons or serializer.validated_data.get("exploratory"):
        return None
    return Response(
        {
            "error": " ".join(reasons) + " No estimate was calculated.",
            "code": "query_rejected",
            "reasons": reasons,
        },
        status=400,
    )


def _roles_problem(treatment_name, outcome_name):
    """Why these two variables are no query, or an empty string."""
    if treatment_name == outcome_name:
        return "Treatment and outcome must be two different variables."
    return ""


def _canvas_edges_context(graph):
    """Describe the graph the user has built on the canvas, for LLM prompts."""
    existing_edges = list(
        CausalEdge.objects.filter(graph=graph).select_related("source", "target")
    )
    if not existing_edges:
        return ""
    edge_lines = ", ".join(
        f"{edge.source.name}->{edge.target.name}" + (" (locked)" if edge.manual_lock else "")
        for edge in existing_edges
    )
    return (
        "The user has already built this causal graph on the canvas; treat it as the "
        f"current working model and suggest complementary or corrected edges: {edge_lines}."
    )


def _first_error(errors):
    if isinstance(errors, list) and errors:
        return _first_error(errors[0])
    if isinstance(errors, dict):
        first_key = next(iter(errors), None)
        if first_key is None:
            return "Invalid request data."
        return _first_error(errors[first_key])
    return str(errors)


@api_view(["POST"])
@parser_classes([MultiPartParser, FormParser])
def upload_csv(request):
    file_obj = request.FILES.get("file")
    if not file_obj:
        return Response({"error": "No file provided."}, status=400)

    if not file_obj.name.lower().endswith(".csv"):
        return Response({"error": "Only CSV files are accepted."}, status=400)

    graph = CausalGraph.objects.create(name=f"Graph from {file_obj.name}")
    graph.data_file.save(file_obj.name, file_obj, save=True)

    try:
        data_frame = read_csv_file(graph.data_file.path)
    except ConsentRequired:
        raise
    except Exception as exc:
        return Response({"error": f"Could not parse CSV: {exc}"}, status=400)

    columns = list(data_frame.columns)
    if not columns:
        return Response({"error": "CSV has no columns."}, status=400)

    variables = []
    for column in columns:
        variable = Variable.objects.create(name=column, graph=graph)
        variables.append({"id": variable.id, "name": variable.name})

    preview_data = json_ready(data_frame.head(3).to_dict(orient="records"))
    response_payload = {
        "graph_id": graph.id,
        "graph_name": graph.name,
        "variables": variables,
        "preview": preview_data,
    }
    response_serializer = UploadCsvResponseSerializer(data=response_payload)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data)


@api_view(["GET"])
def get_variables(request):
    variables = Variable.objects.exclude(name__regex=r".*_\d+$")
    names = variables.values_list("name", flat=True).distinct()
    return Response(list(names))


@api_view(["POST"])
def save_graph(request):
    serializer = SaveGraphRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data.get("graph_id")
    name = serializer.validated_data.get("name", "Unnamed Graph")
    nodes = serializer.validated_data.get("nodes", [])
    edges = serializer.validated_data.get("edges", [])

    if graph_id:
        try:
            graph = CausalGraph.objects.get(id=graph_id)
            graph.name = name
        except CausalGraph.DoesNotExist:
            return Response({"error": "Graph not found."}, status=404)
    else:
        graph = CausalGraph.objects.create(name=name)

    # Check the whole request before anything is written. Returning an error from inside the
    # transaction commits it: a rejected request used to leave the graph without its edges.
    variables = {variable.name: variable for variable in graph.variables.all()}
    node_positions = {}
    for node in nodes:
        if node["name"] not in variables:
            return Response({"error": f"Variable '{node['name']}' not found in this graph."}, status=400)
        position = node.get("position")
        if position:
            node_positions[node["name"]] = {"x": float(position["x"]), "y": float(position["y"])}
    for edge in edges:
        if edge["source"] not in variables or edge["target"] not in variables:
            return Response(
                {"error": f"Variable '{edge['source']}' or '{edge['target']}' not found in this graph."},
                status=400,
            )

    try:
        with transaction.atomic():
            graph.name = name
            graph.node_positions = node_positions
            graph.save(update_fields=["name", "node_positions"])

            graph.edges.all().delete()

            for edge in edges:
                source_var, target_var = variables[edge["source"]], variables[edge["target"]]
                directed = edge["directed"]

                edge_object = CausalEdge.objects.create(
                    graph=graph,
                    source=source_var,
                    target=target_var,
                    directed=directed,
                    manual_lock=bool(edge.get("manual_lock", False)),
                )

                evidence_items = edge.get("evidence", [])
                if not evidence_items:
                    evidence_items = [
                        {
                            "evidence_type": "manual",
                            "status": "supported",
                            "details": {"reason": "User-authored edge"},
                        }
                    ]

                for evidence_item in evidence_items:
                    evidence_type = str(evidence_item.get("evidence_type", "manual"))
                    status_value = str(evidence_item.get("status", "supported"))
                    if evidence_type not in {
                        "semantic_prior",
                        "ci_test",
                        "score_search",
                        "temporal_prior",
                        "manual",
                        "llm",
                    }:
                        evidence_type = "manual"
                    if status_value not in {"supported", "weak", "rejected", "conflict"}:
                        status_value = "supported"

                    EdgeEvidence.objects.create(
                        edge=edge_object,
                        evidence_type=evidence_type,
                        status=status_value,
                        score=evidence_item.get("score"),
                        details=evidence_item.get("details", {}),
                    )
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("Failed to save graph edges")
        return Response({"error": f"Failed to save graph: {exc}"}, status=400)

    response_serializer = SaveGraphResponseSerializer(
        data={"message": "Graph saved", "graph_id": graph.id}
    )
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data)


@api_view(["GET", "POST"])
def causal_inference(request):
    if request.method == "GET":
        return Response(
            {
                "detail": "Use POST to run inference.",
                "required_fields": ["graph_id", "treatment", "outcome"],
                "optional_fields": ["method_name"],
            },
            status=200,
        )

    serializer = CausalInferenceRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    treatment_id = serializer.validated_data["treatment"]
    outcome_id = serializer.validated_data["outcome"]
    requested_method = serializer.validated_data.get("method_name")

    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    data_frame, _dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return error_response

    try:
        treatment_var = Variable.objects.get(id=treatment_id, graph=graph)
        outcome_var = Variable.objects.get(id=outcome_id, graph=graph)
    except Variable.DoesNotExist:
        return Response(
            {"error": "Treatment or outcome variable was not found in the graph."},
            status=400,
        )

    treatment_name = treatment_var.name
    outcome_name = outcome_var.name

    problem = _roles_problem(treatment_name, outcome_name)
    if problem:
        return Response({"error": problem}, status=400)

    raw_data_frame, data_frame, sample, error_response = _query_rows(graph, data_frame, treatment_name, outcome_name)
    if error_response is not None:
        return error_response

    if treatment_name not in data_frame.columns or outcome_name not in data_frame.columns:
        return Response(
            {"error": "Treatment or outcome variable not found in dataset."},
            status=400,
        )

    edges = CausalEdge.objects.filter(graph_id=graph_id)
    if not edges.exists():
        return Response({"error": "No causal graph found for the given graph_id."}, status=404)

    edge_list = [(edge.source.name, edge.target.name) for edge in edges]
    dot_graph, directed_graph, node_names = build_dot_graph(edge_list)

    if treatment_name not in node_names or outcome_name not in node_names:
        return Response(
            {"error": "Treatment or outcome is not a node in the causal graph."},
            status=400,
        )

    missing_columns = [name for name in node_names if name not in data_frame.columns]
    if missing_columns:
        return Response(
            {
                "error": (
                    "Variables from graph not found in dataset: "
                    + ", ".join(sorted(missing_columns))
                )
            },
            status=400,
        )

    if not nx.is_directed_acyclic_graph(directed_graph):
        return Response(
            {"error": CYCLE_MESSAGE},
            status=400,
        )

    try:
        identified = identify_query(data_frame, treatment_name, outcome_name, dot_graph)
        reasons = rejection_reasons(
            data_frame, directed_graph, treatment_name, outcome_name, adjustment_variables(identified["estimand"])
        )
        error_response = _rejected(serializer, reasons)
        if error_response is not None:
            return error_response
        inference_result = estimate_effect(
            data_frame,
            treatment_name,
            outcome_name,
            dot_graph,
            requested_method,
            identified=identified,
        )
        graph_image_url = generate_graph_image(
            int(graph_id), directed_graph, treatment_name, outcome_name
        )
    except ImportError:
        return Response({"error": "DoWhy library is not installed on the server."}, status=500)
    except ValueError as exc:
        return Response({"error": str(exc)}, status=400)
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("Causal inference failed")
        return Response({"error": f"Causal inference failed: {exc}"}, status=400)

    response_payload = {
        "estimated_effect": float(inference_result["estimated_effect"]),
        "method_name": inference_result["method_name"],
        "graph_image": graph_image_url,
        "estimand_string": inference_result["estimand_string"],
        # Text columns were turned into numbers before estimation; say how, because for
        # more than two categories the coding decides what the number means.
        "variable_coding": variable_coding_notes(
            raw_data_frame, data_frame, treatment_name, outcome_name, other_names=list(node_names)
        ),
        "sample": sample,
        "exploratory": bool(reasons),
        "exploratory_reasons": reasons,
    }
    response_serializer = CausalInferenceResponseSerializer(data=response_payload)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def openai_suggest_edges(request):
    serializer = OpenAISuggestEdgesRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    if llm_problem():
        return Response({"error": llm_problem()}, status=400)

    variables = serializer.validated_data["variables"]
    context = serializer.validated_data.get("context", "")
    max_edges = serializer.validated_data.get("max_edges", 10)

    try:
        edges = suggest_edges_with_openai(variables=variables, context=context, max_edges=max_edges)
    except ImportError:
        return Response({"error": "OpenAI package is not installed on the server."}, status=500)
    except ValueError as exc:
        return Response({"error": str(exc)}, status=400)
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("LLM edge suggestion failed")
        return Response({"error": f"LLM request failed: {exc}"}, status=502)

    response_serializer = OpenAISuggestEdgesResponseSerializer(data={"edges": edges})
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def openai_draft_graph(request):
    serializer = OpenAIDraftGraphRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    if llm_problem():
        return Response({"error": llm_problem()}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    context = serializer.validated_data.get("context", "")
    max_edges = serializer.validated_data.get("max_edges", 10)

    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    data_frame, _dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return error_response

    variable_names = list(graph.variables.values_list("name", flat=True))
    if len(variable_names) < 2:
        return Response({"error": "At least two variables are required."}, status=400)

    canvas_context = _canvas_edges_context(graph)
    if canvas_context:
        context = f"{context}\n\n{canvas_context}" if context else canvas_context

    try:
        proposed_edges = suggest_edges_with_openai(
            variables=variable_names,
            context=context,
            max_edges=max_edges,
        )
        verified_edges = verify_proposed_edges(data_frame, proposed_edges)
        hypotheses = derive_graph_hypotheses(variable_names, verified_edges)
    except ImportError:
        return Response({"error": "OpenAI package is not installed on the server."}, status=500)
    except ValueError as exc:
        return Response({"error": str(exc)}, status=400)
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("LLM draft graph failed")
        return Response({"error": f"LLM draft failed: {exc}"}, status=502)

    response_payload = {
        "edges": verified_edges,
        "confounder_candidates": hypotheses["confounder_candidates"],
        "iv_candidates": hypotheses["iv_candidates"],
        "missing_confounder_hypotheses": hypotheses["missing_confounder_hypotheses"],
        "summary": summarize_graph_copilot(verified_edges),
    }
    response_serializer = OpenAIDraftGraphResponseSerializer(data=response_payload)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["GET"])
def graph_details(request, graph_id: int):
    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    variable_map = {variable.name: variable for variable in graph.variables.all()}
    stored_positions = graph.node_positions or {}
    edge_payloads = []
    referenced_names = set(stored_positions.keys())
    for edge in graph.edges.select_related("source", "target").prefetch_related("evidences").all():
        referenced_names.add(edge.source.name)
        referenced_names.add(edge.target.name)
        evidence_items = [
            {
                "evidence_type": evidence.evidence_type,
                "status": evidence.status,
                "score": evidence.score,
                "details": evidence.details,
            }
            for evidence in edge.evidences.all()
        ]
        edge_payloads.append(
            {
                "source": edge.source.name,
                "target": edge.target.name,
                "directed": edge.directed,
                "manual_lock": edge.manual_lock,
                "status": edge_status_from_evidence(evidence_items),
                "evidence": evidence_items,
            }
        )

    node_payloads = []
    for variable_name in sorted(referenced_names):
        variable = variable_map.get(variable_name)
        if not variable:
            continue

        node_payloads.append(
            {
                "id": variable.id,
                "name": variable.name,
                "position": stored_positions.get(variable.name),
            }
        )

    response_serializer = GraphDetailsResponseSerializer(
        data={
            "graph_id": graph.id,
            "nodes": node_payloads,
            "edges": edge_payloads,
        }
    )
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def assess_query(request):
    serializer = AssessQueryRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    treatment_id = serializer.validated_data["treatment"]
    outcome_id = serializer.validated_data["outcome"]
    estimand = serializer.validated_data["estimand"]

    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    data_frame, _dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return error_response

    try:
        treatment_var = Variable.objects.get(id=treatment_id, graph=graph)
        outcome_var = Variable.objects.get(id=outcome_id, graph=graph)
    except Variable.DoesNotExist:
        return Response({"error": "Treatment or outcome variable was not found in the graph."}, status=400)

    problem = _roles_problem(treatment_var.name, outcome_var.name)
    if problem:
        return Response({"error": problem}, status=400)

    _raw, data_frame, sample, error_response = _query_rows(graph, data_frame, treatment_var.name, outcome_var.name)
    if error_response is not None:
        return error_response

    edges = CausalEdge.objects.filter(graph_id=graph_id)
    if not edges.exists():
        return Response({"error": "No causal graph found for the given graph_id."}, status=404)

    edge_list = [(edge.source.name, edge.target.name) for edge in edges]
    dot_graph, directed_graph, node_names = build_dot_graph(edge_list)

    if treatment_var.name not in node_names or outcome_var.name not in node_names:
        return Response({"error": "Treatment or outcome is not a node in the causal graph."}, status=400)

    if not nx.is_directed_acyclic_graph(directed_graph):
        response_payload = {
            "identifiable": False,
            "selected_estimand": estimand,
            "suggested_method": "",
            "adjustment_set": [],
            "minimal_adjustment_sets": [],
            "iv_candidates": [],
            "frontdoor_variables": [],
            "overlap_ok": None,
            "overlap_status": "not_assessed",
            "overlap_warnings": [],
            "overlap_note": "Not assessed: the graph contains a directed cycle and must be acyclic.",
            "badge": "reject",
            "reasons": ["Identification failed because the graph is not a DAG."],
            "dag_valid": False,
            "sample_size": int(len(data_frame.index)),
            "sample": sample,
            "treatment_variation": None,
            "outcome_variation": None,
            "graph_issues": ["Graph contains a directed cycle."],
            "open_backdoor_paths": [],
            "blocked_paths": [],
            "admissibility_checklist": [
                {
                    "label": "Graph is a DAG",
                    "status": "fail",
                    "details": "Remove cycles before running identification.",
                }
            ],
        }
        response_serializer = AssessQueryResponseSerializer(data=response_payload)
        response_serializer.is_valid(raise_exception=True)
        return Response(response_serializer.data, status=200)

    try:
        model = get_causal_model_class()(
            data=data_frame,
            treatment=treatment_var.name,
            outcome=outcome_var.name,
            graph=dot_graph,
        )
        identified_estimand = model.identify_effect()
    except ConsentRequired:
        raise
    except Exception as exc:
        return Response({"error": f"Identification failed: {exc}"}, status=400)

    if identified_estimand is None:
        response_payload = {
            "identifiable": False,
            "selected_estimand": estimand,
            "suggested_method": "",
            "adjustment_set": [],
            "minimal_adjustment_sets": [],
            "iv_candidates": [],
            "frontdoor_variables": [],
            "overlap_ok": None,
            "overlap_status": "not_assessed",
            "overlap_warnings": [],
            "overlap_note": "Not assessed: the causal effect is not identifiable from the current graph.",
            "badge": "reject",
            "reasons": ["Identification failed."],
            "dag_valid": True,
            "sample_size": int(len(data_frame.index)),
            "sample": sample,
            "treatment_variation": None,
            "outcome_variation": None,
            "graph_issues": [],
            "open_backdoor_paths": [],
            "blocked_paths": [],
            "admissibility_checklist": [],
        }
    else:
        method_name = select_estimation_method(identified_estimand, None) or ""
        # Sorted, so the same graph always reports its sets in the same order.
        adjustment_set = sorted(identified_estimand.get_backdoor_variables() or [])
        iv_candidates = sorted(identified_estimand.get_instrumental_variables() or [])
        frontdoor_variables = sorted(identified_estimand.get_frontdoor_variables() or [])
        admissibility_summary = build_admissibility_summary(
            directed_graph,
            identified_estimand,
            treatment_var.name,
            outcome_var.name,
            data_frame,
        )

        overlap = assess_overlap(data_frame, treatment_var.name, adjustment_set)

        rejected = rejection_reasons(
            data_frame, directed_graph, treatment_var.name, outcome_var.name, adjustment_set, overlap
        )
        if rejected:
            badge = "reject"
            reasons = rejected
        elif not admissibility_summary["adjustment_valid"]:
            badge = "caution"
            reasons = [
                "The adjustment set does not isolate the causal effect: "
                + (
                    "it includes a variable caused by the treatment."
                    if not admissibility_summary["open_backdoor_paths"]
                    else "a non-causal path between treatment and outcome stays open."
                )
            ]
        elif overlap["status"] == "warning":
            badge = "caution"
            reasons = ["The effect is identified under the graph, but overlap is weak.", *overlap["warnings"]]
        elif overlap["status"] == "not_assessed":
            badge = "caution"
            reasons = ["The effect is identified under the graph. Overlap was not assessed.", overlap["note"]]
        elif method_name and (adjustment_set or iv_candidates or frontdoor_variables):
            badge = "trust"
            reasons = ["Identification and admissibility checks passed."]
        else:
            badge = "caution"
            reasons = [
                "The graph draws no common cause of treatment and outcome, so nothing is adjusted "
                "for. The estimate is causal only if no such cause was left out."
            ]
        # Not a reason to reject anything; a rejected question has it in the checklist.
        if sample["large_exclusion"] and badge != "reject":
            if badge == "trust":
                badge = "caution"
                reasons = ["The effect is identified under the graph, but many rows could not be used."]
            reasons = [*reasons, sample["notes"][0]]
        checklist = [
            *admissibility_summary["admissibility_checklist"],
            {
                "label": "Treatment and outcome observed",
                "status": "warn" if sample["excluded"] else "pass",
                "details": sample["notes"][0] if sample["excluded"] else "Every row has a value for both.",
            },
        ]

        response_payload = {
            "identifiable": True,
            "selected_estimand": estimand,
            "suggested_method": method_name,
            "adjustment_set": adjustment_set,
            "minimal_adjustment_sets": admissibility_summary["minimal_adjustment_sets"],
            "iv_candidates": iv_candidates,
            "frontdoor_variables": frontdoor_variables,
            # Null where overlap was not assessed, which is not the same as no problem found.
            "overlap_ok": {"ok": True, "not_assessed": None}.get(overlap["status"], False),
            "overlap_status": overlap["status"],
            "overlap_warnings": overlap["warnings"],
            "overlap_note": overlap["note"],
            "badge": badge,
            "reasons": reasons,
            "dag_valid": admissibility_summary["dag_valid"],
            "sample_size": admissibility_summary["sample_size"],
            "treatment_variation": admissibility_summary["treatment_variation"],
            "outcome_variation": admissibility_summary["outcome_variation"],
            "graph_issues": admissibility_summary["graph_issues"],
            "causal_paths": admissibility_summary["causal_paths"],
            "open_backdoor_paths": admissibility_summary["open_backdoor_paths"],
            "blocked_paths": admissibility_summary["blocked_paths"],
            "admissibility_checklist": checklist,
            "sample": sample,
        }

    response_serializer = AssessQueryResponseSerializer(data=response_payload)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


def _load_graph_dataset_and_nodes(graph_id: int):
    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return None, None, None, Response({"error": "Graph not found."}, status=404)

    raw_data_frame, _dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return None, None, None, error_response

    edges = CausalEdge.objects.filter(graph_id=graph_id)
    if not edges.exists():
        return None, None, None, Response({"error": "No causal graph found for the given graph_id."}, status=404)

    edge_list = [(edge.source.name, edge.target.name) for edge in edges]
    dot_graph, directed_graph, node_names = build_dot_graph(edge_list)
    return graph, raw_data_frame, (dot_graph, directed_graph, node_names), None


def _query_error(directed_graph, node_names, treatment_name, outcome_name):
    """The reason an effect of one variable on the other cannot be estimated, or None."""
    message = _roles_problem(treatment_name, outcome_name)
    if not message and not {treatment_name, outcome_name} <= set(node_names):
        message = "Treatment or outcome is not a node in the causal graph."
    if not message and not nx.is_directed_acyclic_graph(directed_graph):
        message = CYCLE_MESSAGE
    return Response({"error": message}, status=400) if message else None


@api_view(["POST"])
def robustness_dashboard(request):
    serializer = RobustnessDashboardRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    treatment_id = serializer.validated_data["treatment"]
    outcome_id = serializer.validated_data["outcome"]
    requested_estimators = serializer.validated_data.get("estimators") or []

    graph, loaded_frame, graph_data, error_response = _load_graph_dataset_and_nodes(graph_id)
    if error_response is not None:
        return error_response
    dot_graph, directed_graph, node_names = graph_data

    try:
        treatment_var = Variable.objects.get(id=treatment_id, graph=graph)
        outcome_var = Variable.objects.get(id=outcome_id, graph=graph)
    except Variable.DoesNotExist:
        return Response({"error": "Treatment or outcome variable was not found in the graph."}, status=400)

    error_response = _query_error(directed_graph, node_names, treatment_var.name, outcome_var.name)
    if error_response is not None:
        return error_response

    raw_data_frame, data_frame, sample, error_response = _query_rows(
        graph, loaded_frame, treatment_var.name, outcome_var.name
    )
    if error_response is not None:
        return error_response

    try:
        model = get_causal_model_class()(
            data=data_frame,
            treatment=treatment_var.name,
            outcome=outcome_var.name,
            graph=dot_graph,
        )
        identified_estimand = model.identify_effect()
    except ConsentRequired:
        raise
    except Exception as exc:
        return Response({"error": f"Failed to build causal model: {exc}"}, status=400)

    if identified_estimand is None:
        return Response({"error": "Causal effect not identifiable for this query."}, status=400)

    adjustment_set = adjustment_variables(identified_estimand)
    reasons = rejection_reasons(data_frame, directed_graph, treatment_var.name, outcome_var.name, adjustment_set)
    error_response = _rejected(serializer, reasons)
    if error_response is not None:
        return error_response

    method_names = requested_estimators or [
        "backdoor.linear_regression",
        "backdoor.propensity_score_matching",
        "backdoor.propensity_score_weighting",
    ]

    # Propensity methods compare two groups. With any other treatment they cannot run, so
    # say that up front and point to the path that can, without calling it a failure.
    treatment_values = int(pd.Series(data_frame[treatment_var.name]).nunique(dropna=True))
    estimator_comparison = run_estimator_comparison(
        model, identified_estimand, method_names, treatment_name=treatment_var.name, treatment_values=treatment_values,
    )
    successful = select_baseline(estimator_comparison)
    baseline_method = successful["method_name"] if successful else ""

    baseline_estimate = None
    baseline_value = None
    if baseline_method:
        try:
            baseline_estimate = model.estimate_effect(identified_estimand, method_name=baseline_method)
            baseline_value = getattr(baseline_estimate, "value", None)
            if baseline_value is None:
                baseline_value = getattr(baseline_estimate, "estimate", None)
            baseline_value = float(baseline_value) if baseline_value is not None else None
            if baseline_value is None or not math.isfinite(baseline_value):
                raise ValueError("The baseline estimate is not a finite number.")
        except Exception:
            baseline_estimate = None
            baseline_value = None

    if baseline_estimate is not None:
        refutations, sensitivity = run_refutations_and_sensitivity(
            model,
            identified_estimand,
            baseline_estimate,
            data_frame=data_frame,
            treatment_name=treatment_var.name,
            outcome_name=outcome_var.name,
            baseline_method=baseline_method,
        )
    else:
        refutations = {
            "placebo_treatment": {"status": "error", "summary": "No baseline estimate available.", "p_value": None},
            "dummy_outcome": {"status": "error", "summary": "No baseline estimate available.", "p_value": None},
            "random_common_cause": {"status": "error", "summary": "No baseline estimate available.", "p_value": None},
            "data_subsample": {"status": "error", "summary": "No baseline estimate available.", "p_value": None},
        }
        sensitivity = {
            "partial_r2": {"status": "error", "summary": "No baseline estimate available.", "p_value": None},
        }

    sweep = compute_confounder_sensitivity_sweep(
        data_frame,
        treatment_var.name,
        outcome_var.name,
        adjustment_set,
        baseline_value,
        effect_modifiers=outcome_causes_beside(model),
        baseline_method=baseline_method,
    )
    sensitivity["confounder_sweep"] = {
        "status": "ok" if sweep["points"] else "unavailable",
        "summary": sweep["note"],
        "p_value": None,
        "estimated_effect": None,
        "delta": None,
        "robustness_value": sweep["robustness_value"],
        "t_value": sweep["t_value"],
        # The one regression behind the curve, the standard error and the robustness value.
        "model": sweep["model"],
    }
    judge_refutations(refutations, baseline_value, sweep["standard_error"], sweep["unit_standard_error"])

    diagnostics, sensitivity_points, robustness_score = summarize_robustness(
        estimator_comparison,
        refutations,
        sensitivity,
        baseline_value,
        sensitivity_points=sweep["points"],
        standard_error=sweep["standard_error"],
        baseline_method=baseline_method,
    )

    response_payload = {
        "baseline_method": baseline_method,
        "baseline_estimate": baseline_value,
        "estimator_comparison": estimator_comparison,
        "refutations": refutations,
        "sensitivity": sensitivity,
        "diagnostics": diagnostics,
        "sensitivity_points": sensitivity_points,
        "robustness_score": robustness_score,
        "variable_coding": variable_coding_notes(
            raw_data_frame, data_frame, treatment_var.name, outcome_var.name, other_names=list(node_names)
        ),
        "sample": sample,
        "exploratory": bool(reasons),
        "exploratory_reasons": reasons,
    }
    response_serializer = RobustnessDashboardResponseSerializer(data=response_payload)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def time_series_analysis(request):
    serializer = TimeSeriesAnalysisRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    time_column = serializer.validated_data["time_column"]
    entity_column = serializer.validated_data.get("entity_column", "")
    window_count = serializer.validated_data.get("window_count", 4)
    max_lag = serializer.validated_data.get("max_lag", 3)

    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    raw_data_frame, _dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return error_response

    edges = CausalEdge.objects.filter(graph_id=graph_id)
    if not edges.exists():
        return Response({"error": "No causal graph found for the given graph_id."}, status=404)

    edge_list = [(edge.source.name, edge.target.name) for edge in edges]

    try:
        response_payload = analyze_time_series_graph(
            raw_data_frame=raw_data_frame,
            edges=edge_list,
            time_column=time_column,
            entity_column=entity_column,
            window_count=window_count,
            max_lag=max_lag,
        )
    except ValueError as exc:
        return Response({"error": str(exc)}, status=400)
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("Time-series analysis failed")
        return Response({"error": f"Time-series analysis failed: {exc}"}, status=400)

    response_payload.pop("temporal_hints", None)
    response_serializer = TimeSeriesAnalysisResponseSerializer(data=response_payload)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def what_if_analysis(request):
    serializer = WhatIfRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    treatment_id = serializer.validated_data["treatment"]
    outcome_id = serializer.validated_data["outcome"]
    treatment_value = serializer.validated_data["treatment_value"]

    graph, loaded_frame, graph_data, error_response = _load_graph_dataset_and_nodes(graph_id)
    if error_response is not None:
        return error_response
    dot_graph, directed_graph, node_names = graph_data

    try:
        treatment_var = Variable.objects.get(id=treatment_id, graph=graph)
        outcome_var = Variable.objects.get(id=outcome_id, graph=graph)
    except Variable.DoesNotExist:
        return Response({"error": "Treatment or outcome variable was not found in the graph."}, status=400)

    error_response = _query_error(directed_graph, node_names, treatment_var.name, outcome_var.name)
    if error_response is not None:
        return error_response

    _raw, data_frame, sample, error_response = _query_rows(
        graph, loaded_frame, treatment_var.name, outcome_var.name
    )
    if error_response is not None:
        return error_response

    estimated_ate = None
    method_name = ""
    problem = ""
    reasons = []
    try:
        model = get_causal_model_class()(
            data=data_frame,
            treatment=treatment_var.name,
            outcome=outcome_var.name,
            graph=dot_graph,
        )
        identified_estimand = model.identify_effect()
        if identified_estimand is not None:
            reasons = rejection_reasons(
                data_frame, directed_graph, treatment_var.name, outcome_var.name,
                adjustment_variables(identified_estimand),
            )
            error_response = _rejected(serializer, reasons)
            if error_response is not None:
                return error_response
            method_name = select_estimation_method(identified_estimand, None) or ""
            if method_name:
                estimate = model.estimate_effect(identified_estimand, method_name=method_name)
                value = getattr(estimate, "value", None)
                if value is not None and math.isfinite(float(value)):
                    estimated_ate = float(value)
    except Exception as exc:
        logger.exception("What-if estimation failed")
        problem = str(exc)

    response_payload = compute_simple_counterfactual(
        data_frame=data_frame,
        treatment_name=treatment_var.name,
        outcome_name=outcome_var.name,
        estimated_ate=estimated_ate,
        treatment_value=float(treatment_value),
    )
    if problem:
        response_payload["note"] = f"The effect could not be estimated: {problem}"
    response_payload.update(
        method_name=method_name, sample=sample, exploratory=bool(reasons), exploratory_reasons=reasons
    )
    response_serializer = WhatIfResponseSerializer(data=response_payload)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def root_cause_analysis(request):
    serializer = RootCauseRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    outcome_id = serializer.validated_data["outcome"]

    graph, loaded_frame, _graph_data, error_response = _load_graph_dataset_and_nodes(graph_id)
    if error_response is not None:
        return error_response

    try:
        outcome_var = Variable.objects.get(id=outcome_id, graph=graph)
    except Variable.DoesNotExist:
        return Response({"error": "Outcome variable was not found in the graph."}, status=400)

    raw_data_frame, data_frame, sample, error_response = _query_rows(graph, loaded_frame, outcome_var.name)
    if error_response is not None:
        return error_response

    attributions = compute_root_cause_attributions(data_frame, outcome_var.name, raw_frame=raw_data_frame)
    attributions["sample"] = sample
    response_serializer = RootCauseResponseSerializer(data=attributions)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def agent_profile(request):
    serializer = AgentProfileRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    data_frame, dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return error_response

    try:
        profile = profile_data_frame(data_frame)
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("Data profiling failed")
        return Response({"error": f"Data profiling failed: {exc}"}, status=400)

    response_payload = {
        "graph_id": graph.id,
        "dataset_source": dataset_source,
        **profile,
    }
    response_serializer = AgentProfileResponseSerializer(data=response_payload)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def agent_suggest_cleaning(request):
    serializer = AgentSuggestCleaningRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    data_frame, dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return error_response

    try:
        profile = profile_data_frame(data_frame)
        steps = suggest_cleaning_plan(profile)
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("Cleaning-plan suggestion failed")
        return Response({"error": f"Cleaning-plan suggestion failed: {exc}"}, status=400)

    response_serializer = AgentSuggestCleaningResponseSerializer(
        data={"graph_id": graph.id, "dataset_source": dataset_source, "steps": steps}
    )
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def agent_apply_cleaning(request):
    serializer = AgentApplyCleaningRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    steps = serializer.validated_data["steps"]
    if not steps:
        return Response({"error": "No cleaning steps were provided."}, status=400)

    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    data_frame, _dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return error_response

    row_count_before = int(len(data_frame.index))
    column_count_before = int(len(data_frame.columns))
    columns_before = [str(name) for name in data_frame.columns]

    try:
        cleaned_frame, applied_steps = apply_cleaning_plan(data_frame, steps)
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("Applying cleaning plan failed")
        return Response({"error": f"Applying cleaning plan failed: {exc}"}, status=400)

    columns_after = [str(name) for name in cleaned_frame.columns]
    dropped_columns = [name for name in columns_before if name not in columns_after]

    # Everything that can fail happens before the old cleaned copy is given up, and an error undoes
    # all of it. A step that is reported as failed must not have been applied: log-transforming a
    # column again on the second attempt gives the logarithm of a logarithm.
    previous_name = graph.cleaned_file.name if graph.cleaned_file else ""
    storage = graph.cleaned_file.storage
    stored_name = ""
    try:
        csv_bytes = cleaned_frame.to_csv(index=False).encode("utf-8")
        preview = json_ready(cleaned_frame.head(3).to_dict(orient="records"))
        with transaction.atomic():
            graph.cleaned_file.save(f"graph_{graph.id}_cleaned.csv", ContentFile(csv_bytes), save=False)
            stored_name = graph.cleaned_file.name
            graph.cleaning_plan = list(graph.cleaning_plan or []) + applied_steps
            if dropped_columns:
                graph.variables.filter(name__in=dropped_columns).delete()
                graph.node_positions = {
                    name: position for name, position in (graph.node_positions or {}).items()
                    if name not in dropped_columns
                }
            graph.save(update_fields=["cleaned_file", "cleaning_plan", "node_positions"])
            response_serializer = AgentApplyCleaningResponseSerializer(
                data={
                    "graph_id": graph.id,
                    "cleaned_file": stored_name,
                    "applied_steps": applied_steps,
                    "row_count_before": row_count_before,
                    "row_count_after": int(len(cleaned_frame.index)),
                    "column_count_before": column_count_before,
                    "column_count_after": int(len(cleaned_frame.columns)),
                    "dropped_columns": dropped_columns,
                    "variables": [
                        {"id": variable.id, "name": variable.name}
                        for variable in graph.variables.order_by("id")
                    ],
                    "preview": preview,
                }
            )
            response_serializer.is_valid(raise_exception=True)
            response_data = response_serializer.data
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("Failed to persist cleaned dataset")
        if stored_name:
            storage.delete(stored_name)
        return Response({"error": f"Failed to persist cleaned dataset: {exc}"}, status=400)

    if previous_name and previous_name != stored_name:
        try:
            storage.delete(previous_name)
        except OSError:
            # Tracked as a file of this session, so it goes with the session at the latest.
            logger.warning("Could not delete the previous cleaned copy %s", previous_name)
    return Response(response_data, status=200)


@api_view(["POST"])
def agent_suggest_model(request):
    serializer = AgentSuggestModelRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    context = serializer.validated_data.get("context", "")
    max_edges = serializer.validated_data.get("max_edges", 12)
    excluded_variables = serializer.validated_data.get("excluded_variables") or []

    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    data_frame, _dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return error_response

    dropped_columns = [name for name in excluded_variables if name in data_frame.columns]
    if dropped_columns:
        data_frame = data_frame.drop(columns=dropped_columns)

    if len(data_frame.columns) < 2:
        return Response({"error": "At least two variables are required."}, status=400)

    canvas_context = _canvas_edges_context(graph)
    if canvas_context:
        context = f"{context}\n\n{canvas_context}" if context else canvas_context
    if dropped_columns:
        exclusion_context = (
            "The user removed these variables from the model on purpose; do not propose "
            f"edges or roles involving them: {', '.join(dropped_columns)}."
        )
        context = f"{context}\n\n{exclusion_context}" if context else exclusion_context

    llm_suggestion = None
    llm_error = ""
    if llm_configured() and request.headers.get("X-Aitiolin-LLM-Mode", "off") == "review":
        try:
            profile = profile_data_frame(data_frame)
            llm_suggestion = suggest_model_with_openai(
                variables=[str(name) for name in data_frame.columns],
                profile_summary=build_profile_summary_for_prompt(profile),
                context=context,
                max_edges=max_edges,
            )
        except ConsentRequired:
            raise
        except Exception as exc:
            logger.exception("LLM model suggestion failed; falling back to heuristics")
            llm_error = f"LLM suggestion failed ({exc}); statistical heuristics were used instead."

    try:
        result = suggest_causal_model(
            data_frame,
            context=context,
            max_edges=max_edges,
            llm_suggestion=llm_suggestion,
        )
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("Causal model suggestion failed")
        return Response({"error": f"Causal model suggestion failed: {exc}"}, status=400)

    if llm_error:
        result["notes"] = [llm_error] + list(result.get("notes", []))

    variable_ids = {variable.name: variable.id for variable in graph.variables.all()}
    for candidate_list in (result["treatment_candidates"], result["outcome_candidates"]):
        for candidate in candidate_list:
            candidate["variable_id"] = variable_ids.get(candidate["name"])

    response_serializer = AgentSuggestModelResponseSerializer(data=result)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def agent_estimate_plan(request):
    """Re-evaluate identifiability and the recommended estimator against the graph
    currently saved from the canvas, so estimates always reflect user edits."""
    serializer = AgentEstimatePlanRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    treatment_id = serializer.validated_data["treatment"]
    outcome_id = serializer.validated_data["outcome"]

    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    data_frame, _dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return error_response

    try:
        treatment_var = Variable.objects.get(id=treatment_id, graph=graph)
        outcome_var = Variable.objects.get(id=outcome_id, graph=graph)
    except Variable.DoesNotExist:
        return Response(
            {"error": "Treatment or outcome variable was not found in the graph."},
            status=400,
        )

    edges = CausalEdge.objects.filter(graph_id=graph_id)
    if not edges.exists():
        return Response({"error": "No causal graph found for the given graph_id."}, status=404)

    problem = _roles_problem(treatment_var.name, outcome_var.name)
    if problem:
        return Response({"error": problem}, status=400)

    edge_list = [(edge.source.name, edge.target.name) for edge in edges]
    _raw, processed, _sample, error_response = _query_rows(graph, data_frame, treatment_var.name, outcome_var.name)
    if error_response is not None:
        return error_response

    try:
        identification = check_identifiability(
            processed, edge_list, treatment_var.name, outcome_var.name
        )
        recommended_estimator = recommend_estimator(
            processed, treatment_var.name, identification.get("adjustment_set", [])
        )
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("Estimate-plan refresh failed")
        return Response({"error": f"Estimate-plan refresh failed: {exc}"}, status=400)

    response_serializer = AgentEstimatePlanResponseSerializer(
        data={
            "identification": identification,
            "recommended_estimator": recommended_estimator,
        }
    )
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)


@api_view(["POST"])
def agent_compare_models(request):
    """Estimate the effect under competing DAG variants derived from the canvas graph
    and report how stable the estimate is across them."""
    serializer = AgentCompareModelsRequestSerializer(data=request.data)
    if not serializer.is_valid():
        return Response({"error": _first_error(serializer.errors)}, status=400)

    graph_id = serializer.validated_data["graph_id"]
    treatment_id = serializer.validated_data["treatment"]
    outcome_id = serializer.validated_data["outcome"]
    requested_method = serializer.validated_data.get("method_name") or None

    try:
        graph = CausalGraph.objects.get(id=graph_id)
    except CausalGraph.DoesNotExist:
        return Response({"error": "Graph not found."}, status=404)

    data_frame, _dataset_source, error_response = _read_effective_dataframe(graph)
    if error_response is not None:
        return error_response

    try:
        treatment_var = Variable.objects.get(id=treatment_id, graph=graph)
        outcome_var = Variable.objects.get(id=outcome_id, graph=graph)
    except Variable.DoesNotExist:
        return Response(
            {"error": "Treatment or outcome variable was not found in the graph."},
            status=400,
        )

    edges = CausalEdge.objects.filter(graph_id=graph_id)
    if not edges.exists():
        return Response({"error": "No causal graph found for the given graph_id."}, status=404)

    edge_list = [(edge.source.name, edge.target.name) for edge in edges]
    dot_graph, directed_graph, node_names = build_dot_graph(edge_list)
    error_response = _query_error(directed_graph, node_names, treatment_var.name, outcome_var.name)
    if error_response is not None:
        return error_response
    _raw, processed, sample, error_response = _query_rows(graph, data_frame, treatment_var.name, outcome_var.name)
    if error_response is not None:
        return error_response

    try:
        identified = identify_query(processed, treatment_var.name, outcome_var.name, dot_graph)
        reasons = rejection_reasons(
            processed, directed_graph, treatment_var.name, outcome_var.name, adjustment_variables(identified["estimand"])
        )
        error_response = _rejected(serializer, reasons)
        if error_response is not None:
            return error_response
        result = compare_model_variants(
            processed,
            edge_list,
            treatment_var.name,
            outcome_var.name,
            requested_method,
        )
    except ConsentRequired:
        raise
    except Exception as exc:
        logger.exception("Model comparison failed")
        return Response({"error": f"Model comparison failed: {exc}"}, status=400)

    result.update(sample=sample, exploratory=bool(reasons), exploratory_reasons=reasons)
    response_serializer = AgentCompareModelsResponseSerializer(data=result)
    response_serializer.is_valid(raise_exception=True)
    return Response(response_serializer.data, status=200)
