// @vitest-environment jsdom
import { flushPromises, shallowMount } from "@vue/test-utils"
import { defineComponent, h } from "vue"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

const api = vi.hoisted(() => ({}))
vi.mock("./composables/useCausalApi", () => ({
  useCausalApi: () => new Proxy(api, { get: (target, name) => target[name] || (async () => ({})) }),
}))

import AppRoot from "./AppRoot.vue"
import CausalityAgentPanel from "./components/CausalityAgentPanel.vue"
import GraphControls from "./components/GraphControls.vue"
import GraphCopilotPanel from "./components/GraphCopilotPanel.vue"
import IdentificationPanel from "./components/IdentificationPanel.vue"
import InferenceResult from "./components/InferenceResult.vue"
import RobustnessDashboard from "./components/RobustnessDashboard.vue"
import TimeSeriesPanel from "./components/TimeSeriesPanel.vue"
import WorkspacePanel from "./components/WorkspacePanel.vue"
import { workspaceState } from "./workspace/client.js"

const VARIABLES = ["X", "T", "Y", "Z"].map((name, index) => ({ id: index + 1, name }))
let canvas
let server
let app

// The real canvas needs a browser. This one keeps the graph in two arrays behind the same interface.
const CanvasStub = defineComponent({
  emits: ["graph-change", "selection-change"],
  setup(_props, { emit, expose }) {
    let nodes = []
    let edges = []
    const changed = () => emit("graph-change", { nodeCount: nodes.length, edgeCount: edges.length })
    const connect = (source, target, extra = {}) => {
      for (const name of [source, target]) {
        if (!nodes.some((node) => node.variableName === name)) {
          nodes.push({ id: `n-${name}`, variableId: VARIABLES.find((v) => v.name === name)?.id, variableName: name, position: { x: 0, y: 0 } })
        }
      }
      edges.push({ source, target, directed: true, manual_lock: false, status: "", evidence: [], ...extra })
    }
    canvas = {
      serializeGraph: () => ({ nodes: nodes.map((node) => ({ ...node })), edges: edges.map((edge) => ({ ...edge, status: undefined })) }),
      syncGraph: (graph) => {
        nodes = (graph.nodes || []).map((node) => {
          const name = node.variableName || node.name
          return { id: `n-${name}`, variableId: node.variableId ?? node.id, variableName: name, position: node.position || { x: 0, y: 0 } }
        })
        edges = (graph.edges || []).map((edge) => ({ manual_lock: false, status: "", evidence: [], ...edge }))
        changed()
      },
      hasEdges: () => edges.length > 0,
      getNodeCount: () => nodes.length,
      resetGraph: () => { nodes = []; edges = []; changed() },
      addSuggestedEdges: (added) => {
        added.forEach((edge) => connect(edge.source, edge.target))
        changed()
        return { addedCount: added.length, nodeAddedCount: 0 }
      },
      relayoutGraph: () => {},
      draw: (source, target) => { connect(source, target); changed() },
      remove: (source, target) => { edges = edges.filter((e) => e.source !== source || e.target !== target); changed() },
      move: (name, x) => { nodes.find((node) => node.variableName === name).position = { x, y: 0 }; changed() },
      names: () => edges.map((edge) => `${edge.source}->${edge.target}`).sort(),
      statuses: () => edges.map((edge) => edge.status),
    }
    expose(canvas)
    return () => h("div")
  },
})

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const names = (edges) => edges.map((edge) => `${edge.source}->${edge.target}`).sort()
const START = [["X", "T"], ["X", "Y"], ["T", "Y"]]

async function mountApp() {
  const wrapper = app = shallowMount(AppRoot, { global: { stubs: { GraphCanvas: CanvasStub, OutdatedNote: false } } })
  wrapper.findComponent(WorkspacePanel).vm.$emit("sample-loaded", {
    graph_id: 7, graph_name: "Sample", variables: VARIABLES, preview: [], treatment_id: 2, outcome_id: 3, method_name: "",
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  const own = server = { edges: START.map(([source, target]) => ({ source, target })), saves: 0 }
  const serverGraph = () => {
    const used = new Set(own.edges.flatMap((edge) => [edge.source, edge.target]))
    return {
      nodes: VARIABLES.filter((v) => used.has(v.name)).map((v) => ({ id: v.id, name: v.name, position: { x: 0, y: 0 } })),
      edges: own.edges.map((edge) => ({ ...edge, status: "supported" })),
    }
  }
  Object.assign(api, {
    saveGraph: async (payload) => {
      await wait(40)
      own.edges = payload.edges.map(({ source, target }) => ({ source, target }))
      own.saves += 1
      return { graph_id: payload.graph_id }
    },
    fetchGraphDetails: async () => { const graph = serverGraph(); await wait(40); return graph },
    assessQuery: async () => ({ badge: "trust", adjustment_set: ["X"], reasons: [] }),
    runInference: async () => ({ estimated_effect: -0.2, method_name: "backdoor.linear_regression" }),
    agentApplyCleaning: async () => ({
      cleaned_file: "clean_1.csv", dropped_columns: ["Z"], variables: VARIABLES.slice(0, 3), preview: [],
      row_count_after: 10, column_count_after: 3,
    }),
    agentProfileData: async () => ({ issues: [] }),
  })
  Element.prototype.scrollIntoView = () => {}
})

afterEach(async () => {
  workspaceState.seed = 42
  // Let requests under way finish, so that none of them reaches into the next test.
  app.unmount()
  await wait(300)
})

describe("Saving the canvas", () => {
  it("keeps an edge that is drawn while a save is running", async () => {
    const wrapper = await mountApp()
    await wait(500)
    canvas.draw("Z", "Y")
    wrapper.findComponent(GraphControls).vm.$emit("save")
    await wait(60) // the graph is saved, its details are on the way
    canvas.draw("Z", "T")
    await wait(900)
    // The answer about the saved graph was drawn over the canvas: Z->T was gone from both.
    const expected = ["T->Y", "X->T", "X->Y", "Z->T", "Z->Y"]
    expect(canvas.names()).toEqual(expected)
    expect(names(server.edges)).toEqual(expected)
  })

  it("does not save again when nothing changed", async () => {
    const wrapper = await mountApp()
    await wait(700)
    const saves = server.saves
    wrapper.findComponent(GraphControls).vm.$emit("save")
    await wait(500)
    expect(server.saves).toBe(saves)
  })

  it("keeps unsaved edges when cleaning drops a column", async () => {
    const wrapper = await mountApp()
    await wait(700)
    canvas.draw("Z", "Y")
    canvas.remove("X", "Y")
    wrapper.findComponent(CausalityAgentPanel).vm.$emit("apply-cleaning", [{ step_type: "drop_column", column: "Z" }])
    await wait(20)
    expect(canvas.names()).toEqual(["T->Y", "X->T"])
  })
})

describe("Previewing a time window", () => {
  it("restores the edges with their status", async () => {
    api.runTimeSeriesAnalysis = async () => ({
      edge_stability: [], diagnostics: [],
      dynamic_graphs: [{ label: "Window 1", edges: [{ source: "T", target: "Y", status: "rejected", strength: 0.1, best_lag: 1 }] }],
    })
    const wrapper = await mountApp()
    await wait(300)
    canvas.move("X", 10)
    await wait(700)
    expect(canvas.statuses()).toEqual(["supported", "supported", "supported"])
    const panel = wrapper.findComponent(TimeSeriesPanel)
    panel.vm.$emit("update:time-column", "Z")
    panel.vm.$emit("run")
    await wait(300)
    panel.vm.$emit("preview-window", 0)
    expect(canvas.statuses()).toEqual(["rejected"])
    panel.vm.$emit("restore-preview")
    expect(canvas.statuses()).toEqual(["supported", "supported", "supported"])
  })
})

describe("Results and what they belong to", () => {
  const note = (wrapper) => wrapper.findComponent(InferenceResult).props("outdated")

  async function estimated() {
    const wrapper = await mountApp()
    await wait(600)
    wrapper.findComponent(GraphControls).vm.$emit("run")
    await wait(400)
    expect(wrapper.findComponent(InferenceResult).props("inferenceResult")).toBe(-0.2)
    return wrapper
  }

  it("are not outdated by saving, by a refresh or by moving a node", async () => {
    const wrapper = await estimated()
    expect(note(wrapper)).toBe("")
    canvas.move("X", 50)
    await wait(700)
    expect(note(wrapper)).toBe("")
    expect(wrapper.findComponent(CausalityAgentPanel).props("estimationOutdated")).toBe("")
  })

  it("are outdated by another graph, and current again when the edit is undone", async () => {
    const wrapper = await estimated()
    canvas.draw("Z", "Y")
    await flushPromises()
    expect(note(wrapper)).toContain("Outdated: the graph changed")
    expect(wrapper.findComponent(CausalityAgentPanel).props("estimationOutdated")).toContain("the graph changed")
    canvas.remove("Z", "Y")
    await flushPromises()
    expect(note(wrapper)).toBe("")
  })

  it("are outdated by another treatment and by cleaned data", async () => {
    const wrapper = await estimated()
    wrapper.findComponent(GraphControls).vm.$emit("update:selected-treatment", 1)
    await flushPromises()
    expect(note(wrapper)).toContain("the treatment changed")
    wrapper.findComponent(CausalityAgentPanel).vm.$emit("apply-cleaning", [{ step_type: "drop_duplicate_rows" }])
    await wait(100)
    expect(note(wrapper)).toContain("the data and the treatment changed")
    // Clearing the agent's panel does not bring the old data back.
    wrapper.findComponent(CausalityAgentPanel).vm.$emit("clear")
    await flushPromises()
    expect(note(wrapper)).toContain("the data and the treatment changed")
  })

  it("are outdated by another method, but not by naming the one that was used", async () => {
    const wrapper = await estimated()
    const choose = async (method) => {
      wrapper.findComponent(GraphControls).vm.$emit("update:selected-method", method)
      await flushPromises()
      return note(wrapper)
    }
    // The run left the choice to the app, which took linear regression.
    expect(await choose("backdoor.linear_regression")).toBe("")
    expect(await choose("backdoor.propensity_score_matching")).toContain("the estimation method changed")
    expect(await choose("")).toBe("")
  })

  it("depend on the seed only where the calculation draws random numbers", async () => {
    api.runRobustnessDashboard = async () => ({ baseline_estimate: -0.2, baseline_method: "backdoor.linear_regression" })
    const wrapper = await estimated()
    wrapper.findComponent(RobustnessDashboard).vm.$emit("run")
    await wait(300)
    const shown = () => wrapper.findAll(".outdated-note").map((item) => item.text()).join(" ")
    expect(wrapper.findComponent(RobustnessDashboard).props("result").baseline_estimate).toBe(-0.2)
    expect(shown()).toBe("")
    workspaceState.seed = ""
    await flushPromises()
    expect(shown()).toBe("") // a cleared field means the default, 42
    workspaceState.seed = 7
    await flushPromises()
    expect(shown()).toContain("the analysis seed changed")
    expect(note(wrapper)).toBe("")
  })

  it("does not call a refusal outdated the moment it appears", async () => {
    const wrapper = await mountApp()
    await wait(600)
    canvas.remove("X", "T")
    canvas.remove("T", "Y")
    wrapper.findComponent(GraphControls).vm.$emit("run")
    await flushPromises()
    const panel = wrapper.findComponent(CausalityAgentPanel)
    expect(panel.props("estimation").status).toBe("blocked")
    expect(panel.props("estimationOutdated")).toBe("")
  })
})

describe("The Copilot summary", () => {
  it("still describes the suggestions after one was accepted", async () => {
    api.draftGraph = async () => ({
      edges: [
        { source: "Z", target: "Y", verification_status: "supported", recommended_action: "accept", confidence: 0.9 },
        { source: "Z", target: "T", verification_status: "rejected", recommended_action: "reject", confidence: 0.2 },
        { source: "Z", target: "X", verification_status: "weak", recommended_action: "review", confidence: 0.4 },
      ],
      summary: { edge_count: 3 },
    })
    const wrapper = await mountApp()
    wrapper.findComponent(GraphControls).vm.$emit("suggest")
    await wait(700)
    const panel = wrapper.findComponent(GraphCopilotPanel)
    panel.vm.$emit("accept-edge", 0)
    await flushPromises()
    // It said that both were supported and recommended for acceptance.
    const summary = panel.props("summary")
    expect(summary).toMatchObject({ edge_count: 2, accept_count: 0, review_count: 1 })
    expect(summary.status_counts).toMatchObject({ supported: 0, rejected: 1, weak: 1 })
    expect(summary.mean_confidence).toBeCloseTo(0.3)
  })
})

describe("A question the identification checks reject", () => {
  const reason = "The graph has no directed path from T to Y."
  let sent

  async function asked(assessment = {}, refusal = null) {
    sent = []
    const answer = async (payload) => {
      sent.push(payload)
      if (refusal) {
        throw Object.assign(new Error("400"), { response: { data: refusal } })
      }
      return { estimated_effect: 0, exploratory: Boolean(payload.exploratory), exploratory_reasons: [reason] }
    }
    Object.assign(api, {
      assessQuery: async () => ({ badge: "reject", dag_valid: true, identifiable: true, reasons: [reason], ...assessment }),
      runInference: answer, runRobustnessDashboard: answer, runWhatIfAnalysis: answer, agentCompareModels: answer,
    })
    const wrapper = await mountApp()
    await wait(600)
    wrapper.findComponent(GraphControls).vm.$emit("run")
    await wait(400)
    return { wrapper, agent: wrapper.findComponent(CausalityAgentPanel), panel: wrapper.findComponent(IdentificationPanel) }
  }

  it("is not calculated", async () => {
    const { wrapper, agent } = await asked()
    expect(sent).toEqual([])
    expect(agent.props("estimation")).toMatchObject({ status: "blocked", rejected: true, reason })
    expect(wrapper.findComponent(InferenceResult).props("inferenceResult")).toBeNull()
  })

  it("is calculated on request and stays marked", async () => {
    const { wrapper, agent, panel } = await asked()
    agent.vm.$emit("run-exploratory")
    await wait(400)
    expect(sent).toHaveLength(1)
    expect(sent[0].exploratory).toBe(true)
    expect(agent.props("estimation")).toMatchObject({ status: "success", exploratory: true, exploratory_reasons: [reason] })
    expect(wrapper.findComponent(InferenceResult).props("inferenceResponse").exploratory).toBe(true)
    expect(panel.props("exploratoryAllowed")).toBe(true)
  })

  it("is blocked again after the question changed", async () => {
    const { wrapper, agent, panel } = await asked()
    panel.vm.$emit("update:exploratory-allowed", true)
    await flushPromises()
    for (const start of [() => wrapper.findComponent(RobustnessDashboard).vm.$emit("run"), () => agent.vm.$emit("compare-models")]) {
      start()
      await wait(300)
      expect(sent.at(-1).exploratory).toBe(true)
    }
    expect(sent).toHaveLength(2)
    canvas.draw("Z", "Y")
    await wait(700)
    expect(panel.props("exploratoryAllowed")).toBe(false)
    wrapper.findComponent(GraphControls).vm.$emit("run")
    await wait(400)
    expect(sent).toHaveLength(2)
    wrapper.findComponent(RobustnessDashboard).vm.$emit("run")
    await wait(300)
    expect(sent.at(-1).exploratory).toBeUndefined()
  })

  it("cannot be overridden when there is nothing to calculate", async () => {
    const { agent } = await asked({ dag_valid: false })
    expect(agent.props("estimation")).toMatchObject({ status: "blocked", rejected: false })
    agent.vm.$emit("run-exploratory")
    await wait(400)
    expect(sent).toEqual([])
  })

  it("is also blocked when only the server notices", async () => {
    const { wrapper, agent } = await asked({ badge: "trust", reasons: [] }, {
      code: "query_rejected", reasons: [reason], error: `${reason} No estimate was calculated.`,
    })
    expect(sent).toHaveLength(1)
    expect(agent.props("estimation")).toMatchObject({ status: "blocked", rejected: true, reason })
    wrapper.findComponent(RobustnessDashboard).vm.$emit("run")
    await wait(300)
    expect(wrapper.text()).toContain("allow exploratory calculations in the Identification panel")
  })
})

describe("Exported results", () => {
  let files
  const read = (blob) => new Promise((resolve) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result)
    reader.readAsText(blob)
  })
  beforeEach(() => {
    files = []
    URL.createObjectURL = (blob) => { files.push(blob); return "blob:x" }
    URL.revokeObjectURL = () => {}
    HTMLAnchorElement.prototype.click = () => {}
  })

  it("say what they answer and whether they are outdated", async () => {
    api.runRobustnessDashboard = async () => ({
      baseline_estimate: -0.2, baseline_method: "backdoor.linear_regression", run_id: "run-1", analysis_key: "key-1",
      sample: { rows: 12, used: 10, excluded: 2, notes: [] }, exploratory: false,
    })
    const wrapper = await mountApp()
    await wait(600)
    const dashboard = wrapper.findComponent(RobustnessDashboard)
    dashboard.vm.$emit("run")
    await wait(300)
    dashboard.vm.$emit("export-json")
    const { context, ...result } = JSON.parse(await read(files[0]))
    expect(context).toEqual({
      graph_id: 7, data: "as uploaded", graph: ["T->Y", "X->T", "X->Y"], treatment: "T", outcome: "Y",
      method: "backdoor.linear_regression", analysis_seed: 42, run_id: "run-1", analysis_key: "key-1",
      rows_used: 10, rows_left_out: 2, exploratory: false, outdated: false, outdated_reasons: [],
    })
    expect(result.baseline_estimate).toBe(-0.2)

    canvas.draw("Z", "Y")
    wrapper.findComponent(GraphControls).vm.$emit("update:selected-treatment", 1)
    workspaceState.seed = 7
    await flushPromises()
    dashboard.vm.$emit("export-json")
    const later = JSON.parse(await read(files[1])).context
    // Still the question that was calculated, not the one on the screen.
    expect(later).toMatchObject({ treatment: "T", graph: context.graph, analysis_seed: 42, outdated: true })
    expect(later.outdated_reasons).toEqual(["the graph changed", "the treatment changed", "the analysis seed changed"])
    dashboard.vm.$emit("export-csv")
    const csv = await read(files[2])
    expect(csv).toMatch(/context"?,"?treatment"?,"?"?,"?T/)
    expect(csv).toMatch(/context"?,"?outdated"?,"?"?,"?true/)
    expect(csv).toContain("the graph changed; the treatment changed; the analysis seed changed")
  })
})
