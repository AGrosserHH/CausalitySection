import { describe, expect, it } from "vitest"
import { mount } from "@vue/test-utils"

import TimeSeriesPanel from "./TimeSeriesPanel.vue"

const result = {
  diagnostics: [],
  edge_stability: [
    { source: "A", target: "B", best_lag: 1, mean_strength: 1, stability: 1, window_strengths: [null, 1, 1], valid_windows: 2, status: "supported" },
    { source: "C", target: "B", best_lag: null, mean_strength: null, stability: null, window_strengths: [null, null, null], valid_windows: 0, status: "insufficient_evidence" },
  ],
  dynamic_graphs: [
    {
      label: "Window 1",
      start: "2024-01-01",
      end: "2024-01-03",
      edges: [
        { source: "A", target: "B", strength: null, best_lag: null, status: "insufficient_evidence" },
        { source: "C", target: "B", strength: 0, best_lag: 1, status: "rejected" },
      ],
    },
  ],
}

describe("Time-series panel", () => {
  it("shows a missing measurement as missing, not as a measured zero", () => {
    const text = mount(TimeSeriesPanel, { props: { result } }).text()
    // Number(null) is 0, so a null strength used to be printed as 0.0000.
    expect(text).toContain("C -> B | not enough evidence | lag n/a | strength n/a | stability n/a | measured in 0 of 3 windows")
    expect(text).toContain("A -> B | supported | lag 1 | strength 1.0000 | stability 1.0000 | measured in 2 of 3 windows")
    expect(text).toContain("A -> B | not enough observations | lag n/a")
  })

  it("still shows a measured zero as zero", () => {
    const text = mount(TimeSeriesPanel, { props: { result } }).text()
    expect(text).toContain("C -> B | 0.0000 | lag 1")
  })

  const edge = { source: "A", target: "B", mean_strength: 1, stability: 1, window_strengths: [1, 1, 1, 1], valid_windows: 4 }
  const show = (edges, windows = []) => mount(TimeSeriesPanel, {
    props: { result: { diagnostics: [], edge_stability: edges, dynamic_graphs: windows } },
  }).text()

  it("names the lag most windows chose and in how many", () => {
    const text = show([{ ...edge, best_lag: 1, best_lag_tied: [], lag_counts: { 1: 3, 2: 1 }, status: "supported" }])
    expect(text).toContain("A -> B | supported | lag 1 (3 of 4 windows) | strength 1.0000")
  })

  it("shows lags chosen equally often as a tie, not as a lag in between", () => {
    // Lag 1 in one window and lag 3 in the other used to be reported as lag 2, with the status supported.
    const text = show([{ ...edge, best_lag: null, best_lag_tied: [1, 3], lag_counts: { 1: 1, 3: 1 }, valid_windows: 2, status: "direction_unstable" }])
    expect(text).toContain("A -> B | direction changes between windows | lag 1 or 3 (tie) | strength 1.0000")
    expect(text).not.toContain("lag 2")
  })

  it("shows the sign and the observed pairs of each window", () => {
    const text = show([], [{ label: "Window 1", start: "2000", end: "2005", edges: [
      { source: "A", target: "B", strength: 1, best_lag: 1, pairs: 19, direction: 1, status: "supported" },
      { source: "C", target: "B", strength: 0.5, best_lag: 3, pairs: 21, direction: -1, status: "supported" },
      { source: "D", target: "B", strength: null, best_lag: null, pairs: 0, direction: null, status: "insufficient_evidence" },
    ] }])
    expect(text).toContain("2000 to 2005")
    expect(text).toContain("A -> B | +1.0000 | lag 1 | 19 observed pairs")
    expect(text).toContain("C -> B | −0.5000 | lag 3 | 21 observed pairs")
    expect(text).toContain("D -> B | not enough observations | lag n/a")
    expect(text).not.toContain("0 observed pairs")
  })

  it("says when a strong association is no more than chance, and why an edge is not assessed", () => {
    const text = show([
      { ...edge, best_lag: 2, mean_strength: 0.6, chance_p: 0.31, status: "within_chance" },
      { source: "C", target: "B", best_lag: null, mean_strength: null, stability: null, window_strengths: [null], valid_windows: 0, chance_p: null, status: "not_assessed", note: "C has three or more categories" },
    ], [{ label: "Window 1", start: "2000", end: "2005", edges: [{ source: "C", target: "B", strength: null, best_lag: null, pairs: 0, status: "not_assessed" }] }])
    expect(text).toContain("A -> B | not distinguishable from chance | lag 2")
    expect(text).toContain("p = 0.3100")
    expect(text).toContain("C has three or more categories")
    expect(text).toContain("C -> B | not assessed | lag n/a")
  })
})
