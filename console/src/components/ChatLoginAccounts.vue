<script setup lang="ts">
import { computed, ref } from "vue";
import ChatBiliLogin from "./ChatBiliLogin.vue";
import OsGlass from "./OsGlass.vue";

const props = defineProps<{ csrfToken?: string | null; qqStatus: string; qqAccount?: string; qqName?: string }>();
const emit = defineEmits<{ fish: [bvid: string] }>();
const bili = ref<{ label: string; uid?: string }>({ label: "正在读取" });
const accounts = computed(() => [
  { name: "QQ", label: props.qqStatus, identity: [props.qqName, props.qqAccount].filter(Boolean).join(" · ") },
  { name: "哔哩哔哩", label: bili.value.label, identity: bili.value.uid ? "UID " + bili.value.uid : "" },
]);

</script>

<template>
  <div class="account-layout">
    <div class="account-actions">
      <slot />
      <ChatBiliLogin :csrf-token="csrfToken" @identity="bili = $event" @fish="emit('fish', $event)" />
    </div>
    <OsGlass as="section" class="card account-summary" aria-label="账号信息">
      <h2>账号信息</h2>
      <section v-for="account in accounts" :key="account.name" :aria-label="account.name + (account.name === '哔哩哔哩' ? '账号信息' : ' 账号信息')" class="account-row">
        <div><h3>{{ account.name }}</h3><p v-if="account.identity">{{ account.identity }}</p></div>
        <span class="badge" :class="{ good: account.label === '已登录' }" role="status">{{ account.label }}</span>
      </section>
    </OsGlass>
  </div>
</template>

<style scoped>
.account-layout { display: grid; grid-template-columns: minmax(0, 1.6fr) minmax(17rem, 1fr); gap: 20px; align-items: start; max-inline-size: 75rem; }
.account-actions { display: grid; align-content: start; min-inline-size: 0; gap: 16px; }
.account-actions :deep(.card-head) { margin: 0; flex-wrap: wrap; }
.account-summary h2, .account-summary h3, .account-summary p { margin: 0; }
.account-summary h2 { margin-block-end: 4px; }
.account-row { display: flex; justify-content: space-between; align-items: start; flex-wrap: wrap; gap: 8px 14px; padding-block: 14px; }
.account-row + .account-row { border-block-start: 1px solid var(--os-divider); }
.account-row:last-child { padding-block-end: 0; }
.account-row h3 { font-size: 1rem; }
.account-row p { color: var(--os-muted); margin-block-start: 4px; overflow-wrap: anywhere; }
@media (max-width: 800px) {
  .account-layout { grid-template-columns: minmax(0, 1fr); gap: 12px; }
  .account-summary { grid-row: 1; }
  .account-actions { gap: 12px; }
}
</style>
