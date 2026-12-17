from rest_framework import serializers


class EdgeInputSerializer(serializers.Serializer):
    source = serializers.CharField(max_length=100)
    target = serializers.CharField(max_length=100)
    directed = serializers.BooleanField(required=False, default=True)
    manual_lock = serializers.BooleanField(required=False, default=False)
    evidence = serializers.ListField(child=serializers.DictField(), required=False, default=list)


class NodePositionSerializer(serializers.Serializer):
    x = serializers.FloatField()
    y = serializers.FloatField()


class GraphNodeInputSerializer(serializers.Serializer):
    id = serializers.IntegerField(required=False, allow_null=True)
    name = serializers.CharField(max_length=100)
    position = NodePositionSerializer(required=False, allow_null=True)


class SaveGraphRequestSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField(required=False)
    name = serializers.CharField(required=False, allow_blank=True, default="Unnamed Graph")
    nodes = GraphNodeInputSerializer(many=True, required=False, default=list)
    edges = EdgeInputSerializer(many=True, required=False, default=list)


class QueryRequestSerializer(serializers.Serializer):
    """A question about the effect of one variable on another."""

    graph_id = serializers.IntegerField()
    treatment = serializers.IntegerField()
    outcome = serializers.IntegerField()
    # Calculate although the identification checks reject the question. The answer is then marked.
    exploratory = serializers.BooleanField(required=False, default=False)


class QueryResponseSerializer(serializers.Serializer):
    """What every estimate says about the rows behind it and about a rejected question."""

    # rows, used, excluded, missing per variable, large_exclusion, notes
    sample = serializers.DictField(required=False, default=dict)
    exploratory = serializers.BooleanField(required=False, default=False)
    exploratory_reasons = serializers.ListField(child=serializers.CharField(), required=False, default=list)


class CausalInferenceRequestSerializer(QueryRequestSerializer):
    method_name = serializers.CharField(required=False, allow_blank=True, allow_null=True)


class VariableItemSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()


class UploadCsvResponseSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    graph_name = serializers.CharField()
    variables = VariableItemSerializer(many=True)
    preview = serializers.ListField(child=serializers.DictField(), required=False)


class SaveGraphResponseSerializer(serializers.Serializer):
    message = serializers.CharField()
    graph_id = serializers.IntegerField()


class CausalInferenceResponseSerializer(QueryResponseSerializer):
    estimated_effect = serializers.FloatField()
    method_name = serializers.CharField()
    graph_image = serializers.CharField()
    estimand_string = serializers.CharField()
    variable_coding = serializers.ListField(child=serializers.DictField(), default=list)


class OpenAISuggestEdgesRequestSerializer(serializers.Serializer):
    variables = serializers.ListField(
        child=serializers.CharField(max_length=100),
        min_length=2,
    )
    context = serializers.CharField(required=False, allow_blank=True, default="")
    max_edges = serializers.IntegerField(required=False, min_value=1, max_value=25, default=10)


class SuggestedEdgeSerializer(serializers.Serializer):
    source = serializers.CharField()
    target = serializers.CharField()
    directed = serializers.BooleanField(default=True)
    reason = serializers.CharField(required=False, allow_blank=True)


class OpenAISuggestEdgesResponseSerializer(serializers.Serializer):
    edges = SuggestedEdgeSerializer(many=True)


class EdgeEvidenceSerializer(serializers.Serializer):
    evidence_type = serializers.CharField()
    status = serializers.CharField()
    score = serializers.FloatField(required=False, allow_null=True)
    details = serializers.DictField(required=False)


class GraphEdgeDetailSerializer(serializers.Serializer):
    source = serializers.CharField()
    target = serializers.CharField()
    directed = serializers.BooleanField(default=True)
    manual_lock = serializers.BooleanField(default=False)
    status = serializers.CharField(default="supported")
    evidence = EdgeEvidenceSerializer(many=True)


class GraphNodeDetailSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    position = NodePositionSerializer(required=False, allow_null=True)


class GraphDetailsResponseSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    nodes = GraphNodeDetailSerializer(many=True, required=False, default=list)
    edges = GraphEdgeDetailSerializer(many=True)


class AssessQueryRequestSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    treatment = serializers.IntegerField()
    outcome = serializers.IntegerField()
    estimand = serializers.ChoiceField(choices=["ATE", "ATT", "ATC"], default="ATE")


class AssessQueryResponseSerializer(QueryResponseSerializer):
    identifiable = serializers.BooleanField()
    selected_estimand = serializers.CharField()
    suggested_method = serializers.CharField(allow_blank=True, required=False)
    adjustment_set = serializers.ListField(child=serializers.CharField(), required=False)
    minimal_adjustment_sets = serializers.ListField(
        child=serializers.ListField(child=serializers.CharField()),
        default=list,
    )
    iv_candidates = serializers.ListField(child=serializers.CharField(), required=False)
    frontdoor_variables = serializers.ListField(child=serializers.CharField(), required=False)
    # Null: overlap was not assessed. overlap_status is ok, warning, none or not_assessed.
    overlap_ok = serializers.BooleanField(allow_null=True)
    overlap_status = serializers.CharField(required=False, default="not_assessed")
    overlap_warnings = serializers.ListField(child=serializers.CharField(), default=list)
    overlap_note = serializers.CharField(required=False, allow_blank=True, default="")
    badge = serializers.ChoiceField(choices=["trust", "caution", "reject"])
    reasons = serializers.ListField(child=serializers.CharField(), default=list)
    dag_valid = serializers.BooleanField(default=True)
    sample_size = serializers.IntegerField(required=False, default=0)
    treatment_variation = serializers.FloatField(required=False, allow_null=True)
    outcome_variation = serializers.FloatField(required=False, allow_null=True)
    graph_issues = serializers.ListField(child=serializers.CharField(), default=list)
    causal_paths = serializers.ListField(child=serializers.CharField(), default=list)
    open_backdoor_paths = serializers.ListField(child=serializers.CharField(), default=list)
    blocked_paths = serializers.ListField(child=serializers.CharField(), default=list)
    admissibility_checklist = serializers.ListField(child=serializers.DictField(), default=list)


class OpenAIDraftGraphRequestSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    context = serializers.CharField(required=False, allow_blank=True, default="")
    max_edges = serializers.IntegerField(required=False, min_value=1, max_value=25, default=10)


class DraftedEdgeSerializer(serializers.Serializer):
    source = serializers.CharField()
    target = serializers.CharField()
    directed = serializers.BooleanField(default=True)
    reason = serializers.CharField(required=False, allow_blank=True)
    verification_status = serializers.ChoiceField(choices=["supported", "weak", "rejected", "conflict"])
    verification_score = serializers.FloatField(required=False, allow_null=True)
    confidence = serializers.FloatField(required=False, allow_null=True)
    recommended_action = serializers.CharField(required=False, allow_blank=True)
    verifier_breakdown = serializers.ListField(child=serializers.DictField(), default=list)
    evidence = EdgeEvidenceSerializer(many=True)


class OpenAIDraftGraphResponseSerializer(serializers.Serializer):
    edges = DraftedEdgeSerializer(many=True)
    confounder_candidates = serializers.ListField(child=serializers.CharField(), default=list)
    iv_candidates = serializers.ListField(child=serializers.CharField(), default=list)
    missing_confounder_hypotheses = serializers.ListField(child=serializers.CharField(), default=list)
    summary = serializers.DictField(required=False, default=dict)


class RobustnessDashboardRequestSerializer(QueryRequestSerializer):
    estimators = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        default=list,
    )


class EstimatorComparisonItemSerializer(serializers.Serializer):
    method_name = serializers.CharField()
    estimated_effect = serializers.FloatField(required=False, allow_null=True)
    error = serializers.CharField(required=False, allow_blank=True)
    # ok, error, or not_applicable (the method does not fit this treatment; see note)
    status = serializers.CharField(required=False, allow_blank=True, default="")
    note = serializers.CharField(required=False, allow_blank=True, default="")


class RefutationItemSerializer(serializers.Serializer):
    status = serializers.CharField()
    summary = serializers.CharField(required=False, allow_blank=True)
    p_value = serializers.FloatField(required=False, allow_null=True)
    estimated_effect = serializers.FloatField(required=False, allow_null=True)
    delta = serializers.FloatField(required=False, allow_null=True)


class RobustnessDashboardResponseSerializer(QueryResponseSerializer):
    baseline_method = serializers.CharField(required=False, allow_blank=True)
    baseline_estimate = serializers.FloatField(required=False, allow_null=True)
    estimator_comparison = EstimatorComparisonItemSerializer(many=True)
    refutations = serializers.DictField(child=serializers.DictField())
    sensitivity = serializers.DictField(child=serializers.DictField())
    diagnostics = serializers.ListField(child=serializers.DictField(), default=list)
    sensitivity_points = serializers.ListField(child=serializers.DictField(), default=list)
    robustness_score = serializers.FloatField(required=False, allow_null=True)
    variable_coding = serializers.ListField(child=serializers.DictField(), default=list)


class WhatIfRequestSerializer(QueryRequestSerializer):
    treatment_value = serializers.FloatField()


class WhatIfResponseSerializer(QueryResponseSerializer):
    method_name = serializers.CharField(required=False, allow_blank=True, default="")
    baseline_outcome_mean = serializers.FloatField()
    baseline_treatment_mean = serializers.FloatField()
    estimated_ate = serializers.FloatField(required=False, allow_null=True)
    counterfactual_outcome_mean = serializers.FloatField(required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True)


class RootCauseRequestSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    outcome = serializers.IntegerField()


class AttributionItemSerializer(serializers.Serializer):
    variable = serializers.CharField()
    score = serializers.FloatField()
    details = serializers.CharField(required=False, allow_blank=True)


class RootCauseResponseSerializer(serializers.Serializer):
    # ok, or unavailable with the reason in note
    status = serializers.CharField(required=False, default="ok")
    note = serializers.CharField(required=False, allow_blank=True, default="")
    comparison = serializers.CharField(required=False, allow_blank=True, default="")
    sample = serializers.DictField(required=False, default=dict)
    anomaly_attribution = AttributionItemSerializer(many=True)
    distribution_change_attribution = AttributionItemSerializer(many=True)


class AgentProfileRequestSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()


class AgentProfileResponseSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    dataset_source = serializers.ChoiceField(choices=["raw", "cleaned"])
    row_count = serializers.IntegerField()
    column_count = serializers.IntegerField()
    duplicate_row_count = serializers.IntegerField(required=False, default=0)
    columns = serializers.ListField(child=serializers.DictField(), default=list)
    issues = serializers.ListField(child=serializers.DictField(), default=list)


class AgentSuggestCleaningRequestSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()


class CleaningStepSerializer(serializers.Serializer):
    step_id = serializers.CharField()
    step_type = serializers.CharField()
    column = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    params = serializers.DictField(required=False, default=dict)
    rationale = serializers.CharField(required=False, allow_blank=True, default="")
    severity = serializers.CharField(required=False, allow_blank=True, default="info")
    default_action = serializers.CharField(required=False, allow_blank=True, default="review")


class AgentSuggestCleaningResponseSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    dataset_source = serializers.ChoiceField(choices=["raw", "cleaned"])
    steps = CleaningStepSerializer(many=True)


class AgentApplyCleaningRequestSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    steps = CleaningStepSerializer(many=True)


class AgentApplyCleaningResponseSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    cleaned_file = serializers.CharField()
    applied_steps = serializers.ListField(child=serializers.DictField(), default=list)
    row_count_before = serializers.IntegerField()
    row_count_after = serializers.IntegerField()
    column_count_before = serializers.IntegerField()
    column_count_after = serializers.IntegerField()
    dropped_columns = serializers.ListField(child=serializers.CharField(), default=list)
    variables = VariableItemSerializer(many=True)
    preview = serializers.ListField(child=serializers.DictField(), required=False, default=list)


class AgentSuggestModelRequestSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    context = serializers.CharField(required=False, allow_blank=True, default="")
    max_edges = serializers.IntegerField(required=False, min_value=1, max_value=25, default=12)
    excluded_variables = serializers.ListField(
        child=serializers.CharField(max_length=100),
        required=False,
        default=list,
    )


class RoleCandidateSerializer(serializers.Serializer):
    name = serializers.CharField()
    variable_id = serializers.IntegerField(required=False, allow_null=True)
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class AgentSuggestModelResponseSerializer(serializers.Serializer):
    edges = DraftedEdgeSerializer(many=True)
    treatment_candidates = RoleCandidateSerializer(many=True)
    outcome_candidates = RoleCandidateSerializer(many=True)
    recommended_estimator = serializers.DictField(required=False, default=dict)
    identification = serializers.DictField(required=False, default=dict)
    confounder_candidates = serializers.ListField(child=serializers.CharField(), default=list)
    iv_candidates = serializers.ListField(child=serializers.CharField(), default=list)
    missing_confounder_hypotheses = serializers.ListField(child=serializers.CharField(), default=list)
    summary = serializers.DictField(required=False, default=dict)
    llm_used = serializers.BooleanField(default=False)
    reasoning = serializers.CharField(required=False, allow_blank=True, default="")
    notes = serializers.ListField(child=serializers.CharField(), default=list)


class AgentEstimatePlanRequestSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    treatment = serializers.IntegerField()
    outcome = serializers.IntegerField()


class AgentEstimatePlanResponseSerializer(serializers.Serializer):
    identification = serializers.DictField()
    recommended_estimator = serializers.DictField()


class AgentCompareModelsRequestSerializer(QueryRequestSerializer):
    method_name = serializers.CharField(required=False, allow_blank=True, allow_null=True, default="")


class AgentCompareModelsResponseSerializer(QueryResponseSerializer):
    models = serializers.ListField(child=serializers.DictField(), default=list)
    stability = serializers.DictField(required=False, default=dict)


class TimeSeriesAnalysisRequestSerializer(serializers.Serializer):
    graph_id = serializers.IntegerField()
    time_column = serializers.CharField(max_length=100)
    entity_column = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    window_count = serializers.IntegerField(required=False, min_value=2, max_value=12, default=4)
    max_lag = serializers.IntegerField(required=False, min_value=1, max_value=12, default=3)


class TimeSeriesEdgeStabilitySerializer(serializers.Serializer):
    source = serializers.CharField()
    target = serializers.CharField()
    # The lag most windows chose. Null when several lags were chosen equally often
    # (then best_lag_tied lists them) or when no window could be measured.
    best_lag = serializers.IntegerField(required=False, allow_null=True)
    best_lag_tied = serializers.ListField(child=serializers.IntegerField(), default=list)
    lag_counts = serializers.DictField(child=serializers.IntegerField(), default=dict)
    window_lags = serializers.ListField(child=serializers.IntegerField(allow_null=True), default=list)
    window_directions = serializers.ListField(child=serializers.IntegerField(allow_null=True), default=list)
    # Null where too few windows held enough observations: no evidence is not zero association.
    mean_strength = serializers.FloatField(allow_null=True)
    stability = serializers.FloatField(allow_null=True)
    direction_consistency = serializers.FloatField(allow_null=True)
    window_strengths = serializers.ListField(child=serializers.FloatField(allow_null=True), default=list)
    valid_windows = serializers.IntegerField(required=False, default=0)
    # Probability of an association at least this strong between unrelated series, corrected
    # for the number of lags tried.
    chance_p = serializers.FloatField(required=False, allow_null=True)
    # supported, weak, rejected, within_chance, direction_unstable, insufficient_evidence, not_assessed
    status = serializers.CharField()
    note = serializers.CharField(required=False, allow_blank=True, default="")


class DynamicGraphEdgeSerializer(serializers.Serializer):
    source = serializers.CharField()
    target = serializers.CharField()
    strength = serializers.FloatField(allow_null=True)
    best_lag = serializers.IntegerField(required=False, allow_null=True)
    pairs = serializers.IntegerField(required=False, default=0)
    direction = serializers.IntegerField(required=False, allow_null=True)
    chance_p = serializers.FloatField(required=False, allow_null=True)
    status = serializers.CharField()


class DynamicGraphWindowSerializer(serializers.Serializer):
    label = serializers.CharField()
    start = serializers.CharField()
    end = serializers.CharField()
    edges = DynamicGraphEdgeSerializer(many=True)


class TimeSeriesAnalysisResponseSerializer(serializers.Serializer):
    mode = serializers.CharField()
    time_column = serializers.CharField()
    time_kind = serializers.CharField(required=False)
    # What one lag is: "1 year", "1 business day", or "1 row" where the times are irregular.
    time_step = serializers.CharField(required=False, allow_blank=True)
    entity_column = serializers.CharField(required=False, allow_blank=True)
    window_count = serializers.IntegerField()
    requested_window_count = serializers.IntegerField(required=False)
    max_lag = serializers.IntegerField()
    edge_stability = TimeSeriesEdgeStabilitySerializer(many=True)
    dynamic_graphs = DynamicGraphWindowSerializer(many=True)
    diagnostics = serializers.ListField(child=serializers.DictField(), default=list)
