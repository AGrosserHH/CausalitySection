<template>
  <section class="time-series-panel">
    <div class="panel-header">
      <div>
        <h3 class="panel-title">Time-series Mode</h3>
        <p class="panel-subtitle">Lag stability, rolling windows, and dynamic graph snapshots.</p>
      </div>
      <div class="panel-actions">
        <button class="panel-action primary" type="button" @click="$emit('run')">Run time-series analysis</button>
        <button class="panel-action" type="button" :disabled="!hasPreview" @click="$emit('restore-preview')">Restore graph</button>
      </div>
    </div>

    <div class="form-grid">
      <label class="control-label">
        Time column
        <input :value="timeColumn" class="control-input" type="text" placeholder="timestamp" @input="$emit('update:time-column', $event.target.value)" />
      </label>
      <label class="control-label">
        Entity column
        <input :value="entityColumn" class="control-input" type="text" placeholder="optional" @input="$emit('update:entity-column', $event.target.value)" />
      </label>
      <label class="control-label">
        Window count
        <input :value="windowCount" class="control-input" type="number" min="2" max="12" @input="$emit('update:window-count', $event.target.value)" />
      </label>
      <label class="control-label">
        Max lag
        <input :value="maxLag" class="control-input" type="number" min="1" max="12" @input="$emit('update:max-lag', $event.target.value)" />
      </label>
    </div>

    <template v-if="result">
      <div v-if="result.diagnostics?.length" class="diagnostic-grid">
        <article v-for="item in result.diagnostics" :key="item.label" class="diagnostic-card">
          <span class="metric-label">{{ item.label }}</span>
          <strong>{{ item.value }}</strong>
          <p>{{ item.details }}</p>
        </article>
      </div>

      <div class="content-grid">
        <article class="panel-card">
          <h4>Edge stability</h4>
          <ul class="compact-list">
            <li v-for="edge in result.edge_stability || []" :key="`${edge.source}-${edge.target}`">
              <strong>{{ edge.source }} -> {{ edge.target }}</strong>
              <span> | {{ statusText(edge.status) }}</span>
              <span> | {{ lagText(edge) }}</span>
              <span> | strength {{ formatMetric(edge.mean_strength) }}</span>
              <span> | stability {{ formatMetric(edge.stability) }}</span>
              <span v-if="edge.window_strengths?.length"> | measured in {{ edge.valid_windows ?? 0 }} of {{ edge.window_strengths.length }} windows</span>
              <span v-if="finite(edge.chance_p)"> | p = {{ formatMetric(edge.chance_p) }}</span>
              <span v-if="edge.note"> | {{ edge.note }}</span>
            </li>
          </ul>
          <p class="card-note">Strength and stability use only the windows with enough observations. An edge needs at least two such windows to be classified. The lag is the one most windows chose. Strength ignores the sign: an edge that is clearly positive in one window and clearly negative in another is reported as changing direction, not as supported. Missing values are not filled in. p is how often unrelated series would show an association this strong, with the number of lags tried and the slow movement of the series taken into account. Above 0.05 the edge counts as not distinguishable from chance, however strong it looks.</p>
        </article>

        <article class="panel-card">
          <h4>Dynamic graph windows</h4>
          <div class="window-list">
            <div v-for="(window, index) in result.dynamic_graphs || []" :key="`${window.label}-${index}`" class="window-card">
              <div class="window-header">
                <div>
                  <strong>{{ window.label }}</strong>
                  <p>{{ window.start }} to {{ window.end }}</p>
                </div>
                <button class="panel-action" type="button" @click="$emit('preview-window', index)">Preview</button>
              </div>
              <ul class="compact-list">
                <li v-for="edge in window.edges || []" :key="`${window.label}-${edge.source}-${edge.target}`">
                  {{ edge.source }} -> {{ edge.target }} | {{ edge.status === 'insufficient_evidence' ? 'not enough observations' : edge.status === 'not_assessed' ? 'not assessed' : `${directionText(edge.direction)}${formatMetric(edge.strength)}` }} | lag {{ edge.best_lag ?? 'n/a' }}<template v-if="edge.pairs"> | {{ edge.pairs }} observed pairs</template><template v-if="edge.status === 'within_chance'"> | not distinguishable from chance</template>
                </li>
              </ul>
            </div>
          </div>
        </article>
      </div>
    </template>
  </section>
</template>

<script setup>
defineProps({
  result: {
    type: Object,
    default: null,
  },
  timeColumn: {
    type: String,
    default: "",
  },
  entityColumn: {
    type: String,
    default: "",
  },
  windowCount: {
    type: [Number, String],
    default: 4,
  },
  maxLag: {
    type: [Number, String],
    default: 3,
  },
  hasPreview: {
    type: Boolean,
    default: false,
  },
})

defineEmits([
  "run",
  "preview-window",
  "restore-preview",
  "update:time-column",
  "update:entity-column",
  "update:window-count",
  "update:max-lag",
])

function finite(value) {
  return value !== null && value !== undefined && Number.isFinite(Number(value))
}

function formatMetric(value) {
  // Number(null) is 0: a missing value must not be shown as a measured zero.
  if (value === null || value === undefined || value === "") {
    return "n/a"
  }
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) {
    return "n/a"
  }
  return parsed.toFixed(4)
}

function statusText(status) {
  return {
    direction_unstable: "direction changes between windows",
    insufficient_evidence: "not enough evidence",
    within_chance: "not distinguishable from chance",
    not_assessed: "not assessed",
  }[status] || status
}

// The lag most windows chose, and in how many of them. Several lags chosen equally often are a tie:
// none of them is "the" lag.
function lagText(edge) {
  const tied = edge.best_lag_tied || []
  if (tied.length > 1) {
    return `lag ${tied.join(" or ")} (tie)`
  }
  if (edge.best_lag === null || edge.best_lag === undefined) {
    return "lag n/a"
  }
  const count = edge.lag_counts?.[edge.best_lag]
  return count && edge.valid_windows > 1 ? `lag ${edge.best_lag} (${count} of ${edge.valid_windows} windows)` : `lag ${edge.best_lag}`
}

// Strength is a size. The sign of the association is shown next to it.
function directionText(direction) {
  return direction === 1 ? "+" : direction === -1 ? "−" : ""
}
</script>

<style scoped>
.time-series-panel {
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-background);
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.panel-header,
.window-header {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  align-items: flex-start;
  flex-wrap: wrap;
}

.panel-title {
  margin: 0;
  color: var(--color-heading);
}

.panel-subtitle {
  margin: 4px 0 0;
  color: var(--vt-c-text-light-2);
  font-size: 0.9rem;
}

.panel-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.panel-action {
  border: 1px solid var(--color-border);
  border-radius: 999px;
  padding: 8px 12px;
  background: white;
  cursor: pointer;
}

.panel-action.primary {
  background: #0f766e;
  border-color: #0f766e;
  color: white;
}

.panel-action:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.form-grid,
.diagnostic-grid,
.content-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.diagnostic-grid,
.content-grid {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.control-label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  color: var(--color-heading);
  font-size: 0.9rem;
}

.control-input {
  border: 1px solid var(--color-border);
  border-radius: 6px;
  padding: 8px;
}

.diagnostic-card,
.panel-card,
.window-card {
  border: 1px solid var(--color-border);
  border-radius: 8px;
  padding: 10px;
}

.metric-label {
  display: block;
  color: var(--vt-c-text-light-2);
  font-size: 0.82rem;
  margin-bottom: 4px;
}

.diagnostic-card p,
.window-card p,
.panel-card h4 {
  margin: 4px 0 0;
}

.window-list,
.compact-list {
  display: grid;
  gap: 8px;
}

.compact-list {
  margin: 0;
  padding-left: 18px;
}

.card-note {
  margin: 8px 0 0;
  font-size: 0.85em;
  opacity: 0.75;
}

@media (max-width: 900px) {
  .form-grid,
  .diagnostic-grid,
  .content-grid {
    grid-template-columns: 1fr;
  }
}
</style>
