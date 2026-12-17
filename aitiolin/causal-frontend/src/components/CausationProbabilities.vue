<template>
  <section v-if="data" class="causation">
    <h4>Was it the treatment? PN, PS and PNS</h4>
    <p v-if="data.status !== 'available'">Not available. {{ data.reason }}</p>
    <template v-else>
      <p>The effect above says by how much the treatment changes the share with the event. These three shares say in how many observations the treatment made the difference.</p>
      <div class="table-wrap">
        <table>
          <caption>{{ data.single_values ? 'Single values under your assumption, with the range that holds without it' : 'Ranges: every value in between fits the data equally well' }}</caption>
          <thead><tr><th scope="col">Quantity</th><th scope="col">Question</th><th scope="col">Answer</th><th scope="col">{{ intervalTitle }}</th></tr></thead>
          <tbody>
            <tr v-for="item in data.quantities" :key="item.id">
              <th scope="row">{{ item.id }}<span class="full-name">{{ item.label }}</span></th>
              <td>{{ item.question }}</td>
              <td class="answer">{{ item.answer }}</td>
              <td>{{ intervalText(item.interval) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="data.interval.status !== 'available'">Sampling uncertainty unavailable: {{ data.interval.reason }}</p>
      <ul v-if="data.notes.length"><li v-for="note in data.notes" :key="note"><strong>Note:</strong> {{ note }}</li></ul>
      <p><strong>Calculated from:</strong> {{ data.basis }}</p>
      <details open>
        <summary>How to read these numbers</summary>
        <dl>
          <dt>Probability of necessity (PN) looks back</dt>
          <dd>Treatment and event both happened. Would the event have stayed away without the treatment? A high PN means that most of these cases needed the treatment.</dd>
          <dt>Probability of sufficiency (PS) looks ahead</dt>
          <dd>Neither the treatment nor the event happened. Would the treatment have produced the event? A low PS means that the treatment alone rarely brings it about.</dd>
          <dt>Probability of necessity and sufficiency (PNS) covers everyone</dt>
          <dd>The share of all observations that have the event with the treatment and not without it.</dd>
          <dt>Why a range?</dt>
          <dd>Nobody is observed both with and without the treatment. Example: 40 of 100 treated people had the event, and an estimated 10 of 100 would have had it anyway. At least 30 of the 40 cases then needed the treatment, which makes PN at least 75%. If the treatment also prevented the event for some people, it can be more, up to all 40 cases.</dd>
          <dt>When is there a single value?</dt>
          <dd>If the treatment never prevents the event for anyone, the lower end of the range is the value: 75% in the example. You can make this assumption under “Define the comparison”. The data can contradict it, but they cannot confirm it.</dd>
          <dt>What do the numbers depend on?</dt>
          <dd>On the graph, on the adjustment variables and strongly on the method. “Run checks for this comparison” shows the ranges of the other methods. If they lie far apart, do not report a single number. For an event that happens or not, logistic regression usually fits better than linear regression. The three shares always describe the groups named in the questions, whichever target population you selected, and they do not say which person belongs to which share.</dd>
        </dl>
        <p class="reference">Method: {{ data.reference }}.</p>
      </details>
    </template>
  </section>
</template>

<script setup>
import { computed } from 'vue'
import { percentRange } from '../analysis/contracts.mjs'

const props = defineProps({
  // probabilities_of_causation of a recorded comparison. Absent in runs recorded before it existed.
  data: { type: Object, default: null },
})

const intervalTitle = computed(() => {
  const interval = props.data?.interval
  return interval?.status === 'available' ? `${Math.round(interval.level * 100)}% bootstrap interval` : 'Bootstrap interval'
})

function intervalText(interval) {
  return interval ? percentRange([interval.lower, interval.upper]) : 'Not available'
}
</script>

<style scoped>
.causation {
  margin: 14px 0;
  padding: 12px;
  border: 1px solid var(--color-border, #ccd3dd);
  border-radius: 8px;
}

h4 {
  margin: 0 0 6px;
}

p,
dd {
  line-height: 1.6;
}

summary {
  cursor: pointer;
  font-weight: 650;
  padding: 0.5rem 0;
}

.table-wrap {
  overflow-x: auto;
}

table {
  border-collapse: collapse;
  width: 100%;
}

caption {
  text-align: left;
  padding: 0.6rem 0;
}

th,
td {
  text-align: left;
  vertical-align: top;
  padding: 0.5rem;
  border-bottom: 1px solid var(--color-border, #ccd3dd);
}

.full-name {
  display: block;
  font-weight: 400;
  font-size: 0.85rem;
}

.answer {
  font-weight: 650;
}

dt {
  font-weight: 650;
  margin-top: 0.6rem;
}

dd {
  margin: 0;
}

.reference {
  font-size: 0.85rem;
}
</style>
