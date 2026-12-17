// What an exported result is about. A file that leaves the app has no screen next to it that
// shows the treatment, the graph or the note that the result is outdated.
import { changedInputs, INPUT_LABELS } from "./freshness"

export function resultContext({ inputs = {}, response = null, names = {}, current = {} }) {
  const [graphId, ...version] = String(inputs.data ?? "").split(":")
  const changed = changedInputs(inputs, current)
  const context = {
    graph_id: graphId ? Number(graphId) : undefined,
    data: inputs.data === undefined ? undefined : version.join(":") ? `cleaned (${version.join(":")})` : "as uploaded",
    graph: inputs.graph === undefined ? undefined : inputs.graph.split("|").filter(Boolean),
    treatment: names.treatment || undefined,
    outcome: names.outcome || undefined,
    method: inputs.method || response?.baseline_method || response?.method_name || undefined,
    analysis_seed: inputs.usedSeed === undefined ? undefined : Number(inputs.usedSeed),
    intervention_value: inputs.interventionValue === undefined ? undefined : Number(inputs.interventionValue),
    run_id: response?.run_id,
    analysis_key: response?.analysis_key,
    rows_used: response?.sample?.used,
    rows_left_out: response?.sample?.excluded,
    exploratory: response?.exploratory,
    exploratory_reasons: response?.exploratory ? response.exploratory_reasons : undefined,
    outdated: changed.length > 0,
    outdated_reasons: changed.map((name) => `${INPUT_LABELS[name]} changed`),
  }
  return Object.fromEntries(Object.entries(context).filter(([, value]) => value !== undefined))
}

export function contextRows(section, context, columns) {
  return Object.entries(context).map(([key, value]) => ({
    ...Object.fromEntries(columns.map((column) => [column, ""])),
    section,
    key,
    value: Array.isArray(value) ? value.join("; ") : String(value),
  }))
}
