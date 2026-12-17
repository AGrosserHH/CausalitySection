// A result belongs to the data, graph and variables it was calculated from. The app remembers
// these next to each result, so that it can say when they are no longer what is on the screen.

export const INPUT_LABELS = {
  data: "the data",
  graph: "the graph",
  treatment: "the treatment",
  outcome: "the outcome",
  method: "the estimation method",
  seed: "the analysis seed",
  interventionValue: "the intervention value",
  settings: "the settings",
}

// Which edges there are. Moving a node, locking an edge or a new evidence status changes the
// drawing, not the model, and must not make a result look outdated.
export function edgeStructure(edges = []) {
  return [...new Set(edges.map((edge) => `${edge.source ?? ""}->${edge.target ?? ""}`))].sort().join("|")
}

export function changedInputs(recorded, current) {
  if (!recorded) {
    return []
  }
  return Object.keys(INPUT_LABELS).filter((name) => {
    if (recorded[name] === undefined) {
      return false
    }
    const now = String(current[name] ?? "")
    // No variable selected is no other question, and with no method selected the app chooses.
    if (["treatment", "outcome", "method"].includes(name) && !now) {
      return false
    }
    return now !== String(recorded[name] ?? "")
  })
}

export function outdatedText(recorded, current) {
  const labels = changedInputs(recorded, current).map((name) => INPUT_LABELS[name])
  if (!labels.length) {
    return ""
  }
  const list = labels.length > 1 ? `${labels.slice(0, -1).join(", ")} and ${labels.at(-1)}` : labels[0]
  return `Outdated: ${list} changed after this was calculated. Run it again before using these numbers.`
}
