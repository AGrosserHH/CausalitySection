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
import InferenceResult from "./components/InferenceResult.vue"
import TimeSeriesPanel from "./components/TimeSeriesPanel.vue"
import WorkspacePanel from "./components/WorkspacePanel.vue"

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
