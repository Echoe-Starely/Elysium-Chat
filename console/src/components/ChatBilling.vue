<script setup lang="ts">
import { ref } from "vue";
import type { ChatBalance } from "@elysium/os-contracts";
import ActionButton from "./ActionButton.vue";
const props = defineProps<{ disabled: boolean; provider: string; balance: () => Promise<ChatBalance>; clearKey: () => Promise<unknown> }>();
const balance = ref<ChatBalance>(), loading = ref(false), confirm = ref(false), error = ref("");
async function read() {
  if (loading.value) return;
  loading.value = true;
  error.value = "";
  balance.value = undefined;
  try { balance.value = await props.balance(); }
  catch (e) { error.value = e instanceof Error ? e.message : "查询余额失败"; }
  finally { loading.value = false; }
}
</script>
<template>
  <div class="form-actions">
    <ActionButton v-if="provider === 'deepseek'" glass :disabled="disabled || loading" :action="read">{{ loading ? "正在查询…" : "查询账户余额" }}</ActionButton>
    <ActionButton v-if="!confirm" glass :disabled="disabled || loading" :action="() => { confirm = true }">移除已保存的密钥</ActionButton>
    <template v-else>
      <span>移除后将暂停自动回复。</span>
      <ActionButton glass :disabled="disabled || loading" :action="async () => { confirm = false; await clearKey() }">确认移除</ActionButton>
      <ActionButton glass :action="() => { confirm = false }">取消</ActionButton>
    </template>
  </div>
  <p v-if="error" role="alert">{{ error }}</p>
  <div v-if="balance" role="status" class="form-stack">
    <strong>{{ balance.is_available ? "余额可用于调用模型" : "余额不足" }}</strong>
    <div v-for="line in balance.balance_infos" :key="line.currency" class="service-line">
      <span>{{ line.currency }} 余额 {{ line.total_balance }}</span><small>充值 {{ line.topped_up_balance }} · 赠送 {{ line.granted_balance }}</small>
    </div>
  </div>
</template>
