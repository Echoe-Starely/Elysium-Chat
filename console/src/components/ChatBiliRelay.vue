<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import OsCheckbox from "./OsCheckbox.vue";
import { ChatRequestError, createChatRequest } from "../services/chatGateway";
import { biliRelayGateway, type FishRelay } from "../services/chatBiliFish";

const props = defineProps<{ uid: string; csrfToken?: string | null; refreshKey: string; companion?: string }>();
const request = biliRelayGateway(createChatRequest({ csrfTokenProvider: () => props.csrfToken ?? null }));
const relay = ref<FishRelay>();
const enabled = ref(false);
const busy = ref(false);
const problem = ref("");
const notice = ref("");
let revision = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
const status = computed(() => {
  switch (relay.value?.phase) {
    case "empty": return "等今天的日记写好、有可分享的内容时，就能预览私信。";
    case "previous": return "今天的内容来自之前的人设，不会用当前身份发送。下次写日记时会使用新人设。";
    case "available": return "今天有可以分享的视频了。";
    case "writing": return "正在整理私信…";
    case "draft": return "已起草，尚未发送。";
    case "sent": return "已发送给授权的 QQ 主号。";
    case "unconfirmed": return "发送结果尚未确认。";
    case "failed": return "私信处理未完成，请稍后刷新。";
    default: return "";
  }
});
async function load(op: "state" | "settings" | "preview" = "state") {
  if (busy.value) return;
  const turn = ++revision;
  clearTimeout(timer);
  if (op !== "state") busy.value = true;
  notice.value = ""; problem.value = "";
  try {
    const result = await request(op === "settings" ? { op, uid: props.uid, enabled: enabled.value } : { op, uid: props.uid });
    if (turn !== revision) return;
    const editing = relay.value && enabled.value !== relay.value.enabled;
    if (!editing || op === "settings" || (!result.canEnable && !result.enabled)) enabled.value = result.enabled;
    relay.value = result;
    if (op === "settings") notice.value = "每日私信设置已保存。";
  } catch (error) {
    if (turn !== revision) return;
    if (op === "state" || (error instanceof ChatRequestError && (error.status === 401 || error.status === 403))) {
      relay.value = undefined; enabled.value = false;
    }
    problem.value = error instanceof ChatRequestError && (error.status === 401 || error.status === 403)
      ? "请重新登录 Elysium OS。" : "暂时无法取得私信状态，请刷新后核对。";
  } finally {
    if (turn === revision) {
      busy.value = false;
      if (relay.value) timer = setTimeout(refreshVisible, relay.value.phase === "writing" ? 2000 : 30000);
    }
  }
}
function refreshVisible() { if (!document.hidden) void load(); }
watch([() => props.refreshKey, () => props.companion], refreshVisible, { immediate: true });
onMounted(() => document.addEventListener("visibilitychange", refreshVisible));
onBeforeUnmount(() => { revision++; clearTimeout(timer); document.removeEventListener("visibilitychange", refreshVisible); });
</script>

<template>
  <section class="relay-section form-stack" aria-label="每日 QQ 私信">
    <h3>每日 QQ 私信</h3>
    <template v-if="relay">
      <small>{{ companion ? companion + "会直接和你聊自己看过的视频。" : "QQ 伙伴会转述养鱼伙伴今天想分享的事。" }}私信附上视频链接，不包含私人日记。</small>
      <p role="status">{{ status }}</p>
      <p v-if="relay.text" class="relay-text">{{ relay.text }}</p>
      <button v-if="relay.phase === 'available' || (relay.phase === 'failed' && !relay.text)" class="pill self-start"
        type="button" :disabled="busy" @click="load('preview')">预览私信</button>
      <label>
        <OsCheckbox><input type="checkbox" v-model="enabled" :disabled="busy || (!relay.canEnable && !relay.enabled)"></OsCheckbox>
        允许分享给 QQ 主号
      </label>
      <small>北京时间 21:00 后只分享当天的内容，每天最多一次。预览不读取私聊。开启 QQ 会话记忆后，伙伴会结合主号私聊决定是否发送和怎么说。</small>
      <p v-if="!relay.canEnable && !relay.enabled">请先在 QQ 设置绑定已授权的主号。</p>
      <button v-if="enabled !== relay.enabled" class="pill self-start" type="button" :disabled="busy || (enabled && !relay.canEnable)"
        @click="load('settings')">保存每日私信设置</button>
      <p v-if="notice" role="status">{{ notice }}</p>
    </template>
    <p v-if="problem" role="alert">{{ problem }}</p>
    <button v-if="problem || relay?.phase === 'failed' || relay?.phase === 'unconfirmed'" class="pill self-start" type="button"
      :disabled="busy" @click="load()">刷新私信状态</button>
    <p v-if="!relay && !problem" role="status">正在读取私信状态…</p>
  </section>
</template>

<style scoped>
.relay-section { min-width: 0; padding-block-start: .8rem; border-top: 1px solid var(--border, #8886); }
.relay-section small { overflow-wrap: anywhere; }
.relay-text { white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
