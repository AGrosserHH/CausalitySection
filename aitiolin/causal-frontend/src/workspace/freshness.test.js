import { describe, expect, it } from "vitest"
import { changedInputs, edgeStructure, outdatedText } from "./freshness"

const recorded = { data: "1:", graph: "T->Y|X->T", treatment: "1", outcome: "2" }

describe("What a result was calculated from", () => {
  it("depends on the edges, not on how they are drawn", () => {
    const edges = [{ source: "X", target: "T", status: "weak" }, { source: "T", target: "Y", manual_lock: true }]
    expect(edgeStructure(edges)).toBe("T->Y|X->T")
    expect(edgeStructure([...edges].reverse().map(({ source, target }) => ({ source, target })))).toBe("T->Y|X->T")
  })

  it("names what changed", () => {
    expect(outdatedText(recorded, recorded)).toBe("")
    expect(outdatedText(recorded, { ...recorded, graph: "T->Y" })).toContain("Outdated: the graph changed")
    expect(outdatedText(recorded, { data: "1:clean", graph: "T->Y", treatment: "3", outcome: "2" }))
      .toContain("the data, the graph and the treatment changed")
  })

  it("compares only what the result depends on", () => {
    expect(changedInputs({ data: "1:", outcome: "2" }, { ...recorded, graph: "T->Y", treatment: "9" })).toEqual([])
    expect(changedInputs(undefined, recorded)).toEqual([])
    // No treatment selected is no other question.
    expect(changedInputs(recorded, { ...recorded, treatment: "" })).toEqual([])
    // With no method selected the app chooses, and it chose the recorded one.
    expect(changedInputs({ method: "a" }, { method: "" })).toEqual([])
    expect(outdatedText({ method: "a", seed: "42" }, { method: "b", seed: "7" }))
      .toContain("the estimation method and the analysis seed changed")
  })
})
