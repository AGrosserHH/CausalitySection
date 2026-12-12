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
})
