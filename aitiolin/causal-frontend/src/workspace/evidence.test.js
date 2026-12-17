// @vitest-environment jsdom
import { mount } from "@vue/test-utils"
import { describe, expect, it } from "vitest"
import CausalityAgentPanel from "../components/CausalityAgentPanel.vue"
import IdentificationPanel from "../components/IdentificationPanel.vue"
import RobustnessDashboard from "../components/RobustnessDashboard.vue"
import ResultNotes from "../components/ResultNotes.vue"

describe("Evidence-first robustness dashboard", () => {
  it("places the heuristic score inside a closed disclosure", () => {
    const wrapper = mount(RobustnessDashboard, { props: { result: {
      baseline_estimate: 0, robustness_score: .82, refutations: {}, sensitivity_points: [] } } })
    const score = wrapper.get("details.secondary-score")
    expect(score.attributes("open")).toBeUndefined()
    expect(score.text()).toContain("82 / 100")
    expect(score.text()).toContain("not a confidence level")
  })
  it("does not present missing evidence as a zero estimate or passed test", () => {
    const wrapper = mount(RobustnessDashboard, { props: { result: {
      baseline_estimate: null, refutations: { placebo: { status: "unsupported" } } } } })
    expect(wrapper.text()).toContain("Not available")
    expect(wrapper.text()).toContain("Not run / unsupported")
    expect(wrapper.text()).toContain("No usable sensitivity curve")
  })
  it("renders a labelled sensitivity curve and exact values", () => {
    const wrapper = mount(RobustnessDashboard, { props: { result: { sensitivity_points: [
      { confounder_strength: 0, adjusted_effect: -.2 }, { confounder_strength: .5, adjusted_effect: .1 } ] } } })
    expect(wrapper.find("svg[role=img]").exists()).toBe(true)
    expect(wrapper.find("table caption").text()).toContain("strength")
    expect(wrapper.findAll("tbody tr")).toHaveLength(2)
  })
})

describe("The model behind the sensitivity analysis", () => {
  const dashboard = (confounder_sweep, more = {}) =>
    mount(RobustnessDashboard, { props: { result: { sensitivity: { confounder_sweep }, ...more } } }).text()
  it("is named next to its curve", () => {
    const text = dashboard({ status: "ok", summary: "Linear regression of Y on T, adjusted for X: 1.5", robustness_value: .25 })
    expect(text).toContain("Model behind the curve: Linear regression of Y on T, adjusted for X")
    expect(text).toContain("Robustness value: 0.25")
  })
  it("is explained where there is none", () => {
    const text = dashboard({ status: "unavailable", summary: "The baseline estimate comes from matching.", robustness_value: null },
      { robustness_score: null })
    expect(text).toContain("No usable sensitivity curve")
    expect(text).toContain("The baseline estimate comes from matching.")
    expect(text).not.toContain("Robustness value:")
    expect(text).not.toContain("0 / 100")
  })
})

describe("Notes on a result", () => {
  it("name left out rows and the reasons against an exploratory result", () => {
    const sample = { notes: ["3 of 10 rows were left out."] }
    expect(mount(ResultNotes, { props: { result: { sample } } }).text()).toBe("Rows used: 3 of 10 rows were left out.")
    const text = mount(ResultNotes, { props: { result: { exploratory: true, exploratory_reasons: ["No path."], sample: { notes: [] } } } }).text()
    expect(text).toContain("Exploratory only.")
    expect(text).toContain("No path.")
    expect(mount(ResultNotes, { props: { result: { exploratory: false, sample: { notes: [] } } } }).text()).toBe("")
  })
  it("offer the override only for a rejected question that can be calculated", () => {
    const override = (result) => mount(IdentificationPanel, { props: { result } }).find(".override-button").exists()
    expect(override({ badge: "reject", dag_valid: true, identifiable: true })).toBe(true)
    expect(override({ badge: "reject", dag_valid: false, identifiable: true })).toBe(false)
    expect(override({ badge: "reject", dag_valid: true, identifiable: false })).toBe(false)
    expect(override({ badge: "caution", dag_valid: true, identifiable: true })).toBe(false)
  })
  it("do not let the panel explain an exploratory number as an effect", () => {
    const text = (more) => mount(CausalityAgentPanel, { props: { estimation: {
      status: "success", effect: 2, method: "backdoor.linear_regression", treatmentName: "T", outcomeName: "Y", ...more } } }).text()
    expect(text({})).toContain("What this means")
    const marked = text({ exploratory: true, exploratory_reasons: ["No path."] })
    expect(marked).toContain("No path.")
    expect(marked).toContain("Not interpreted")
    expect(marked).not.toContain("What this means")
  })
  it("offer to run a rejected estimate, and no other blocked one", async () => {
    const panel = (estimation) => mount(CausalityAgentPanel, { props: { estimation, graphReady: true } })
    const button = (wrapper) => wrapper.findAll("button").find((item) => item.text() === "Run anyway (exploratory)")
    const wrapper = panel({ status: "blocked", reason: "No path.", hints: [], rejected: true })
    await button(wrapper).trigger("click")
    expect(wrapper.emitted("run-exploratory")).toHaveLength(1)
    expect(button(panel({ status: "blocked", reason: "Upload first.", hints: [], rejected: false }))).toBeUndefined()
  })
})
