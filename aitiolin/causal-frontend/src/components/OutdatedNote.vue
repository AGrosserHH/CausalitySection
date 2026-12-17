<template>
  <p v-if="text" class="outdated-note" role="status">{{ text }}</p>
</template>

<script setup>
defineProps({
  text: {
    type: String,
    default: "",
  },
})
</script>

<style scoped>
.outdated-note {
  margin: 0 0 10px;
  padding: 8px 12px;
  border: 1px solid #d97706;
  border-left-width: 4px;
  border-radius: 6px;
  color: var(--color-heading);
  font-size: 0.92rem;
  font-weight: 600;
}
</style>
