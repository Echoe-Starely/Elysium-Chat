<script setup lang="ts">
defineProps<{ label: string; checked?: boolean; disabled?: boolean }>();
const emit = defineEmits<{ toggle: [] }>();
</script>

<template>
  <label class="service-line">
    <span>{{ label }}</span>
    <input type="checkbox" role="switch" :checked="checked" :disabled="disabled" @change="emit('toggle')">
  </label>
</template>

<style scoped>
.service-line { min-height:44px; }
.service-line:has(input:enabled), input:enabled { cursor:pointer; }
input { flex-shrink:0; margin:0; }
</style>
