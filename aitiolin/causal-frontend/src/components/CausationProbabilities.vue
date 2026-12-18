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
      <p v-else-if="samplesText">{{ samplesText }}</p>
      <ul v-if="data.notes.length"><li v-for="note in data.notes" :key="note"><strong>Note:</strong> {{ note }}</li></ul>
      <p><strong>Calculated from:</strong> {{ data.basis }}</p>
      <section v-if="subgroups" class="subgroups">
        <h5>Does the treatment prevent the event in a subgroup?</h5>
        <p><strong v-if="subgroups.status === 'contradicted'">Assumption contradicted. </strong>{{ subgroups.summary }}</p>
        <div v-if="subgroups.subgroups.length" class="table-wrap">
          <table>
            <caption>Effect of the treatment in each subgroup you selected</caption>
            <thead><tr><th scope="col">Subgroup</th><th scope="col">Observations</th><th scope="col">Effect</th><th scope="col">Interval</th><th scope="col">Reading</th></tr></thead>
            <tbody>
              <tr v-for="(row, index) in subgroups.subgroups" :key="index">
                <th scope="row">{{ row.label }}</th>
                <td>{{ row.observations }}</td>
                <td>{{ effectText(row.effect, true) }}</td>
                <td>{{ pointsText(row.interval) }}</td>
                <td><strong v-if="row.reading === 'contradicts'">{{ subgroupReading(row.reading) }}</strong><template v-else>{{ subgroupReading(row.reading) }}</template><span v-if="row.note" class="full-name">{{ row.note }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="subgroups.method" class="reference">{{ subgroups.method }} Small opposite effects easily go unnoticed: the lower end of an interval shows how far the treatment could still lower the share.</p>
      </section>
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
          <dd>If the treatment never prevents the event for anyone, the lower end of the range is the value: 75% in the example. You can make this assumption under “Define the comparison”. The data can contradict it, but they cannot confirm it. To look for a contradiction, tick “Check in subgroups” for some adjustment variables before the run. If the treatment lowers the share in one of the subgroups, no single values are given.</dd>
          <dt>Whom do the shares describe?</dt>
          <dd>Always the groups named in the questions, whichever target population you selected. They do not say which person belongs to which share.</dd>
        </dl>
        <div class="table-wrap">
          <table class="uncertainties">
            <caption>Three different uncertainties. If one is small, the others can still be large.</caption>
            <thead><tr><th scope="col">Uncertainty</th><th scope="col">What it asks</th><th scope="col">Where you see it</th></tr></thead>
            <tbody>
              <tr>
                <th scope="row">Range<span class="full-name">identification bounds</span></th>
                <td>Which values fit the estimated shares, if graph and model are right? More observations do not make it narrower, because nobody is seen both with and without the treatment.</td>
                <td>Column “Answer”.</td>
              </tr>
              <tr>
                <th scope="row">Bootstrap interval<span class="full-name">sampling uncertainty</span></th>
                <td>How far would the ends of the range, or the single value, move with another sample of the same size? More observations make it narrower. If nearly all or nearly none of a group have the event, it can be too narrow, and if all or none do, there is mostly none; a note then says so.</td>
                <td>Column “{{ intervalTitle }}”. It reaches from the lower to the upper end of the range, or around the single value.</td>
              </tr>
              <tr>
                <th scope="row">Sensitivity<span class="full-name">modelling assumptions and unobserved confounding</span></th>
                <td>What if the graph, the adjustment variables or the method are wrong? Neither the range nor the interval covers this, and it can be the largest of the three.</td>
                <td>“Run checks for this comparison” shows the ranges of the other methods. If they lie far apart, do not report a single number. For an event that happens or not, logistic regression usually fits better than linear regression. The check for an unobserved confounder covers the effect, not PN, PS and PNS.</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p class="reference">Method: {{ data.reference }}.</p>
      </details>
    </template>
  </section>
</template>

<script setup>
import { computed } from 'vue'
import { effectText, percentRange, subgroupReading } from '../analysis/contracts.mjs'

const props = defineProps({
  // probabilities_of_causation of a recorded comparison. Absent in runs recorded before it existed.
  data: { type: Object, default: null },
})

const intervalTitle = computed(() => {
  const interval = props.data?.interval
  return interval?.status === 'available' ? `${Math.round(interval.level * 100)}% bootstrap interval` : 'Bootstrap interval'
})

// How many bootstrap samples each interval rests on. A rare event can be missing in some of them.
const samplesText = computed(() => {
  const { requested_replicates: requested, successful_replicates_by_quantity: used, rejected_replicates: rejected } = props.data?.interval ?? {}
  if (!used) return ''
  const counts = Object.entries(used)
  const text = counts.every(([, count]) => count === counts[0][1])
    ? `Bootstrap samples used: ${counts[0][1]} of ${requested}.`
    : `Bootstrap samples used, of ${requested}: ${counts.map(([id, count]) => `${id} ${count}`).join(', ')}.`
  const reasons = [
    rejected?.impossible_shares && `${rejected.impossible_shares} rejected because the model put a share outside 0–100%`,
    rejected?.failed_fits && `${rejected.failed_fits} rejected because the model could not be fitted`,
  ].filter(Boolean)
  return reasons.length ? `${text} ${reasons.join('; ')}.` : text
})

// Present only if the comparison names variables for it.
const subgroups = computed(() => props.data?.subgroup_check ?? null)

function pointsText(interval) {
  return interval ? `${(100 * interval.lower).toFixed(1)} to ${(100 * interval.upper).toFixed(1)}` : 'Not available'
}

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

h5 {
  margin: 14px 0 6px;
  font-size: 1rem;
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
