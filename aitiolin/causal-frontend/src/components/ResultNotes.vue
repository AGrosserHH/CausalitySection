<template>
  <div v-if="reasons.length || notes.length" class="result-notes">
    <p v-if="reasons.length" class="exploratory-note" role="status">
      <strong>Exploratory only.</strong> The identification checks reject this question: {{ reasons.join(" ") }}
      The number was calculated because you asked for it. Do not read it as a causal effect.
    </p>
    <p v-for="note in notes" :key="note" class="sample-note"><strong>Rows used:</strong> {{ note }}</p>
  </div>
</template>

<script setup>
import { computed } from "vue"

// Any answer of the API about an effect: it says which rows were used and whether the question
// was rejected and calculated all the same.
const props = defineProps({
  result: {
    type: Object,
    default: null,
  },
})

const reasons = computed(() => (props.result?.exploratory ? props.result.exploratory_reasons || [] : []))
const notes = computed(() => props.result?.sample?.notes || [])
</script>

<style scoped>
.result-notes {
  display: grid;
  gap: 8px;
  margin: 0 0 10px;
}

.exploratory-note,
.sample-note {
  margin: 0;
  padding: 8px 12px;
  border: 1px solid var(--color-border);
  border-left: 4px solid #d97706;
  border-radius: 6px;
  color: var(--color-text);
  font-size: 0.92rem;
}

.exploratory-note {
  border-color: #dc2626;
}
</style>
