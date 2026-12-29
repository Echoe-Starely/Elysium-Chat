<script setup lang="ts">
import OsCheckbox from "./OsCheckbox.vue";

defineProps<{ label: string; checked?: boolean; disabled?: boolean }>();
const emit = defineEmits<{ toggle: [] }>();
</script>

<template>
  <label class="service-line">
    <span>{{ label }}</span>
    <OsCheckbox>
      <input type="checkbox" role="switch" :checked="checked" :disabled="disabled" @change="emit('toggle')">
    </OsCheckbox>
  </label>
</template>

<style scoped>
.service-line { min-height:44px; }
</style>
